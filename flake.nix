{
  description = "gluck-files: object storage on spain, backed by Garage (S3-compatible)";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  inputs.zanni.url = "github:jack-work/zanni";
  inputs.zanni.inputs.nixpkgs.follows = "nixpkgs";

  outputs =
    { self, nixpkgs, zanni, ... }:
    let
      listerSrcFor = pkgs: pkgs.runCommand "gluck-files-lister-src" { } ''
        mkdir -p $out
        cp ${./lister/acl.py}    $out/acl.py
        cp ${./lister/lister.py} $out/lister.py
        cp ${./lister/aclctl.py} $out/aclctl.py
        cp ${./lister/caption_gate.py} $out/caption_gate.py
        cp ${./lister/upload.py} $out/upload.py
        cp ${./lister/save.py} $out/save.py
        cp ${./lister/place.py} $out/place.py
        cp ${./lister/buckets.py} $out/buckets.py
        cp ${./lister/thumbs.py} $out/thumbs.py
        cp ${./lister/thumbrender.py} $out/thumbrender.py
        cp ${./lister/thumbsctl.py} $out/thumbsctl.py
      '';

      # doc/LISTER.md
      listerTemplateFor = pkgs: pkgs.runCommand "gluck-files-lister-template.html" {
        nativeBuildInputs = [ zanni.packages.${pkgs.system}.default ];
      } ''
        zanni-inline -c gesso -c fontpack \
          ${./lister/template.html.in} -o $out
        zanni-check $out
      '';

      mediaHeaders = import ./lib/media-headers.nix;
      nixosModule =
        { config, lib, pkgs, ... }:
        let
          cfg = config.services.gluck-files;

          garagePkg = pkgs.garage_1_x;
          garageCli = "${garagePkg}/bin/garage -c /etc/garage.toml";

          baseDomain = lib.head config.services.kelliher-web.baseDomains;

          listerSrc = listerSrcFor pkgs;

          listerPython = pkgs.python3.withPackages (ps: with ps; [
            flask
            waitress
            boto3
            markupsafe
            pillow
            pillow-heif
          ]);

          # The admin's only way to change an ACL. Authority is ssh to spain.
          aclCtl = pkgs.writeShellApplication {
            name = "gluck-files-acl";
            text = ''
              exec ${listerPython}/bin/python3 ${listerSrc}/aclctl.py \
                --db ${cfg.aclDatabase} "$@"
            '';
          };

          websiteBuckets = [ cfg.bucket ];
          mediaBuckets = lib.optional cfg.media.enable cfg.media.bucket;
          allBuckets = websiteBuckets ++ [ cfg.graveyardBucket ] ++ mediaBuckets;
          everyBucket = allBuckets ++ cfg.privateBuckets;

          garageWeb = config.services.kelliher-web.sites.gluck-files.backendSockets.garage;
          s3Relay = config.services.kelliher-web.sites.gluck-files.backendSockets.s3;
          s3RelayUser = "gluck-files-s3-relay";
          userBucketsEnv = lib.optionalAttrs cfg.userBuckets.enable {
            FILES_USER_KEYS = cfg.userBuckets.keysDir;
            FILES_PROVISION_SOCKET = cfg.userBuckets.socket;
          };
          browserPathConfig = import ./lib/media-route.nix {
            inherit (cfg) bearerClients;
            listerAddress = "unix//run/kweb/gluck-files.sock";
            uploadAddress = "unix//run/kweb/gluck-files-upload.sock";
            garageAddress = garageWeb.dial;
            s3Address = if cfg.userBuckets.enable then s3Relay.dial else null;
            s3Host = "127.0.0.1:${toString cfg.ports.s3}";
            media =
              if cfg.media.enable then {
                webRoot = cfg.media.webRoot;
                bucketHost = "${cfg.media.bucket}.${baseDomain}";
                apiAddress = config.services.kelliher-web.sites.gluck-files.backendSockets.media.dial;
              } else null;
          };

          # The retention vocabulary, declared ONCE. These strings name the
          # prefixes in the graveyard bucket AND supply the day counts of the
          # lifecycle rules that expire them, exactly as /var/tmp/graveyard's
          # directory names supply their own tmpfiles ages. One fact, no
          # copies: `7d/` cannot come to mean anything other than seven days.
          windowDays = w: lib.toInt (lib.removeSuffix "d" w);

          lifecycleJson = builtins.toJSON {
            Rules =
              map (w: {
                ID = "expire-${w}";
                Status = "Enabled";
                Filter.Prefix = "${w}/";
                Expiration.Days = windowDays w;
              }) cfg.windows
              ++ [
                # Orphaned multipart parts are the classic silent disk leak:
                # an interrupted upload leaves blocks that belong to no object,
                # are billed by no listing, and are noticed only when the disk
                # fills. Every bucket gets this rule.
                {
                  ID = "abort-incomplete-multipart";
                  Status = "Enabled";
                  Filter.Prefix = "";
                  AbortIncompleteMultipartUpload.DaysAfterInitiation = 1;
                }
              ];
          };

          lifecycleFile = pkgs.writeText "gluck-files-lifecycle.json" lifecycleJson;

          privateLifecycleFile = pkgs.writeText "gluck-files-private-lifecycle.json" (builtins.toJSON {
            Rules = [{
              ID = "abort-incomplete-multipart";
              Status = "Enabled";
              Filter.Prefix = "";
              AbortIncompleteMultipartUpload.DaysAfterInitiation = 1;
            }];
          });

          listerTemplate = listerTemplateFor pkgs;

          bootstrap = pkgs.writeShellApplication {
            name = "gluck-files-bootstrap";
            runtimeInputs = [
              garagePkg
              pkgs.awscli2
              pkgs.gnugrep
              pkgs.gnused
              pkgs.coreutils
            ];
            text = ''
              # Bring a fresh Garage node to the shape this service expects:
              # a layout, two buckets, website access on exactly one of them,
              # and lifecycle rules. Every step guards on observed state, so
              # running this on an already-configured cluster is a no-op.
              # (`bucket create` and `layout apply` both exit non-zero when the
              # work is already done, so "just re-run it" is not idempotent.)

              # The daemon opens its RPC socket a moment after the unit starts.
              for _ in $(seq 1 60); do
                if ${garageCli} status >/dev/null 2>&1; then break; fi
                sleep 1
              done

              # ── layout ────────────────────────────────────────────────────
              # A node with no role stores nothing: Garage will accept writes
              # and then have nowhere to put them. Assign only when unassigned,
              # since re-applying a layout version is an error.
              if ${garageCli} status | grep -q "NO ROLE ASSIGNED"; then
                node=$(${garageCli} node id -q | cut -d@ -f1)
                ${garageCli} layout assign -z ${cfg.zone} -c ${cfg.capacity} "$node"
                version=$(${garageCli} layout show \
                  | sed -n 's/.*layout apply --version \([0-9]\+\).*/\1/p' | tail -1)
                ${garageCli} layout apply --version "$version"
              fi

              # ── buckets ───────────────────────────────────────────────────
              for bucket in ${lib.concatStringsSep " " everyBucket}; do
                if ! ${garageCli} bucket list | grep -qw "$bucket"; then
                  ${garageCli} bucket create "$bucket"
                fi
              done

              # ── website access ────────────────────────────────────────────
              # Only the durable buckets are reachable on the browser path. The
              # graveyard is deliberately NOT a website: with website access
              # denied, Garage answers 404 on the web endpoint no matter what
              # Host header a request carries, so the private bucket is
              # unreachable from the browser plane by construction rather than
              # by a rule someone maintains.
              ${garageCli} bucket website --allow -i index.html ${cfg.bucket}

              # ── lifecycle ─────────────────────────────────────────────────
              # Lifecycle is an S3-API operation, not a Garage admin one, so it
              # needs SigV4 credentials. This unit mints its OWN key rather than
              # borrowing the human's: the secret is read into a variable, used,
              # and dropped. It is never an argv (world-readable in /proc), never
              # echoed to the journal, and never handed to a person.
              if ! ${garageCli} key list | grep -qw "${cfg.bootstrapKeyName}"; then
                ${garageCli} key create ${cfg.bootstrapKeyName} >/dev/null
              fi
              for bucket in ${lib.concatStringsSep " " everyBucket}; do
                ${garageCli} bucket allow --read --write --owner \
                  "$bucket" --key ${cfg.bootstrapKeyName} >/dev/null
              done

              key_info=$(${garageCli} key info --show-secret ${cfg.bootstrapKeyName})
              AWS_ACCESS_KEY_ID=$(echo "$key_info" | sed -n 's/^Key ID: *//p')
              AWS_SECRET_ACCESS_KEY=$(echo "$key_info" | sed -n 's/^Secret key: *//p')
              export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
              export AWS_DEFAULT_REGION=${cfg.region}
              export AWS_EC2_METADATA_DISABLED=true

              for bucket in ${lib.concatStringsSep " " allBuckets}; do
                aws --endpoint-url http://127.0.0.1:${toString cfg.ports.s3} \
                  s3api put-bucket-lifecycle-configuration \
                  --bucket "$bucket" \
                  --lifecycle-configuration "file://${lifecycleFile}"
              done

              private_buckets=(${lib.escapeShellArgs cfg.privateBuckets})
              for bucket in "''${private_buckets[@]}"; do
                ${garageCli} bucket website --deny "$bucket" >/dev/null
                aws --endpoint-url http://127.0.0.1:${toString cfg.ports.s3} \
                  s3api put-bucket-lifecycle-configuration \
                  --bucket "$bucket" \
                  --lifecycle-configuration "file://${privateLifecycleFile}"
              done

              # ── the lister's key ──────────────────────────────────────────
              # doc/LISTER.md, "the key". Read-only on every website bucket,
              # and never on the graveyard.
              if ! ${garageCli} key list | grep -qw "${cfg.listerKeyName}"; then
                ${garageCli} key create ${cfg.listerKeyName} >/dev/null
              fi
              ${garageCli} bucket allow --read \
                ${cfg.bucket} --key ${cfg.listerKeyName} >/dev/null
              ${garageCli} bucket deny --write --owner \
                ${cfg.bucket} --key ${cfg.listerKeyName} >/dev/null 2>&1 || true

              lister_info=$(${garageCli} key info --show-secret ${cfg.listerKeyName})
              umask 077
              tmp=$(mktemp ${cfg.listerCredentialsFile}.XXXXXX)
              {
                echo "AWS_ACCESS_KEY_ID=$(echo "$lister_info" | sed -n 's/^Key ID: *//p')"
                echo "AWS_SECRET_ACCESS_KEY=$(echo "$lister_info" | sed -n 's/^Secret key: *//p')"
              } > "$tmp"
              chgrp ${cfg.listerUser} "$tmp"
              chmod 0440 "$tmp"
              mv -f "$tmp" ${cfg.listerCredentialsFile}

              if ! ${garageCli} key list | grep -qw "${cfg.uploadKeyName}"; then
                ${garageCli} key create ${cfg.uploadKeyName} >/dev/null
              fi
              ${garageCli} bucket allow --read --write ${cfg.bucket} --key ${cfg.uploadKeyName} >/dev/null
              ${garageCli} bucket deny --owner ${cfg.bucket} --key ${cfg.uploadKeyName} >/dev/null 2>&1 || true
              upload_info=$(${garageCli} key info --show-secret ${cfg.uploadKeyName})
              tmp=$(mktemp ${cfg.uploadCredentialsFile}.XXXXXX)
              {
                echo "AWS_ACCESS_KEY_ID=$(echo "$upload_info" | sed -n 's/^Key ID: *//p')"
                echo "AWS_SECRET_ACCESS_KEY=$(echo "$upload_info" | sed -n 's/^Secret key: *//p')"
              } > "$tmp"
              chgrp ${cfg.listerUser} "$tmp"
              chmod 0440 "$tmp"
              mv -f "$tmp" ${cfg.uploadCredentialsFile}
            '' + lib.optionalString cfg.media.enable ''

              ${garageCli} bucket website --allow -i index.html ${cfg.media.bucket}
              if ! ${garageCli} key list | grep -qw "${cfg.media.keyName}"; then
                ${garageCli} key create ${cfg.media.keyName} >/dev/null
              fi
              ${garageCli} bucket allow --read ${cfg.bucket} --key ${cfg.media.keyName} >/dev/null
              ${garageCli} bucket deny --write --owner ${cfg.bucket} --key ${cfg.media.keyName} >/dev/null
              ${garageCli} bucket allow --read --write ${cfg.media.bucket} --key ${cfg.media.keyName} >/dev/null
              ${garageCli} bucket deny --owner ${cfg.media.bucket} --key ${cfg.media.keyName} >/dev/null
              ${garageCli} bucket deny --read --write --owner ${cfg.graveyardBucket} --key ${cfg.media.keyName} >/dev/null

              media_info=$(${garageCli} key info --show-secret ${cfg.media.keyName})
              tmp=$(mktemp ${cfg.media.credentialsFile}.XXXXXX)
              {
                echo "AWS_ACCESS_KEY_ID=$(echo "$media_info" | sed -n 's/^Key ID: *//p')"
                echo "AWS_SECRET_ACCESS_KEY=$(echo "$media_info" | sed -n 's/^Secret key: *//p')"
              } > "$tmp"
              chmod 0400 "$tmp"
              mv -f "$tmp" ${cfg.media.credentialsFile}
            '';
          };
        in
        {
          imports = [ ./nix/provision.nix ];

          options.services.gluck-files = {
            enable = lib.mkEnableOption "gluck-files: Garage object storage behind kelliher-web";

            rpcSecretFile = lib.mkOption {
              type = lib.types.path;
              description = ''
                Path to Garage's RPC secret (32 bytes, hex). Normally a sops
                secret path owned by the `garage` user.

                A path, not a value: `services.garage.settings` is rendered to
                /etc/garage.toml, which is world-readable, and anything inline
                would also sit in the Nix store forever. Garage refuses to
                start if this file is world-readable, which is the check we
                want rather than one we have to remember.
              '';
            };

            adminTokenFile = lib.mkOption {
              type = lib.types.nullOr lib.types.path;
              default = null;
              description = ''
                Path to the admin API bearer token. Null leaves the admin API
                unauthenticated, which is safe only because it binds loopback;
                set it once anything else on the box can reach that port.
              '';
            };

            bucket = lib.mkOption {
              type = lib.types.str;
              default = "files";
              description = ''
                The durable bucket, and the browser path's whole story.

                NOT free to choose: Garage's web endpoint resolves the bucket
                from the Host header against `s3_web.root_domain`, so serving
                files.kelliher.info REQUIRES a bucket named `files`. Renaming
                this without renaming the subdomain yields 404 on every object.
              '';
            };

            graveyardBucket = lib.mkOption {
              type = lib.types.str;
              default = "graveyard";
              description = ''
                The transient bucket: private, never a website, reached only by
                signed requests. Its `1d/` `7d/` `30d/` prefixes expire on their
                own names, matching /var/tmp/graveyard so the estate has one
                vocabulary for expiry rather than two.
              '';
            };


            privateBuckets = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              example = [ "phone" ];
              description = ''
                Buckets the bootstrap creates and keeps private: never a
                website, and the only lifecycle rule aborts multipart uploads
                left incomplete for a day. Their objects never expire.
                Keys are granted on them by hand on the host, never in Nix.
              '';
            };

            windows = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ "1d" "7d" "30d" ];
              description = ''
                Retention windows. Each name is both a prefix in the graveyard
                bucket and the day count of the lifecycle rule that empties it.
              '';
            };

            zone = lib.mkOption {
              type = lib.types.str;
              default = "spain";
              description = "Layout zone name for this node.";
            };

            capacity = lib.mkOption {
              type = lib.types.str;
              default = "400G";
              description = ''
                Capacity advertised to the layout. One node on one NVMe: this
                buys availability, not durability. No replication factor helps
                when there is one disk, so treat the bucket as a convenience
                copy and not as a backup.
              '';
            };

            region = lib.mkOption {
              type = lib.types.str;
              default = "spain";
              description = "S3 region name clients must sign with.";
            };

            bootstrapKeyName = lib.mkOption {
              type = lib.types.str;
              default = "gluck-files-bootstrap";
              description = ''
                Name of the key the bootstrap unit mints for itself to apply
                lifecycle rules. Distinct from any human's key so that
                revoking a laptop's access never disarms retention.
              '';
            };

            aclDatabase = lib.mkOption {
              type = lib.types.str;
              default = "/var/lib/gluck-files-acl/acl.db";
              description = ''
                The per-path ACL table. Garage cannot express a prefix grant, so
                this is where read/list/write on a path is decided. See
                doc/ACL.md.

                Written only by `gluck-files-acl`, run as root over ssh. There
                is no network-facing way to change a grant.
              '';
            };

            bearerClients = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              example = [ "aguatv-tv" ];
              description = ''
                OAuth clients whose bearer tokens, verified at the edge, may
                read objects, renditions and the media app, and POST exactly
                /_media/api/me and /_media/api/me/state. Empty refuses every
                bearer request on files.
              '';
            };

            clientPrefixes = lib.mkOption {
              type = lib.types.attrsOf (lib.types.nullOr (lib.types.listOf lib.types.str));
              default = { };
              example = { media-device = [ "books/" ]; aguatv-tv = null; };
              description = ''
                For each bearer client, the key prefixes its tokens may read,
                as objects, renditions, items and libraries. A prefix ends in
                "/" and matches the canonical key from its start, so "books/"
                does not cover "bookstuff/". null is the whole bucket, said
                explicitly. Every client in bearerClients needs an entry; a
                request from a client without one is refused.
              '';
            };

            subtitleManifestFile = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Trusted juglar subtitle associations, read-only to the lister through juglar-subtitles-read.";
            };

            adminGroup = lib.mkOption {
              type = lib.types.str;
              default = "files-admin";
              description = ''
                Group seeded with read/list/write on the root of the bucket when
                the ACL database is first created.

                Admin is a GRANT, not a branch in the request path, so the admin
                case is exercised by exactly the checks everyone else gets.
              '';
            };

            listerUser = lib.mkOption {
              type = lib.types.str;
              default = "gluck-files-lister";
              description = "User and group the lister runs as.";
            };

            listerKeyName = lib.mkOption {
              type = lib.types.str;
              default = "files-lister";
              description = ''
                Garage key the lister reads with. Read-only on the durable
                bucket and granted no access to the graveyard.
              '';
            };

            uploadKeyName = lib.mkOption {
              type = lib.types.str;
              default = "files-upload";
              description = ''
                Garage key behind https://files.<domain>/_upload/. Read and write
                on the durable bucket, never owner. The ACL's write grant fences
                each user to their own prefix; Garage cannot.
              '';
            };

            uploadCredentialsFile = lib.mkOption {
              type = lib.types.path;
              default = "/var/lib/gluck-files-lister/upload-credentials";
              description = "Where the bootstrap writes the upload key. Mode 0440, group listerUser.";
            };

            listerCredentialsFile = lib.mkOption {
              type = lib.types.path;
              default = "/var/lib/gluck-files-lister/credentials";
              description = ''
                Where the bootstrap writes the lister's key. Mode 0440, group
                listerUser, never printed and never a sops secret.
              '';
            };

            media = {
              enable = lib.mkEnableOption "streaming renditions under /_media/ on the browser path";
              bucket = lib.mkOption {
                type = lib.types.str;
                default = "media";
                description = "Website bucket holding renditions, keyed <source key>/<rev>/<file>.";
              };
              user = lib.mkOption {
                type = lib.types.str;
                default = "juglar";
                description = "User that runs the media API and ingest and owns its socket.";
              };
              service = lib.mkOption {
                type = lib.types.str;
                default = "juglar.service";
                description = "Unit that binds the media API socket.";
              };
              keyName = lib.mkOption {
                type = lib.types.str;
                default = "juglar-ingest";
                description = "Garage key that reads the source bucket and writes only the media bucket.";
              };
              credentialsFile = lib.mkOption {
                type = lib.types.path;
                default = "/var/lib/gluck-files-media/credentials";
                description = "Where the bootstrap writes the ingest key. Mode 0400, owner garage; the ingest unit receives it only through LoadCredential.";
              };
              webRoot = lib.mkOption {
                type = lib.types.package;
                description = "Store tree with player.html and static/, served by Caddy under /_media/.";
              };
            };

            ports = {
              s3 = lib.mkOption {
                type = lib.types.port;
                default = 3900;
                description = "S3 API. Loopback only; Caddy fronts it at s3.<domain>.";
              };
              rpc = lib.mkOption {
                type = lib.types.port;
                default = 3901;
                description = "Cluster RPC. Single node, so loopback only, and never through the firewall.";
              };
              admin = lib.mkOption {
                type = lib.types.port;
                default = 3903;
                description = "Admin API. Loopback only, never proxied.";
              };
            };
          };

          config = lib.mkIf cfg.enable {
            # A fixed user, against the upstream module's DynamicUser default.
            # Garage's metadata directory holds this node's cluster identity;
            # StateDirectory does survive a dynamic uid, but the estate's object
            # store is the wrong place to depend on that. A stable owner also
            # lets sops hand it secrets by name.
            users.users.garage = {
              isSystemUser = true;
              group = "garage";
            };
            users.groups.garage = { };

            services.garage = {
              enable = true;
              package = garagePkg;
              settings = {
                # /var/lib/garage/{meta,data}: the module's default, and a
                # StateDirectory it will create and chown for us.
                replication_factor = 1;
                db_engine = "lmdb";

                rpc_bind_addr = "127.0.0.1:${toString cfg.ports.rpc}";
                rpc_public_addr = "127.0.0.1:${toString cfg.ports.rpc}";
                rpc_secret_file = cfg.rpcSecretFile;

                s3_api = {
                  s3_region = cfg.region;
                  api_bind_addr = "127.0.0.1:${toString cfg.ports.s3}";
                  # Vhost-style addressing lives under a dedicated suffix so
                  # that `s3.<domain>` itself stays path-style: a request for
                  # /files/x.pdf must name a bucket, not a sub-bucket of `s3`.
                  root_domain = ".s3.${lib.head config.services.kelliher-web.baseDomains}";
                };

                admin = {
                  api_bind_addr = "127.0.0.1:${toString cfg.ports.admin}";
                } // lib.optionalAttrs (cfg.adminTokenFile != null) {
                  admin_token_file = cfg.adminTokenFile;
                };
                s3_web = {
                  bind_addr = garageWeb.bindPath;
                  root_domain = ".${lib.head config.services.kelliher-web.baseDomains}";
                  index = "index.html";
                };
              };
            };

            systemd.services.garage.serviceConfig = {
              DynamicUser = false;
              User = "garage";
              Group = "garage";
            };

            # The admin's ACL tool, on root's PATH. doc/ACL.md.
            environment.systemPackages = [ aclCtl ];

            users.users.${cfg.listerUser} = {
              isSystemUser = true;
              group = cfg.listerUser;
            };
            users.groups.${cfg.listerUser} = { };
            users.groups.juglar-subtitles-read = lib.mkIf (cfg.subtitleManifestFile != null) { };
            users.users.garage.extraGroups = [ cfg.listerUser ];
            users.users.${s3RelayUser} = lib.mkIf cfg.userBuckets.enable {
              isSystemUser = true;
              group = s3RelayUser;
            };
            users.groups.${s3RelayUser} = lib.mkIf cfg.userBuckets.enable { };
            systemd.tmpfiles.settings.gluck-files-s3-relay = lib.mkIf cfg.userBuckets.enable {
              ${s3Relay.directory}.d = { mode = "0750"; user = s3RelayUser; group = "kweb-front"; };
            };
            systemd.services.kweb-gluck-files-s3-check = lib.mkIf cfg.userBuckets.enable {
              serviceConfig.ExecStartPost = "${pkgs.curl}/bin/curl -sS -o /dev/null --max-time 10 --unix-socket ${lib.removePrefix "unix/" s3Relay.dial} http://${"127.0.0.1:${toString cfg.ports.s3}"}/";
            };

            systemd.services.gluck-files-s3-relay = lib.mkIf cfg.userBuckets.enable {
              description = "Caddy's unix-socket way to Garage's S3 API, for presigned downloads from user buckets";
              after = [ "garage.service" ];
              wantedBy = [ "multi-user.target" ];
              serviceConfig = {
                ExecStart = "${pkgs.socat}/bin/socat UNIX-LISTEN:${s3Relay.bindPath},fork,unlink-early,mode=0666 TCP:127.0.0.1:${toString cfg.ports.s3}";
                User = s3RelayUser;
                Group = s3RelayUser;
                Restart = "on-failure";
                RestartSec = 5;
                MemoryMax = "64M";
                TasksMax = 64;
                NoNewPrivileges = true;
                PrivateTmp = true;
                PrivateDevices = true;
                ProtectSystem = "strict";
                ReadWritePaths = [ "-${s3Relay.directory}" ];
                ProtectHome = true;
                ProtectKernelTunables = true;
                ProtectKernelModules = true;
                ProtectControlGroups = true;
                RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" ];
                IPAddressAllow = "localhost";
                IPAddressDeny = "any";
                SocketBindDeny = "any";
                RestrictNamespaces = true;
                LockPersonality = true;
                MemoryDenyWriteExecute = true;
                SystemCallFilter = [ "@system-service" ];
                SystemCallArchitectures = "native";
                CapabilityBoundingSet = "";
              };
            };

            systemd.tmpfiles.rules = [
              "d ${builtins.dirOf cfg.listerCredentialsFile} 0750 garage ${cfg.listerUser} -"
            ] ++ lib.optional cfg.media.enable
              "d ${builtins.dirOf cfg.media.credentialsFile} 0700 garage garage -";

            systemd.services.gluck-files-upload = {
              description = "browser uploads into each user's own prefix of the ${cfg.bucket} bucket";
              after = [ "gluck-files-bootstrap.service" ];
              requires = [ "gluck-files-bootstrap.service" ];
              environment = {
                UPLOAD_BUCKET = cfg.bucket;
                UPLOAD_ENDPOINT = "http://127.0.0.1:${toString cfg.ports.s3}";
                UPLOAD_REGION = cfg.region;
                UPLOAD_ACL_DB = cfg.aclDatabase;
                UPLOAD_ORIGIN = "https://files.${baseDomain}";
                UPLOAD_PAGE_DIR = "${./upload-page}";
                SAVE_PAGE_DIR = "${./save-page}";
                THUMBS_FFMPEG = "${pkgs.ffmpeg-headless}/bin/ffmpeg";
                AWS_EC2_METADATA_DISABLED = "true";
              } // userBucketsEnv;
              serviceConfig = {
                ExecStart = "${listerPython}/bin/python3 ${listerSrc}/upload.py";
                StateDirectory = "gluck-files-acl";
                StateDirectoryMode = "0750";
                EnvironmentFile = cfg.uploadCredentialsFile;
                User = cfg.listerUser;
                Group = cfg.listerUser;
                Restart = "on-failure";
                RestartSec = 5;
                MemoryMax = "256M";
                CPUQuota = "50%";
                NoNewPrivileges = true;
                PrivateTmp = true;
                PrivateDevices = true;
                ProtectSystem = "strict";
                ProtectHome = true;
                ProtectKernelTunables = true;
                ProtectKernelModules = true;
                ProtectControlGroups = true;
                RestrictAddressFamilies = [ "AF_INET" "AF_UNIX" ];
                RestrictNamespaces = true;
                LockPersonality = true;
                MemoryDenyWriteExecute = true;
                SystemCallFilter = [ "@system-service" ];
                SystemCallArchitectures = "native";
                CapabilityBoundingSet = "";
              };
            };

            systemd.services.gluck-files-lister = {
              description = "ACL gateway for the ${cfg.bucket} bucket";
              after = [ "gluck-files-bootstrap.service" ];
              requires = [ "gluck-files-bootstrap.service" ];
              wantedBy = [ "multi-user.target" ];
              environment = {
                LISTER_BUCKETS = lib.concatStringsSep "," websiteBuckets;
                LISTER_ROOT_DOMAIN = ".${baseDomain}";
                LISTER_ENDPOINT = "http://127.0.0.1:${toString cfg.ports.s3}";
                LISTER_REGION = cfg.region;
                LISTER_TEMPLATE = listerTemplate;
                LISTER_LISTEN = "socket";
                LISTER_ACL_DB = cfg.aclDatabase;
                LISTER_ADMIN_GROUP = cfg.adminGroup;
                LISTER_MEDIA = if cfg.media.enable then "1" else "0";
                LISTER_CLIENT_PREFIXES_FILE = "${pkgs.writeText "gluck-files-client-prefixes.json" (builtins.toJSON cfg.clientPrefixes)}";
                LISTER_SHARED_BUCKET = cfg.bucket;
                AWS_EC2_METADATA_DISABLED = "true";
              } // userBucketsEnv // lib.optionalAttrs (cfg.subtitleManifestFile != null) {
                LISTER_SUBTITLE_MANIFEST = cfg.subtitleManifestFile;
              };
              serviceConfig = {
                ExecStart = "${listerPython}/bin/python3 ${listerSrc}/lister.py";
                SupplementaryGroups = lib.optional (cfg.subtitleManifestFile != null) "juglar-subtitles-read";
                StateDirectory = "gluck-files-acl";
                StateDirectoryMode = "0750";
                EnvironmentFile = cfg.listerCredentialsFile;
                User = cfg.listerUser;
                Group = cfg.listerUser;
                Restart = "on-failure";
                RestartSec = 5;
                # Spain is the house router on a single unbacked NVMe. No
                # service gets to take the box down by growing.
                MemoryMax = "256M";
                CPUQuota = "50%";
                NoNewPrivileges = true;
                PrivateTmp = true;
                PrivateDevices = true;
                ProtectSystem = "strict";
                ProtectHome = true;
                ProtectKernelTunables = true;
                ProtectKernelModules = true;
                ProtectControlGroups = true;
                RestrictAddressFamilies = [ "AF_INET" "AF_UNIX" ];
                RestrictNamespaces = true;
                LockPersonality = true;
                MemoryDenyWriteExecute = true;
                SystemCallFilter = [ "@system-service" ];
                SystemCallArchitectures = "native";
                CapabilityBoundingSet = "";
              };
            };

            systemd.services.gluck-files-bootstrap = {
              description = "Bring Garage to the layout, buckets and lifecycle gluck-files expects";
              after = [ "garage.service" ];
              requires = [ "garage.service" ];
              wantedBy = [ "multi-user.target" ];
              serviceConfig = {
                Type = "oneshot";
                RemainAfterExit = true;
                User = "garage";
                Group = "garage";
                ExecStart = lib.getExe bootstrap;
              };
            };

            # ── the browser path ──────────────────────────────────────────
            # Authelia gates it, exactly as before. What changed is what sits
            # behind: Garage's web endpoint serves only buckets explicitly
            # marked as websites, and serves an index document or 404. There
            # is no directory listing, so links are the interface here.

            services.kelliher-web.sites.gluck-files = {
              subdomains = [ "files" ];
              requireAuth = true;
              trustsRemoteHeaders = cfg.bearerClients == [ ];
              trustsRemoteHeadersOrBearer = cfg.bearerClients != [ ];
              bearerClients = cfg.bearerClients;
              requiredGroups = [ "files-admin" ];
              proxySocket = "gluck-files-lister.service";
              activatedBackends.upload.service = "gluck-files-upload.service";
              backendSockets = {
                garage = { service = "garage.service"; owner = "garage"; };
              } // lib.optionalAttrs cfg.media.enable {
                media = { service = cfg.media.service; owner = cfg.media.user; };
              } // lib.optionalAttrs cfg.userBuckets.enable {
                s3 = { service = "gluck-files-s3-relay.service"; owner = s3RelayUser; };
              };
              extraConfig = browserPathConfig;
              beforeAuthConfig = import ./lib/upload-policy.nix + import ./lib/media-document-policy.nix + import ./lib/thumb-policy.nix
                + lib.optionalString cfg.media.enable (import ./lib/media-player-policy.nix { host = "files.${baseDomain}"; });
              responseHeaders = mediaHeaders;
            };


            # ── the S3 path ───────────────────────────────────────────────
            # requireAuth = false, deliberately, and this is the point of the
            # whole exercise rather than an oversight. See doc/AUTH.md: the
            # house bearer bypass exists so an API client's JWT can reach a
            # backend that verifies it, and the old gluck-files had no backend
            # at all, so the bypass fronted a file_server that verified
            # nothing. Garage verifies SigV4 on every request against keys it
            # minted itself. forward_auth here would add no security and would
            # break every S3 client, since a client that can sign a request
            # cannot follow a login redirect.
            services.kelliher-web.sites.gluck-s3 = {
              subdomains = [ "s3" ];
              requireAuth = false;
              proxyTo = cfg.ports.s3;
            };

            # The pre-Garage tree, kept as it was. Nothing serves it now; it is
            # the rollback copy, and it costs 3.7 MB. Delete it in a deliberate
            # change once the bucket has carried real traffic, not before.
            services.kelliher-web.storage.volumes.gluck-files = {
              mountPoint = "/var/lib/gluck-files";
              owner = "caddy";
              group = "caddy";
              mode = "0755";
              quota = "50G";
              recordsize = "1M";
              snapshotProfile = "media";
            };

            users.users.caddy = {
              isSystemUser = true;
              group = "caddy";
              home = "/var/lib/gluck-files";
              createHome = false;
            };
            users.groups.caddy = { };

            assertions = [
              {
                assertion = lib.all (b: !(lib.elem b allBuckets)) cfg.privateBuckets
                  && lib.length (lib.unique cfg.privateBuckets) == lib.length cfg.privateBuckets;
                message = "gluck-files: privateBuckets must be distinct and name none of the website, graveyard or media buckets";
              }
              {
                assertion = config.services.kelliher-web.baseDomains != [ ];
                message =
                  "gluck-files: Garage's web endpoint resolves buckets from the Host header "
                  + "against a root_domain, so kelliher-web.baseDomains must be non-empty.";
              }
              {
                assertion = lib.length (lib.unique allBuckets) == lib.length allBuckets;
                message =
                  "gluck-files: bucket and graveyardBucket must be distinct. "
                  + "Aliasing the graveyard onto the website bucket would make it "
                  + "browsable, which is the boundary doc/AUTH.md relies on.";
              }
              {
                assertion = lib.all (c: cfg.clientPrefixes ? ${c}) cfg.bearerClients;
                message = "gluck-files: every bearer client needs a clientPrefixes entry (a list, or null for the whole bucket); missing: "
                  + toString (lib.filter (c: !(cfg.clientPrefixes ? ${c})) cfg.bearerClients);
              }
              {
                assertion = lib.all (p: builtins.match "[^/][^\n]*/" p != null && !(lib.hasInfix "//" p))
                  (lib.concatLists (lib.filter (l: l != null) (lib.attrValues cfg.clientPrefixes)));
                message = "gluck-files: a clientPrefixes entry must be a non-empty key prefix ending in \"/\", without a leading \"/\" or \"//\".";
              }
            ];
          };
        };
      forAllSystems = nixpkgs.lib.genAttrs [ "x86_64-linux" "aarch64-linux" ];
    in
    {
      nixosModules.default = nixosModule;
      nixosModules.gluck-files = nixosModule;

      # The Host -> bucket allowlist is the only thing standing between a
      # forged Host header and the graveyard, so it is tested rather than
      # reasoned about. `nix flake check`.
      checks = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          py = pkgs.python3.withPackages (ps: with ps; [ flask waitress boto3 markupsafe pillow pillow-heif ]);
          suite = name: file: pkgs.runCommand "gluck-files-${name}" { nativeBuildInputs = [ pkgs.ffmpeg-headless ]; } ''
            # pipefail is load-bearing: without it the pipeline reports tee's
            # exit status and a failing test builds green.
            set -o pipefail
            cp ${./lister}/test_*.py ${./lister}/fakebucket.py .
            cp -r ${./lister/fixtures} fixtures
            cp ${./lib/media-document-policy.nix} media-document-policy.nix
            export PYTHONPATH=${listerSrcFor pkgs}
            export LISTER_ACL_DB=$PWD/acl-test.db
            ${py}/bin/python3 ${file} 2>&1 | tee $out
          '';
        in {
          acl = suite "acl" "test_acl.py";
          gateway = suite "gateway" "test_gateway.py";
          authz = suite "authz" "test_authz.py";
          decision-log = suite "decision-log" "test_decision_log.py";
          client-prefixes = suite "client-prefixes" "test_client_prefixes.py";
          media-authz = suite "media-authz" "test_media_authz.py";
          viewer = suite "viewer" "test_viewer.py";
          viewer-preview = suite "viewer-preview" "test_viewer_preview.py";
          bucket-for = suite "bucket-for" "test_lister.py";
          hrefs = (suite "hrefs" "test_hrefs.py").overrideAttrs { LISTER_TEMPLATE_BUILT = listerTemplateFor pkgs; };
          storage-down = suite "storage-down" "test_storage_down.py";
          paging = suite "paging" "test_paging.py";
          bidi = (suite "bidi" "test_bidi.py").overrideAttrs { LISTER_TEMPLATE_BUILT = listerTemplateFor pkgs; };
          thumbs = suite "thumbs" "test_thumbs.py";
          thumb-hook = suite "thumb-hook" "test_thumb_hook.py";
          thumb-route = suite "thumb-route" "test_thumb_route.py";
          thumbsctl = suite "thumbsctl" "test_thumbsctl.py";
          home-writes = suite "home-writes" "test_home_writes.py";
          buckets = suite "buckets" "test_buckets.py";
          bucket-api = suite "bucket-api" "test_bucket_api.py";
          bucket-menu = (suite "bucket-menu" "test_bucket_menu.py").overrideAttrs { LISTER_TEMPLATE_BUILT = listerTemplateFor pkgs; };
          scheme = (suite "scheme" "test_scheme.py").overrideAttrs { LISTER_TEMPLATE_BUILT = listerTemplateFor pkgs; };
          listing-truth = (suite "listing-truth" "test_listing_truth.py").overrideAttrs { LISTER_TEMPLATE_BUILT = listerTemplateFor pkgs; };

          socket = pkgs.runCommand "gluck-files-socket" { } ''
            set -o pipefail
            export LISTER_SRC=${listerSrcFor pkgs}
            export SOCKET_ACTIVATE=${pkgs.systemd}/bin/systemd-socket-activate
            ${py}/bin/python3 -u ${./lister/test_socket.py} 2>&1 | tee $out
          '';

          media-stack = pkgs.runCommand "gluck-files-media-stack" {
            nativeBuildInputs = [ py pkgs.caddy pkgs.garage_1_x ];
            LISTER_SRC = listerSrcFor pkgs;
            MEDIA_CADDYFILE = let
              headers = pkgs.lib.concatStringsSep "\n" (pkgs.lib.mapAttrsToList
                (name: value: ">${name} ${builtins.toJSON value}") mediaHeaders);
              authelia = ''
                uri /api/authz/forward-auth
                copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
              '';
              site = port: bearerClients: ''
                :${toString port} {
                  route {
                    ${import ./lib/media-document-policy.nix}
                    ${import ./lib/thumb-policy.nix}
                    header {
                      ${headers}
                    }
                    request_header -Remote-User
                    request_header -Remote-Groups
                    request_header -Remote-Email
                    request_header -Remote-Name
                    request_header -Remote-Principal
                    request_header -Remote-Client
                    ${if bearerClients == [ ] then ''
                      forward_auth 127.0.0.1:28091 {
                        ${authelia}
                      }
                    '' else ''
                      @no-bearer-token not header_regexp Authorization "^Bearer [A-Za-z0-9._~+/-]+=*$"
                      forward_auth @no-bearer-token 127.0.0.1:28091 {
                        ${authelia}
                      }
                      @bearer-token header_regexp Authorization "^Bearer [A-Za-z0-9._~+/-]+=*$"
                      forward_auth @bearer-token 127.0.0.1:28092 {
                        uri /verify/gluck-files
                        copy_headers Remote-User Remote-Groups Remote-Principal Remote-Client
                      }
                    ''}
                    ${import ./lib/media-route.nix {
                      inherit bearerClients;
                      listerAddress = "@LISTER@";
                      garageAddress = "@GARAGE@";
                      media = {
                        webRoot = pkgs.emptyDirectory;
                        bucketHost = "media.kelliher.info";
                        apiAddress = "@MEDIAAPI@";
                      };
                    }}
                    reverse_proxy @LISTER@
                  }
                  handle_errors {
                    header {
                      ${headers}
                    }
                    respond "" {err.status_code}
                  }
                }
              '';
            in pkgs.writeText "files-media-test-Caddyfile" ''
              {
                auto_https off
                admin off
              }
              ${site 28780 [ "aguatv-tv" "media-device" ]}
              ${site 28781 [ ]}
            '';
          } ''
            set -euo pipefail
            python3 ${./lister/test_media_stack.py} 2>&1 | tee $out
          '';

          # What the module SHIPS, not what the tests assemble. The suites copy
          # every .py file into one directory; the unit executes a store path
          # built from an explicit list. Those disagreed once, in portero, and
          # the units died on ModuleNotFoundError while every suite was green.
          packaging = pkgs.runCommand "gluck-files-packaging" { } ''
            set -o pipefail
            SRC=${listerSrcFor pkgs}
            for m in acl.py lister.py aclctl.py thumbs.py thumbrender.py thumbsctl.py; do
              test -f "$SRC/$m" || { echo "MISSING from shipped tree: $m"; exit 1; }
            done
            if ls "$SRC" | grep -q '^test_'; then
              echo "test files leaked into the runtime closure"; exit 1
            fi
            tpl=$(mktemp); echo '<h1>{{ heading }}</h1>' > "$tpl"
            LISTER_TEMPLATE=$tpl LISTER_ACL_DB=$PWD/acl-check.db \
            AWS_ACCESS_KEY_ID=t AWS_SECRET_ACCESS_KEY=t AWS_EC2_METADATA_DISABLED=true \
            ${py}/bin/python3 -c "
import sys; sys.path.insert(0, '$SRC')
import lister, acl, aclctl, thumbs, thumbsctl
assert thumbs.can('image'), 'Pillow is missing from the shipped python'
import os; assert os.path.exists(thumbs.RENDERER), 'renderer is missing from the shipped tree'
print('gateway, acl, the admin CLI and the thumbnail tools all import from the shipped tree')
" 2>&1 | tee $out
          '';
        });

      # doc/CLI.md
      packages = forAllSystems (system:
        let pkgs = nixpkgs.legacyPackages.${system}; in {
          lister-src = listerSrcFor pkgs;

          files-cli = pkgs.runCommand "files-cli" { } ''
            install -Dm444 ${./cli/files/command.toml} $out/files/command.toml
          '';

          files-cli-install = pkgs.writeShellApplication {
            name = "files-cli-install";
            runtimeInputs = [ pkgs.coreutils ];
            text = ''
              dest="''${XDG_CONFIG_HOME:-$HOME/.config}/hush/commands/files"
              mkdir -p "$dest"
              install -m444 ${./cli/files/command.toml} "$dest/command.toml"
              echo "installed $dest/command.toml"
              if [ ! -e "$dest/secrets.toml" ]; then
                echo "no secrets.toml: run 'hush secrets set files' or write it by hand" >&2
              fi
            '';
          };
        });
    };
}
