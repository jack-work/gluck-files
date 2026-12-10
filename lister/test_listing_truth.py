#!/usr/bin/env python3
"""The listing and the viewer say what is there: no promise of a preview that
will never come, counts that match what is shown, and one order for the grid
and the viewer's arrows. Rendered through the BUILT template
(LISTER_TEMPLATE_BUILT), or the source template when run by hand."""

import os
import re
from datetime import date, timedelta
import unittest
from urllib.parse import quote, unquote

from fakebucket import FakeBucket
from test_gateway import Base, L

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.environ.get("LISTER_TEMPLATE_BUILT") or os.path.join(HERE, "template.html.in")
WAIT = "preview on its way"


def tree():
    objs = {}
    for n in ("20250103_100000.jpg", "20250102_100000.jpg", "20250101_100000.jpg"):
        objs["c0ffee/photos/" + n] = b"j"
        objs["users/pilar/camera/" + n] = b"j"
    objs["users/pilar/camera/20250104_100000.mp4"] = b"v"
    for n in ("IMG_0002.JPG", "IMG_0001.JPG"):
        objs["c0ffee/photos/" + n] = b"j"
    objs[".thumbs/users/pilar/camera/20250103_100000.jpg.jpg"] = b"t"
    objs[".thumbs/users/pilar/camera/20250102_100000.jpg.jpg"] = b""
    for n in ("Screenshot_20250105-101010.jpg", "20250102_090000.jpg", "IMG-20250102-WA0001.jpg", "20250104_100000.jpg"):
        objs["c0ffee/mixed/" + n] = b"j"
    for d in range(1, 6):
        objs[f"c0ffee/paged/2025010{d}_100000.jpg"] = b"j"
    objs["c0ffee/paged/notes.txt"] = b"n"
    for i in range(205):
        objs[f"c0ffee/many/2024{i // 28 + 1:02d}{i % 28 + 1:02d}_120000.jpg"] = b"j"
    for n in ("bravo.pdf", "Alpha.pdf", "charlie.txt", ".dotfile", ".other"):
        objs["c0ffee/docs/" + n] = b"d"
    for n in ("song-c0de.mp3", "notes-c0de.txt", "scan-c0de.pdf", "bundle-c0de.tar.gz"):
        objs["c0ffee/kinds/" + n] = b"k"
    for n in ("trailing-dot-c0de.", "plain-c0de.txt", "dots-c0de./inside.txt", "fine-c0de/inside.txt"):
        objs["c0ffee/odd/" + n] = b"o"
    return objs


class Tree(Base):
    def setUp(self):
        super().setUp()
        self.template = L.PAGE_TEMPLATE
        with open(TEMPLATE, encoding="utf-8") as fh:
            L.PAGE_TEMPLATE = L.app.jinja_env.from_string(fh.read())
        self.bucket = FakeBucket(tree(), page=1000)
        self.places = L.PLACES.at, L.PLACES.outer
        L.PLACES.at = lambda bucket, key, ensure=False: (self.bucket, "files", key)
        L.PLACES.outer = lambda bucket, key: ""
        for perm in ("read", "list"):
            L.ACL.grant("user:pilar", "users/pilar/", perm, "t")
            L.ACL.grant("user:admin", "", perm, "t")

    def tearDown(self):
        L.PAGE_TEMPLATE = self.template
        L.PLACES.at, L.PLACES.outer = self.places
        super().tearDown()

    def page(self, path, user="admin"):
        r = self.get(path, user=user)
        self.assertEqual(r.status_code, 200, r.data[:200])
        return r.get_data(as_text=True)

    def tile(self, body, name):
        m = re.search(r'<div class="p-tile[^"]*"[^>]*><a[^>]*>((?:(?!</a>).)*' + re.escape(name) + r"(?:(?!</a>).)*)</a>", body, re.S)
        self.assertIsNotNone(m, name)
        return m.group(0)


