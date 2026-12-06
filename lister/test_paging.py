#!/usr/bin/env python3
"""A listing says 'truncated' only when Garage holds more than it showed.

It used to stop on the count alone, so a folder of exactly MAX_KEYS entries
claimed to be cut short. Garage is a fake that pages 1000 keys at a time and
sets IsTruncated the way S3 does.
"""

import unittest
from datetime import datetime, timezone

from test_gateway import Base, L, fake_list

WHEN = datetime(2026, 1, 1, tzinfo=timezone.utc)


def paged(keys, page=1000):
    keys = sorted(keys)

    def list_objects_v2(Prefix="", ContinuationToken=None, MaxKeys=1000, **_):
        start = int(ContinuationToken or 0)
        mine = [k for k in keys if k.startswith(Prefix)]
        chunk = mine[start:start + min(page, MaxKeys)]
        more = start + len(chunk) < len(mine)
        out = {"Contents": [{"Key": k, "Size": 1, "LastModified": WHEN} for k in chunk],
               "CommonPrefixes": [], "IsTruncated": more}
        if more:
            out["NextContinuationToken"] = str(start + len(chunk))
        return out
    return list_objects_v2


class Truncation(Base):
    def tearDown(self):
        L.s3.list_objects_v2 = fake_list
        super().tearDown()

    def folder(self, n, max_keys=2000):
        L.s3.list_objects_v2 = paged(f"c0ffee/{i:05d}.txt" for i in range(n))
        dirs, files, truncated, shown = L.listing("files", "c0ffee/", max_keys)
        return len(files), truncated, shown

    def test_one_under_the_limit_is_whole(self):
        self.assertEqual(self.folder(1999), (1999, False, 1999))

    def test_exactly_the_limit_is_whole(self):
        self.assertEqual(self.folder(2000), (2000, False, 2000))

    def test_one_over_the_limit_is_truncated(self):
        self.assertEqual(self.folder(2001), (2000, True, 2000))

    def test_a_limit_inside_a_page_is_truncated_only_when_more_remain(self):
        self.assertEqual(self.folder(1000, max_keys=1000), (1000, False, 1000))
        self.assertEqual(self.folder(1500, max_keys=1000), (1000, True, 1000))


def stuck(**_):
    stuck.calls += 1
    return {"Contents": [], "CommonPrefixes": [], "IsTruncated": True, "NextContinuationToken": "7e1a"}


class StuckToken(Base):
    def tearDown(self):
        L.s3.list_objects_v2 = fake_list
        super().tearDown()

    def test_a_repeated_token_ends_the_listing_as_truncated(self):
        stuck.calls = 0
        L.s3.list_objects_v2 = stuck
        dirs, files, truncated, shown = L.listing("files", "c0ffee/")
        self.assertEqual((dirs, files, truncated, shown), ([], [], True, 0))
        self.assertEqual(stuck.calls, 2)


def cycling(**kw):
    cycling.calls += 1
    nxt = {None: "7e1a", "7e1a": "c0de", "c0de": "7e1a"}[kw.get("ContinuationToken")]
    return {"Contents": [], "CommonPrefixes": [], "IsTruncated": True, "NextContinuationToken": nxt}


def tokenless(**_):
    return {"Contents": [{"Key": "c0ffee/a.txt", "Size": 1, "LastModified": WHEN}],
            "CommonPrefixes": [], "IsTruncated": True}


def endless(**kw):
    endless.calls += 1
    return {"Contents": [], "CommonPrefixes": [], "IsTruncated": True,
            "NextContinuationToken": f"c0de{endless.calls:08x}"}


class EndlessTokens(Base):
    """A Garage that hands out a fresh token with no rows on every page must not
    hold a lister thread forever."""

    def tearDown(self):
        L.s3.list_objects_v2 = fake_list
        super().tearDown()

    def test_the_listing_stops_at_its_page_cap_as_truncated(self):
        endless.calls = 0
        L.s3.list_objects_v2 = endless
        self.assertEqual(L.listing("files", "c0ffee/", 2000), ([], [], True, 0))
        self.assertEqual(endless.calls, L.pages_for(2000))

    def test_the_thumbs_scan_stops_at_its_page_cap(self):
        endless.calls = 0
        L.s3.list_objects_v2 = endless
        self.assertEqual(L.thumbs_for(L.s3, "files", "c0ffee/"), {})
        self.assertEqual(endless.calls, L.pages_for(L.GRID_MAX))

    def test_the_cap_leaves_room_for_a_full_grid(self):
        L.s3.list_objects_v2 = paged([f"c0ffee/{i:05d}.txt" for i in range(L.GRID_MAX)], page=990)
        dirs, files, truncated, shown = L.listing("files", "c0ffee/", L.GRID_MAX)
        self.assertEqual((len(files), truncated), (L.GRID_MAX, False))


class BrokenPaging(Base):
    def tearDown(self):
        L.s3.list_objects_v2 = fake_list
        super().tearDown()

    def test_a_token_cycle_ends_the_listing_as_truncated(self):
        cycling.calls = 0
        L.s3.list_objects_v2 = cycling
        self.assertEqual(L.listing("files", "c0ffee/"), ([], [], True, 0))
        self.assertEqual(cycling.calls, 3)

    def test_more_without_a_token_is_truncated(self):
        L.s3.list_objects_v2 = tokenless
        dirs, files, truncated, shown = L.listing("files", "c0ffee/")
        self.assertEqual((len(files), truncated), (1, True))

    def test_the_thumbs_scan_ends_on_a_cycle(self):
        cycling.calls = 0
        L.s3.list_objects_v2 = cycling
        self.assertEqual(L.thumbs_for(L.s3, "files", "c0ffee/"), {})
        self.assertEqual(cycling.calls, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
