#!/usr/bin/env python3
"""Every link the lister builds from a key stays on this site and names that key.

An uploader picks key names. Before path_href a root key '\\evil.com' rendered
as href '/\\evil.com', which a browser reads as '//evil.com': a link off the
site planted in the listing. The resolver below does what a browser does to an
href before it resolves it (trim C0 and space, drop tab and newline, read a
backslash as a slash), then checks origin and round trip.
"""

import os
import re
import unittest
from urllib.parse import unquote, urljoin, urlsplit

from test_gateway import OBJECTS, Base, L

PAGE = "https://files.example/dad/sub/"
HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.environ.get("LISTER_TEMPLATE_BUILT") or os.path.join(HERE, "template.html.in")

HOSTILE = (
    "\\evil.com",
    "/evil.com",
    "//evil.com",
    "/\\evil.com",
    "\\\\evil.com",
    "\\/evil.com",
    "\tevil.com",
    " //evil.com",
    "\t//evil.com",
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "data:text/html,x",
    "https://evil.com/x",
    "%2F%2Fevil.com",
    "%5Cevil.com",
    "%2f%5cevil.com",
    "hash#tag.txt",
    "what?.txt",
    "100%.txt",
    "a%20b.txt",
    "a/../../x",
    "./x",
    "..",
    "x/..",
    "a//b",
    "notes.",
    "trail ",
)

UNLINKED = ("/evil.com", "//evil.com", "/\\evil.com", " //evil.com", "\t//evil.com",
            "a/../../x", "./x", "..", "x/..", "a//b", "notes.", "trail ")


def browser_resolve(href):
    href = href.strip("".join(map(chr, range(0x21))))
    href = re.sub(r"[\t\n\r]", "", href).replace("\\", "/")
    return urljoin(PAGE, href)


class PathHref(unittest.TestCase):
    def assert_same_origin_and_faithful(self, key, href):
        if href is None:
            self.assertTrue(any(p in ("", ".", "..") or p.endswith((".", " "))
                                for p in key.rstrip("/").split("/")), key)
            return
        got = urlsplit(browser_resolve(href))
        self.assertEqual((got.scheme, got.netloc), ("https", "files.example"), (key, href))
        self.assertEqual(unquote(got.path), "/" + key, (key, href))
        self.assertEqual((got.query, got.fragment), ("", ""), (key, href))
        self.assertTrue(href.startswith("/") and not href.startswith("//"), (key, href))

    def test_a_hostile_root_key_stays_on_the_site(self):
        for key in HOSTILE:
            self.assert_same_origin_and_faithful(key, L.path_href(key))

    def test_a_hostile_directory_stays_on_the_site(self):
        for key in HOSTILE:
            self.assert_same_origin_and_faithful(key + "/", L.path_href(key + "/"))

    def test_a_hostile_name_below_a_folder_stays_on_the_site(self):
        for key in HOSTILE:
            self.assert_same_origin_and_faithful("dad/" + key, L.path_href("dad/" + key))

    def test_a_key_the_object_route_would_refuse_gets_no_link(self):
        for key in UNLINKED:
            self.assertIsNone(L.path_href(key), key)
            self.assertIsNone(L.path_href("dad/" + key), key)

    def test_a_bucket_root_key_named_like_a_route_gets_no_link(self):
        for key in ("_upload", "_upload/", "_save/x.txt", "_files/", "_thumb/a.jpg", "_media/",
                    "_media/a/b.mp3"):
            self.assertIsNone(L.path_href(key), key)
        for key in ("c0ffee/_upload/", "c0ffee/_media/a.mp3", "_uploads/", "upload/", "_Media/"):
            self.assertEqual(L.path_href(key), "/" + key, key)

    def test_crumbs_and_parent_are_encoded(self):
        crumbs = L.crumbs_for("\\evil.com/a#b/")
        self.assertEqual([c["href"] for c in crumbs], ["/%5Cevil.com/", "/%5Cevil.com/a%23b/"])
        self.assertEqual(L.parent_of("\\evil.com/a#b/"), "/%5Cevil.com/")

    def test_the_root_is_slash(self):
        self.assertEqual(L.path_href(""), "/")
        self.assertEqual(L.parent_of("dad/"), "/")


