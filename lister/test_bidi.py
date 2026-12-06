#!/usr/bin/env python3
"""A name cannot hide what it is behind bidi format characters.

'invoice<U+202E>gpj.exe' displays as 'invoiceexe.jpg' if the override is
rendered. Every bidi format character in a shown name (U+202A to 202E, 2066 to
2069, 200E, 200F, 061C) becomes a visible escape; the href keeps the real key.
The listing is rendered through the BUILT template (LISTER_TEMPLATE_BUILT), or
the source template when run by hand.
"""

import os
import re
import unittest

from test_gateway import OBJECTS, Base, L

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.environ.get("LISTER_TEMPLATE_BUILT") or os.path.join(HERE, "template.html.in")

CONTROLS = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c"
SPOOF = "c0ffee/invoice\u202egpj.exe"
FOLDER = "c0ffee/RLO-\u202eabc/x.txt"


class VisibleName(unittest.TestCase):
    def test_every_bidi_format_character_is_escaped(self):
        for ch in CONTROLS:
            self.assertEqual(L.visible_name("a" + ch + "b"), f"a<U+{ord(ch):04X}>b")

    def test_the_spoofed_extension_shows(self):
        self.assertEqual(L.visible_name("invoice\u202egpj.exe"), "invoice<U+202E>gpj.exe")

    def test_ordinary_right_to_left_text_is_left_alone(self):
        for name in ("\u05e9\u05dc\u05d5\u05dd.txt", "\u0645\u0631\u062d\u0628\u0627.pdf", "plain.txt"):
            self.assertEqual(L.visible_name(name), name)


class InTheListing(Base):
    def setUp(self):
        super().setUp()
        self.template = L.PAGE_TEMPLATE
        with open(TEMPLATE, encoding="utf-8") as fh:
            L.PAGE_TEMPLATE = L.app.jinja_env.from_string(fh.read())
        OBJECTS[SPOOF] = 10
        OBJECTS[FOLDER] = 10
        L.ACL.grant("user:admin", "", "list", "t")
        L.ACL.grant("user:admin", "", "read", "t")

    def tearDown(self):
        L.PAGE_TEMPLATE = self.template
        OBJECTS.pop(SPOOF, None)
        OBJECTS.pop(FOLDER, None)
        super().tearDown()

    def page(self, path):
        r = self.get(path, user="admin")
        self.assertEqual(r.status_code, 200, r.data[:200])
        return r.get_data(as_text=True)

    def test_a_listing_shows_the_escape_and_links_the_real_key(self):
        body = self.page("/c0ffee/")
        self.assertIn("invoice&lt;U+202E&gt;gpj.exe", body)
        self.assertIn("RLO-&lt;U+202E&gt;abc", body)
        self.assertIn("invoice%E2%80%AEgpj.exe", body)
        self.assertIn("/c0ffee/RLO-%E2%80%AEabc/", body)
        self.assertFalse(re.search(f"[{CONTROLS}]", body))

    def test_crumbs_heading_and_title_show_the_escape(self):
        body = self.page("/c0ffee/RLO-%E2%80%AEabc/")
        self.assertFalse(re.search(f"[{CONTROLS}]", body))
        self.assertIn("<h1>RLO-&lt;U+202E&gt;abc</h1>", body)
        self.assertIn("<title>/c0ffee/RLO-&lt;U+202E&gt;abc/", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
