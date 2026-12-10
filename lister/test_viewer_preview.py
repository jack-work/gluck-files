#!/usr/bin/env python3
"""The preview page shows an image, a video or a sound inline, and the page's own
policy lets the browser load it. The rows are in fixtures/viewer-preview.json:
each names a stored object (name, Content-Type, Content-Disposition, size) and
what the stage must carry. A stage that carries an <img> the policy blocks is the
bug this defends: on files.kelliher.info a PNG's preview was a name, a size and
a Download button, because the viewer's policy had no img-src."""
import json
import os
import re
import unittest
from unittest.mock import Mock
from urllib.parse import quote

from test_gateway import Base, L

HERE = os.path.dirname(os.path.abspath(__file__))
ROWS = json.load(open(os.path.join(HERE, "fixtures", "viewer-preview.json")))["rows"]


def viewer_policy():
    for where in (os.path.join(HERE, "media-document-policy.nix"), os.path.join(HERE, "..", "lib", "media-document-policy.nix")):
        if os.path.exists(where):
            text = open(where).read()
            return dict((d.split()[0], d.split()[1:]) for d in re.search(r'>Content-Security-Policy "([^"]+)"', text).group(1).split(";") if d.strip())
    raise FileNotFoundError("media-document-policy.nix")


KNOWN = {"default-src", "script-src", "object-src", "media-src", "img-src", "style-src", "font-src",
         "base-uri", "form-action", "frame-ancestors"}


def allows_self(policy, directive):
    sources = policy.get(directive, policy.get("default-src", ["'none'"]))
    return "'self'" in sources


class Preview(Base):
    def test_every_row(self):
        L.ACL.grant("user:dad", "dad/", "read", "admin")
        policy = viewer_policy()
        self.assertLessEqual(set(policy), KNOWN, "a directive beyond the known set")
        for directive in ("img-src", "media-src"):
            self.assertEqual(policy.get(directive), ["'self'"], directive + " must be this site only")
        original = L.s3.head_object
        try:
            for row in ROWS:
                with self.subTest(row["name"]):
                    meta = {"ContentType": row["content_type"], "ContentLength": row["size"]}
                    if row["disposition"]:
                        meta["ContentDisposition"] = row["disposition"]
                    L.s3.head_object = Mock(return_value=meta)
                    uri = "/dad/" + row["name"]
                    r = self.get("/_files/view?uri=" + quote(uri, safe=""))
                    self.assertEqual(r.status_code, 200)
                    body = r.get_data(as_text=True)
                    stage = re.search(r"<div class=stage>(.*?)</div>", body, re.S).group(1)
                    tags = re.findall(r"<(img|video|audio)\b[^>]*\bsrc=\"([^\"]*)\"", stage)
                    want = row["expect"]["element"]
                    self.assertEqual([t for t, _ in tags], [want] if want else [])
                    if want:
                        self.assertEqual(tags[0][1], uri)
                        self.assertTrue(allows_self(policy, row["expect"]["policy"]),
                                        f"{row['expect']['policy']} in media-document-policy.nix does not allow 'self'")
                    self.assertIn(f'href="{uri}?download=1"', body)
                    self.assertIn(L.human(row["size"]), body)
                    self.assertEqual("HEIC is the iPhone" in body, row["expect"]["heic_note"])
        finally:
            L.s3.head_object = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