class Truth(Tree):
    def test_no_preview_is_promised_where_none_is_made(self):
        body = self.page("/c0ffee/photos/")
        self.assertFalse(WAIT in body)

    def test_a_home_tile_waits_only_for_a_preview_not_yet_made(self):
        body = self.page("/users/pilar/camera/", user="pilar")
        self.assertIn("<img", self.tile(body, "20250103_100000.jpg"))
        self.assertFalse(WAIT in self.tile(body, "20250102_100000.jpg"))
        self.assertIn(WAIT, self.tile(body, "20250101_100000.jpg"))

    def test_marks_are_drawn_not_left_as_placeholders(self):
        body = self.page("/users/pilar/camera/?select=1&pick=20250103_100000.jpg", user="pilar")
        self.assertIn("picked", self.tile(body, "20250103_100000.jpg"))
        self.assertIn('href="#ic-play"', self.tile(body, "20250104_100000.mp4"))
        self.assertFalse("@@" in body)

    def test_the_tally_counts_the_files_the_page_shows(self):
        body = self.page("/c0ffee/docs/")
        self.assertEqual(re.search(r"<h1>.*?</h1><p>(.*?)</p>", body).group(1), "3 files \u00b7 3 B")

    def test_photos_run_newest_day_first_whatever_the_name_pattern(self):
        body = self.page("/c0ffee/mixed/")
        days = re.findall(r'<div class="p-day"><h2>([^<]*)</h2>', body)
        self.assertEqual(days, ["Sun 5 Jan 2025", "Sat 4 Jan 2025", "Thu 2 Jan 2025"])
        names = re.findall(r'uri=%2Fc0ffee%2Fmixed%2F([^"]+)"', body)
        self.assertEqual(names, ["Screenshot_20250105-101010.jpg", "20250104_100000.jpg",
                                 "IMG-20250102-WA0001.jpg", "20250102_090000.jpg"])

    def test_other_files_run_by_name_like_the_folders(self):
        body = self.page("/c0ffee/docs/")
        rows = [re.sub("<[^>]+>", "", m) for m in re.findall(r'<span class="nm">(.*?)</span><span class="sz">', body)]
        self.assertEqual(rows, ["Alpha.pdf", "bravo.pdf", "charlie.txt"])

    def test_paging_says_which_photos_are_shown(self):
        def more(body):
            m = re.search(r'<div class="p-more">(.*?)</div>', body)
            return re.sub(r"<[^>]+>", "|", m.group(1)).strip("|") if m else None
        body = self.page("/c0ffee/paged/?limit=2")
        self.assertEqual(more(body), "Show next 2||1 to 2 of 5")
        nxt = re.search(r'<div class="p-more"><a class="p-btn" href="([^"]+)"', body).group(1).replace("&amp;", "&")
        body = self.page(nxt)
        self.assertEqual(more(body), "Show next 1||3 to 4 of 5||Newest")
        nxt = re.search(r'<div class="p-more"><a class="p-btn" href="([^"]+)"', body).group(1).replace("&amp;", "&")
        self.assertEqual(more(self.page(nxt)), "5 to 5 of 5||Newest")

    def arrows(self, key):
        r = self.get("/_files/view?uri=" + quote("/" + key, safe=""), user="admin")
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        return {side: unquote(name) for side, name in re.findall(r"class='arrow (\w)' href=\"[^\"]*%2F([^\"%]+)\"", body)}

    def test_the_viewer_steps_through_the_grid_in_its_order(self):
        body = self.page("/c0ffee/photos/")
        grid = re.findall(r'uri=%2Fc0ffee%2Fphotos%2F([^"]+)"', body)
        self.assertEqual(grid[-2:], ["IMG_0002.JPG", "IMG_0001.JPG"])
        for i, name in enumerate(grid):
            want = {}
            if i:
                want["l"] = grid[i - 1]
            if i + 1 < len(grid):
                want["r"] = grid[i + 1]
            self.assertEqual(self.arrows("c0ffee/photos/" + name), want, name)

    def back(self, key, extra=""):
        body = self.get("/_files/view?uri=" + quote("/" + key, safe="") + extra, user="admin").get_data(as_text=True)
        return re.search(r'<a href="([^"]*)" aria-label=Back>', body).group(1).replace("&amp;", "&")

    def test_back_from_the_viewer_lands_on_the_page_and_tile_it_came_from(self):
        self.assertEqual(self.back("c0ffee/paged/20250103_100000.jpg"), "/c0ffee/paged/#t-20250103_100000.jpg")
        first = self.page("/c0ffee/many/")
        grid = re.findall(r'uri=%2Fc0ffee%2Fmany%2F([^"]+)"', first)
        nxt = re.search(r'<div class="p-more"><a class="p-btn" href="([^"]+)"', first).group(1).replace("&amp;", "&")
        second = self.page(nxt)
        name = re.findall(r'uri=%2Fc0ffee%2Fmany%2F([^"]+)"', second)[2]
        href = self.back("c0ffee/many/" + name)
        self.assertEqual(href, nxt + "#t-" + name)
        self.assertIn('id="t-' + name + '"', second)
        self.assertEqual(len(grid), 200)

    def test_back_keeps_a_page_size_the_reader_chose(self):
        first = self.page("/c0ffee/many/?order=desc&limit=50")
        self.assertIn("uri=%2Fc0ffee%2Fmany%2F", first)
        self.assertTrue(all(h.endswith("&amp;limit=50") for h in re.findall(r'href="(/_files/view\?uri=%2Fc0ffee%2Fmany%2F[^"]+)"', first)))
        nxt = re.search(r'<div class="p-more"><a class="p-btn" href="([^"]+)"', first).group(1).replace("&amp;", "&")
        second = self.page(nxt)
        name = re.findall(r'uri=%2Fc0ffee%2Fmany%2F([^"&]+)&amp;limit=50"', second)[10]
        self.assertEqual(self.back("c0ffee/many/" + name, "&limit=50"), nxt + "#t-" + name)

    def test_an_empty_name_outside_a_home_does_not_offer_uploads(self):
        body = self.page("/c0ffee/no-such-c0de/")
        self.assertTrue("<h2>Nothing here</h2><p>No files are stored under this name.</p>" in body)
        self.assertFalse("you upload" in body)
        L.ACL.grant("user:pilar", "users/pilar/", "write", "t")
        body = self.page("/users/pilar/empty-c0de/", user="pilar")
        self.assertTrue("<h2>Nothing here yet</h2>" in body and "Upload photos" in body)

    def test_a_day_heading_names_the_month_its_save_link_saves(self):
        body = self.page("/users/pilar/camera/", user="pilar")
        saves = re.findall(r'<a class="save" href="([^"]+)">.*?</svg> ([^<]+)</a>', body)
        self.assertTrue(saves)
        for href, label in saves:
            self.assertTrue(href.endswith("month=2025-01"), href)
            self.assertEqual(label, "Save Jan")

    def test_day_headings_are_headings(self):
        body = self.page("/c0ffee/photos/")
        self.assertEqual(re.findall(r"<h2>([^<]*)</h2>", body)[:2], ["Fri 3 Jan 2025", "Thu 2 Jan 2025"])

    def test_a_picked_tile_says_so_in_words(self):
        body = self.page("/users/pilar/camera/?select=1&pick=20250103_100000.jpg", user="pilar")
        self.assertIn('<span class="vh">, picked</span>', self.tile(body, "20250103_100000.jpg"))
        self.assertIn('<span class="vh">, not picked</span>', self.tile(body, "20250101_100000.jpg"))
        self.assertFalse('class="vh"' in self.page("/users/pilar/camera/", user="pilar").split("</style>")[-1])

    def test_a_missing_or_refused_viewer_link_answers_a_page_with_a_way_out(self):
        for uri, status, title in (("/c0ffee/photos/gone-c0de.jpg", 404, "Not found"),
                                   ("relative", 403, "Not shared with you")):
            r = self.get("/_files/view?uri=" + quote(uri, safe=""), user="admin")
            body = r.get_data(as_text=True)
            self.assertEqual(r.status_code, status)
            self.assertIn(f"<title>{title}</title>", body)
            self.assertIn("<meta name=viewport", body)
            self.assertIn('<a href="/">Your files</a>', body)

    def test_a_row_wears_the_play_glyph_only_for_what_plays(self):
        body = self.page("/c0ffee/kinds/")
        rows = dict((re.sub("<[^>]+>", "", nm), icon) for icon, nm in
                    re.findall(r'<a class="p-row"[^>]*><svg[^>]*><use href="#([^"]+)"/></svg><span class="nm">(.*?)</span>', body))
        self.assertEqual(rows, {"bundle-c0de.tar.gz": "ic-doc", "notes-c0de.txt": "ic-doc",
                                "scan-c0de.pdf": "ic-doc", "song-c0de.mp3": "ic-play"})

    def test_a_name_that_cannot_be_opened_does_not_look_or_read_like_a_link(self):
        body = self.page("/c0ffee/odd/")
        cards = re.findall(r'<a class="p-card"([^>]*)>(.*?)</a>', body)
        rows = re.findall(r'<a class="p-row"([^>]*)>(.*?)</a>', body)
        note = "cannot be opened from here"
        for attrs, inner in cards + rows:
            text = re.sub("<[^>]+>", "", inner)
            if "href=" in attrs:
                self.assertNotIn(note, attrs + inner, text)
            else:
                self.assertIn('title="This name ' + note + '"', attrs, text)
                self.assertIn('<span class="vh">, ' + note + "</span>", inner, text)
        self.assertEqual(sorted("href=" in a for a, _ in cards + rows), [False, False, True, True])
        self.assertIn(".p-card:not([href]), .p-row:not([href]) { border-style: dashed;", body)

    def test_a_cut_listing_says_so_in_its_tally(self):
        grid = L.GRID_MAX
        L.GRID_MAX = 50
        self.bucket = FakeBucket(tree(), page=20)
        try:
            body = self.page("/c0ffee/many/")
        finally:
            L.GRID_MAX = grid
        self.assertEqual(re.search(r"<h1>.*?</h1><p>(.*?)</p>", body).group(1), "60+ files \u00b7 60 B+")
        self.assertNotIn("truncated", body.split("</style>")[-1])
        self.assertEqual(re.search(r"<h1>.*?</h1><p>(.*?)</p>", self.page("/c0ffee/docs/")).group(1), "3 files \u00b7 3 B")

    def test_a_one_letter_crumb_is_still_a_whole_target(self):
        body = self.page("/c0ffee/photos/")
        self.assertIn(".p-crumbs a { min-width: 24px;", body)
        self.assertIn("@media (pointer: coarse) { .p-crumbs a { min-width: 44px; } }", body)

    def test_the_crumb_separators_sit_on_the_line_of_the_names(self):
        self.assertIn(".p-crumbs { display: flex; flex-wrap: wrap; align-items: baseline;", self.page("/c0ffee/photos/"))

    def test_the_page_ships_only_the_icons_it_draws(self):
        with open(TEMPLATE, encoding="utf-8") as fh:
            source = fh.read()
        defined = set(re.findall(r'<symbol id="([^"]+)"', source))
        drawn = set(re.findall(r'<use href="#([^"]+)"', source))
        self.assertTrue(defined)
        self.assertEqual(defined - drawn, set())


