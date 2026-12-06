#!/usr/bin/env python3
"""When Garage fails, a listing answers a styled 502 that says so and leaks nothing.

Only ClientError used to be handled: a refused connection or a read timeout was
a bare 500. Either kind of failure now gets the same page, Retry-After and
no-store, naming the error code or class and never the endpoint.
"""

import unittest

from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from test_gateway import Base, L, fake_list

ENDPOINT = "http://127.0.0.1:3900"


def failing(err):
    def list_objects_v2(**_):
        raise err
    return list_objects_v2


class StorageDown(Base):
    def setUp(self):
        super().setUp()
        L.ACL.grant("user:admin", "", "list", "t")

    def tearDown(self):
        L.s3.list_objects_v2 = fake_list
        super().tearDown()

    def down(self, err):
        L.s3.list_objects_v2 = failing(err)
        return self.get("/dad/", user="admin")

    def check(self, r, named):
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.mimetype, "text/html")
        self.assertEqual(r.headers.get("Retry-After"), "5")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertIn("<title>Storage unavailable</title>", body)
        self.assertIn("<meta name=viewport", body)
        self.assertIn(named, body)
        self.assertNotIn("127.0.0.1", body)
        self.assertNotIn("3900", body)

    def test_a_refused_connection_is_a_502_page(self):
        self.check(self.down(EndpointConnectionError(endpoint_url=ENDPOINT)), "EndpointConnectionError")

    def test_a_read_timeout_is_a_502_page(self):
        self.check(self.down(ReadTimeoutError(endpoint_url=ENDPOINT)), "ReadTimeoutError")

    def test_a_garage_error_code_is_a_502_page(self):
        err = ClientError({"Error": {"Code": "SlowDown", "Message": ENDPOINT}}, "ListObjectsV2")
        self.check(self.down(err), "SlowDown")

    def test_the_error_code_is_escaped(self):
        err = ClientError({"Error": {"Code": "<b>x</b>"}}, "ListObjectsV2")
        body = self.down(err).get_data(as_text=True)
        self.assertNotIn("<b>x</b>", body)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