class InTheListing(Base):
    KEYS = ["\\evil.com", "\\evil.com.d/x.txt", "/\\evil.com", "hash#tag.txt", "_upload/x.txt", "_media"]

    def setUp(self):
        super().setUp()
        for k in self.KEYS:
            OBJECTS[k] = 1
        L.ACL.grant("user:admin", "", "list", "t")
        L.ACL.grant("user:admin", "", "read", "t")

    def tearDown(self):
        for k in self.KEYS:
            OBJECTS.pop(k, None)
        super().tearDown()

    def test_the_root_listing_links_no_other_site(self):
        r = self.get("/", user="admin")
        self.assertEqual(r.status_code, 200)
        hrefs = re.findall(r"href='([^']*)'", r.get_data(as_text=True))
        self.assertIn("/%5Cevil.com", hrefs)
        self.assertIn("/%5Cevil.com.d/", hrefs)
        self.assertIn("/hash%23tag.txt", hrefs)
        for href in hrefs:
            self.assertEqual(urlsplit(browser_resolve(href)).netloc, "files.example", href)
        self.assertFalse([h for h in hrefs if h.startswith(("/_upload", "/_media"))], hrefs)
        dirs, files, _, _ = L.listing("files", "")
        self.assertEqual([d["href"] for d in dirs if d["name"] == "_upload"], [None])
        self.assertEqual([f["href"] for f in files if f["name"] == "_media"], [None])

    def test_the_viewer_goes_back_to_the_root_from_a_route_named_folder(self):
        from unittest.mock import Mock
        head = L.s3.head_object
        L.s3.head_object = Mock(return_value={"ContentType": "image/jpeg", "ContentLength": 1})
        try:
            r = self.get("/_files/view?uri=%2F_upload%2Fx.jpg", user="admin")
        finally:
            L.s3.head_object = head
        self.assertEqual(r.status_code, 200, r.data[:200])
        self.assertIn('<a href="/" aria-label=Back>', r.get_data(as_text=True))


class UnlinkedInThePage(Base):
    KEYS = ["c0ffee/dir./x.txt", "c0ffee/notes.", "c0ffee/fine.txt"]

    def setUp(self):
        super().setUp()
        self.template = L.PAGE_TEMPLATE
        with open(TEMPLATE, encoding="utf-8") as fh:
            L.PAGE_TEMPLATE = L.app.jinja_env.from_string(fh.read())
        for k in self.KEYS:
            OBJECTS[k] = 1
        L.ACL.grant("user:admin", "", "list", "t")
        L.ACL.grant("user:admin", "", "read", "t")

    def tearDown(self):
        L.PAGE_TEMPLATE = self.template
        for k in self.KEYS:
            OBJECTS.pop(k, None)
        super().tearDown()

    def test_unreachable_names_render_without_links(self):
        r = self.get("/c0ffee/", user="admin")
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        hrefs = re.findall(r'href="([^"]*)"', body)
        self.assertIn("/c0ffee/fine.txt", hrefs)
        self.assertTrue('<a class="p-card" title="This name cannot be opened from here"><svg' in body)
        self.assertTrue('<a class="p-row" title="This name cannot be opened from here"><svg' in body)
        self.assertNotIn("None", hrefs)
        self.assertFalse([h for h in hrefs if "dir." in h or "notes." in h])
        dirs, files, _, _ = L.listing("files", "c0ffee/")
        self.assertEqual([d["href"] for d in dirs], [None])
        self.assertEqual(sorted((f["name"], f["href"]) for f in files),
                         [("fine.txt", "/c0ffee/fine.txt"), ("notes.", None)])

    def test_a_typed_folder_the_listing_cannot_link_is_404_not_500(self):
        L.ACL.grant("user:c0ffee", "users/c0ffee/", "list", "t")
        for path, user in (("/c0ffee/dir./", "admin"), ("/c0ffee/trail%20/", "admin"),
                           ("/c0ffee/dir.", "admin"), ("/users/c0ffee/Misc./", "c0ffee"),
                           ("/users/c0ffee/Misc./?select=1", "c0ffee")):
            self.assertEqual(self.get(path, user=user).status_code, 404, path)
        self.assertEqual(self.get("/c0ffee/", user="admin").status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