ROWS = __import__("json").load(open(os.path.join(HERE, "fixtures", "listing-truth.json")))["rows"]


def built(spec):
    objs = {}
    for part in spec:
        for i in range(part.get("photos", 0)):
            day = date(2019, 1, 1) + timedelta(days=i)
            objs[f"{part['prefix']}{day:%Y%m%d}_120000.jpg"] = b"j"
        for k in part.get("keys", []):
            objs[part["prefix"] + k] = b"k"
    return objs


class Rows(Tree):
    def test_rows(self):
        for row in ROWS:
            with self.subTest(row["name"]):
                self.bucket.objects.clear()
                self.bucket.objects.update(built(row["tree"]))
                folder = row["viewer"]["folder"]
                grid = sorted((k[len(folder):] for k in self.bucket.objects if k.startswith(folder)), key=L.grid_key)
                me = grid[row["viewer"]["open"]]
                body = self.page("/_files/view?uri=" + quote("/" + folder + me, safe=""), user=row["as"])
                arrows = {side: unquote(name) for side, name in re.findall(r"class='arrow (\w)' href=\"[^\"]*%2F([^\"%&]+)", body)}
                want = {side: grid[i] for side, i in row["expect"]["arrows"].items() if i is not None}
                self.assertEqual(arrows, want)
                if row["expect"].get("back_holds_tile"):
                    back = re.search(r'<a href="([^"]*)" aria-label=Back>', body).group(1).replace("&amp;", "&")
                    page, _, frag = back.partition("#")
                    self.assertEqual(frag, "t-" + me)
                    self.assertTrue('id="t-' + me + '"' in self.page(page, user=row["as"]), "Back's page lacks the tile: " + back)


if __name__ == "__main__":
    unittest.main(verbosity=2)
