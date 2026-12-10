#!/usr/bin/env python3
"""The listing and the viewer say what is there: no promise of a preview that
will never come, counts that match what is shown, and one order for the grid
and the viewer's arrows. The cases are rows in fixtures/listing-truth.json;
this file builds each row's tree and runs its checks. Rendered through the
BUILT template (LISTER_TEMPLATE_BUILT), or the source template when run by hand."""

import json
import os
import re
import unittest
from datetime import date, timedelta
from urllib.parse import quote, unquote

from botocore.exceptions import ClientError

from fakebucket import FakeBucket
from test_gateway import Base, L

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.environ.get("LISTER_TEMPLATE_BUILT") or os.path.join(HERE, "template.html.in")
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "listing-truth.json")))


def built(spec):
    if isinstance(spec, str):
        spec = FIXTURE["trees"][spec]
    objs = {}
    for part in spec:
        for k, v in part.get("keys", {}).items():
            objs[k] = v.encode()
        dated = part.get("dated")
        if dated:
            start = date.fromisoformat(dated["from"])
            for i in range(dated["count"]):
                if dated["by"] == "day28":
                    day = date(start.year, start.month + i // 28, i % 28 + 1)
                else:
                    day = start + timedelta(days=i)
                objs[f"{part['prefix']}{day:%Y%m%d}_120000.jpg"] = b"j"
    return objs


def main(body):
    return body.split("</style>")[-1]


class Rows(Base):
    def setUp(self):
        super().setUp()
        self.saved = L.PAGE_TEMPLATE, L.GRID_MAX, L.PLACES.at, L.PLACES.outer
        with open(TEMPLATE, encoding="utf-8") as fh:
            L.PAGE_TEMPLATE = L.app.jinja_env.from_string(fh.read())

    def tearDown(self):
        L.PAGE_TEMPLATE, L.GRID_MAX, L.PLACES.at, L.PLACES.outer = self.saved
        super().tearDown()

    def arm(self, row):
        for g in L.ACL.list_grants():
            L.ACL.revoke(g["subject"], g["path"], g["perm"])
        for perm in ("read", "list"):
            L.ACL.grant("user:pilar", "users/pilar/", perm, "t")
            L.ACL.grant("user:admin", "", perm, "t")
        setup = row.get("setup", {})
        for subject, path, perm in setup.get("grant", []):
            L.ACL.grant(subject, path, perm, "t")
        L.GRID_MAX = setup.get("grid_max", self.saved[1])
        bucket = FakeBucket(built(row["tree"]), page=setup.get("list_page", 1000))
        if setup.get("thumbs_fail"):
            plain = bucket.list_objects_v2

            def failing(**kw):
                if kw.get("Prefix", "").startswith(".thumbs/"):
                    raise ClientError({"Error": {"Code": "500"}}, "ListObjectsV2")
                return plain(**kw)
            bucket.list_objects_v2 = failing
        L.PLACES.at = lambda b, key, ensure=False: (bucket, "files", key)
        L.PLACES.outer = lambda b, key: ""
        return bucket

    def page(self, path, user, status=200):
        r = self.get(path, user=user)
        self.assertEqual(r.status_code, status, path)
        return r.get_data(as_text=True)

    def tile(self, body, name):
        m = re.search(r'<div class="p-tile[^"]*"[^>]*><a[^>]*>((?:(?!</a>).)*' + re.escape(name) + r"(?:(?!</a>).)*)</a>", body, re.S)
        self.assertIsNotNone(m, name)
        return m.group(0)

    def grid(self, body):
        return [unquote(h).rsplit("/", 1)[-1] for h in re.findall(r'href="/_files/view\?uri=([^"&]+)', body)]

    def more(self, body):
        m = re.search(r'<div class="p-more">(.*?)</div>', body)
        return re.sub(r"<[^>]+>", "|", m.group(1)).strip("|") if m else None

    def next_href(self, body):
        return re.search(r'<div class="p-more"><a class="p-btn" href="([^"]+)"', body).group(1).replace("&amp;", "&")

    def viewer(self, key, user, extra=""):
        return self.page("/_files/view?uri=" + quote("/" + key, safe="") + extra, user)

    def arrows(self, body):
        return {side: unquote(name) for side, name in re.findall(r"class='arrow (\w)' href=\"[^\"]*%2F([^\"%&]+)", body)}

    def back(self, body):
        return re.search(r'<a href="([^"]*)" aria-label=Back>', body).group(1).replace("&amp;", "&")

    def check(self, row, c, body):
        user = row["as"]
        if "status" in c:
            return
        if "tile" in c:
            t = self.tile(body, c["tile"])
            if "has" in c:
                self.assertIn(c["has"], t)
            if "lacks" in c:
                self.assertNotIn(c["lacks"], t)
            return
        if "has" in c:
            self.assertIn(c["has"], body if c.get("where") == "page" else main(body))
        elif "lacks" in c:
            self.assertNotIn(c["lacks"], body if c.get("where") == "page" else main(body))
        elif "title" in c:
            self.assertIn(f"<title>{c['title']}</title>", body)
        elif "tally" in c:
            self.assertEqual(re.search(r"<h1>.*?</h1><p>(.*?)</p>", body).group(1), c["tally"])
        elif "days" in c:
            self.assertEqual(re.findall(r'<div class="p-day"><h2>([^<]*)</h2>', body), c["days"])
        elif "days_start" in c:
            self.assertEqual(re.findall(r"<h2>([^<]*)</h2>", body)[:len(c["days_start"])], c["days_start"])
        elif "grid" in c:
            self.assertEqual(self.grid(body), c["grid"])
        elif "grid_end" in c:
            self.assertEqual(self.grid(body)[-len(c["grid_end"]):], c["grid_end"])
        elif "other_rows" in c:
            self.assertEqual([re.sub("<[^>]+>", "", m) for m in re.findall(r'<span class="nm">(.*?)</span><span class="sz">', body)], c["other_rows"])
        elif "more_chain" in c:
            for i, want in enumerate(c["more_chain"]):
                self.assertEqual(self.more(body), want)
                if i + 1 < len(c["more_chain"]):
                    body = self.page(self.next_href(body), user)
        elif "arrows_follow_grid" in c:
            keys = [unquote(h)[1:] for h in re.findall(r'href="/_files/view\?uri=([^"&]+)', body)]
            names = [k.rsplit("/", 1)[-1] for k in keys]
            for i, key in enumerate(keys):
                want = {}
                if i:
                    want["l"] = names[i - 1]
                if i + 1 < len(names):
                    want["r"] = names[i + 1]
                self.assertEqual(self.arrows(self.viewer(key, user)), want, key)
        elif "back" in c:
            self.assertEqual(self.back(self.viewer(c["back"]["key"], user)), c["back"]["equals"])
        elif "back_paged" in c:
            b = c["back_paged"]
            first = self.page(b["start"], user)
            if "first_page_tiles" in b:
                self.assertEqual(len(self.grid(first)), b["first_page_tiles"])
            if "viewer_links_end" in b:
                links = re.findall(r'href="(/_files/view\?uri=[^"]+)"', first)
                self.assertTrue(links and all(h.endswith(b["viewer_links_end"]) for h in links))
            url, body = b["start"], first
            for _ in range(b["next"]):
                url = self.next_href(body)
                body = self.page(url, user)
            keys = [unquote(h)[1:] for h in re.findall(r'href="/_files/view\?uri=([^"&]+)', body)]
            key = keys[b["index"]]
            name = key.rsplit("/", 1)[-1]
            self.assertEqual(self.back(self.viewer(key, user, b["extra"])), url + "#t-" + name)
            self.assertIn('id="t-' + name + '"', body)
        elif "saves" in c:
            saves = re.findall(r'<a class="save" href="([^"]+)">.*?</svg> ([^<]+)</a>', body)
            self.assertTrue(saves)
            for href, label in saves:
                self.assertTrue(href.endswith(c["saves"]["href_ends"]), href)
                self.assertEqual(label, c["saves"]["label"])
        elif "no_save_under" in c:
            for run in re.findall(r'<div class="p-day">(.*?)</div>', body, re.S):
                if f"<h2>{c['no_save_under']}</h2>" in run:
                    self.assertNotIn('class="save"', run)
        elif "row_icons" in c:
            rows = dict((re.sub("<[^>]+>", "", nm), icon) for icon, nm in
                        re.findall(r'<a class="p-row"[^>]*><svg[^>]*><use href="#([^"]+)"/></svg><span class="nm">(.*?)</span>', body))
            self.assertEqual(rows, c["row_icons"])
        elif "unopenable" in c:
            u = c["unopenable"]
            links = re.findall(r'<a class="p-card"([^>]*)>(.*?)</a>', body) + re.findall(r'<a class="p-row"([^>]*)>(.*?)</a>', body)
            for attrs, inner in links:
                text = re.sub("<[^>]+>", "", inner)
                if "href=" in attrs:
                    self.assertNotIn(u["note"], attrs + inner, text)
                else:
                    self.assertIn('title="This name ' + u["note"] + '"', attrs, text)
                    self.assertIn('<span class="vh">, ' + u["note"] + "</span>", inner, text)
            linked = sum("href=" in a for a, _ in links)
            self.assertEqual((linked, len(links) - linked), (u["linked"], u["unlinked"]))
        else:
            self.fail("unknown check " + json.dumps(c))

    def run_viewer(self, row, bucket):
        v, want = row["viewer"], row["expect"]
        folder = v["folder"]
        order = sorted((k[len(folder):] for k in bucket.objects if k.startswith(folder)), key=L.grid_key)
        name_of = lambda x: x if isinstance(x, str) else order[x]
        me = name_of(v["open"])
        body = self.viewer(folder + me, row["as"])
        self.assertEqual(self.arrows(body), {s: name_of(i) for s, i in want["arrows"].items() if i is not None})
        if want.get("back_holds_tile"):
            back = self.back(body)
            page, _, frag = back.partition("#")
            self.assertEqual(frag, "t-" + me)
            self.assertTrue('id="t-' + me + '"' in self.page(page, row["as"]), "Back's page lacks the tile: " + back)

    def test_rows(self):
        for row in FIXTURE["rows"]:
            with self.subTest(row["name"]):
                bucket = self.arm(row)
                if "viewer" in row:
                    self.run_viewer(row, bucket)
                    continue
                status = next((c["status"] for c in row["expect"] if "status" in c), 200)
                body = self.page(row["get"], row["as"], status) if row.get("get") else ""
                for c in row["expect"]:
                    self.check(row, c, body)


class Template(unittest.TestCase):
    def setUp(self):
        with open(TEMPLATE, encoding="utf-8") as fh:
            self.source = fh.read()

    def test_a_one_letter_crumb_is_still_a_whole_target(self):
        self.assertIn(".p-crumbs a { min-width: 24px;", self.source)
        self.assertIn("@media (pointer: coarse) { .p-crumbs a { min-width: 44px; } }", self.source)

    def test_the_crumb_separators_sit_on_the_line_of_the_names(self):
        self.assertIn(".p-crumbs { display: flex; flex-wrap: wrap; align-items: baseline;", self.source)

    def test_the_page_ships_only_the_icons_it_draws(self):
        defined = set(re.findall(r'<symbol id="([^"]+)"', self.source))
        drawn = set(re.findall(r'<use href="#([^"]+)"', self.source))
        self.assertTrue(defined)
        self.assertEqual(defined - drawn, set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
