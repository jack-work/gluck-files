#!/usr/bin/env python3
"""Every link the lister builds from a key stays on this site and names that key.

An uploader picks key names. Before path_href a root key '\\evil.com' rendered
as href '/\\evil.com', which a browser reads as '//evil.com': a link off the
site planted in the listing. The resolver below does what a browser does to an
href before it resolves it (trim C0 and space, drop tab and newline, read a
backslash as a slash), then checks origin and round trip.
"""

import re
import unittest
from urllib.parse import unquote, urljoin, urlsplit

from test_gateway import OBJECTS, Base, L

PAGE = "https://files.example/dad/sub/"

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
)


def browser_resolve(href):
    href = href.strip("".join(map(chr, range(0x21))))
    href = re.sub(r"[\t\n\r]", "", href).replace("\\", "/")
    return urljoin(PAGE, href)


class PathHref(unittest.TestCase):
    def assert_same_origin_and_faithful(self, key, href):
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

    def test_crumbs_and_parent_are_encoded(self):
        crumbs = L.crumbs_for("\\evil.com/a#b/")
        self.assertEqual([c["href"] for c in crumbs], ["/%5Cevil.com/", "/%5Cevil.com/a%23b/"])
        self.assertEqual(L.parent_of("\\evil.com/a#b/"), "/%5Cevil.com/")

    def test_the_root_is_slash(self):
        self.assertEqual(L.path_href(""), "/")
        self.assertEqual(L.parent_of("dad/"), "/")


class InTheListing(Base):
    KEYS = ["\\evil.com", "\\evil.com.d/x.txt", "/\\evil.com", "hash#tag.txt"]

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
