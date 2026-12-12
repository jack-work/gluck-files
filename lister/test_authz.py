#!/usr/bin/env python3
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import Mock

from botocore.config import Config

TMP = tempfile.TemporaryDirectory()
os.environ.update({
    'LISTER_TEMPLATE': '/dev/null', 'LISTER_BUCKETS': 'files',
    'LISTER_ROOT_DOMAIN': '.kelliher.info',
    'LISTER_ACL_DB': str(pathlib.Path(TMP.name) / 'acl.db'),
    'AWS_ACCESS_KEY_ID': 'fixture', 'AWS_SECRET_ACCESS_KEY': 'fixture',
    'AWS_EC2_METADATA_DISABLED': 'true',
})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from acl import BadPath, canonical_object_uri
from place import Places
import lister as L


class Canonical(unittest.TestCase):
    def test_escaped_characters_name_the_same_key(self):
        for raw, key, echo in [
            ('/dad/a%20b.mp3', 'dad/a b.mp3', '/dad/a%20b.mp3'),
            ('/dad/a+b.mp3', 'dad/a+b.mp3', '/dad/a%2Bb.mp3'),
            ('/dad/a%23b.mp3', 'dad/a#b.mp3', '/dad/a%23b.mp3'),
            ('/dad/a%3fb.mp3', 'dad/a?b.mp3', '/dad/a%3Fb.mp3'),
            ('/dad/a;b.mp3', 'dad/a;b.mp3', '/dad/a%3Bb.mp3'),
            ('/dad/percent%25file.mp3','dad/percent%file.mp3','/dad/percent%25file.mp3'),
            ('/dad/caf%C3%A9.mp3', 'dad/caf\u00e9.mp3', '/dad/caf%C3%A9.mp3'),
            ('/dad/cafe%CC%81.mp3', 'dad/cafe\u0301.mp3', '/dad/cafe%CC%81.mp3'),
            ('/dad/A.mp3?download=1', 'dad/A.mp3', '/dad/A.mp3'),
        ]:
            self.assertEqual(canonical_object_uri(raw), (key, echo), raw)
        self.assertNotEqual(canonical_object_uri('/dad/A.mp3')[0],
                            canonical_object_uri('/dad/a.mp3')[0])

    def test_ambiguous_forms_are_refused(self):
        for uri in [None, '', 'http://evil/x', '//dad/x', '/', '/dad/',
                    '/dad//x', '/dad/./x', '/dad/../secret/x',
                    '/dad/%2e%2e/secret/x', '/dad/%252e%252e/secret/x',
                    '/dad%2Fx', '/dad%5Cx', '/dad\\x', '/dad/x.',
                    '/dad/x%20', '/dad/%00x', '/dad/%0ax', '/dad/%ff',
                    '/dad/%GG', '/dad/x%2520file',
                    '/dad/x#fragment', '/dad/a b']:
            with self.assertRaises((BadPath, ValueError), msg=str(uri)):
                canonical_object_uri(uri)


class Authorisation(unittest.TestCase):
    def setUp(self):
        L.app.config['TESTING'] = True
        self.client = L.app.test_client()
        for g in L.ACL.list_grants():
            L.ACL.revoke(g['subject'], g['path'], g['perm'])
        L.ACL.grant('user:alice', 'dad/', 'read', 'fixture')

    def ask(self, uri='/dad/a.mp3', user='alice', method='GET', **extra):
        h={'X-Forwarded-Uri':uri,'X-Forwarded-Method':method}
        if user is not None:h['Remote-User']=user
        h.update(extra)
        return self.client.get('/_files/authz', base_url='http://files.kelliher.info', headers=h)

    def test_get_head_and_ranges_use_the_same_decision(self):
        for method in ('GET','HEAD'):
            r=self.ask(method=method,Range='bytes=100-199')
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers['X-Files-URI'],'/dad/a.mp3')
            self.assertEqual(r.headers['Cache-Control'],'no-store')
            self.assertEqual(r.data,b'')

    def test_no_object_lookup_or_bytes(self):
        old=L.s3
        L.s3=Mock(side_effect=AssertionError('object lookup'))
        try:
            self.assertEqual(self.ask('/dad/nonexistent.mp3').status_code,200)
            L.s3.head_object.assert_not_called()
            L.s3.get_object.assert_not_called()
        finally:L.s3=old

    def test_denied_has_no_echo(self):
        for uri in ('/wfh/private.mp3','/dadtaxes/private.mp3','/dad/%2e%2e/wfh/private.mp3'):
            r=self.ask(uri)
            self.assertEqual(r.status_code,403,uri)
            self.assertNotIn('X-Files-URI',r.headers)
            self.assertEqual(r.headers['Cache-Control'],'no-store')

    def test_no_identity_is_closed(self):
        self.assertEqual(self.ask(user=None).status_code,401)

    def test_missing_method_and_non_reads_are_closed(self):
        for method in ('','POST','PUT','DELETE','OPTIONS'):
            self.assertEqual(self.ask(method=method).status_code,403)

    def test_revocation_applies_to_next_range(self):
        self.assertEqual(self.ask().status_code,200)
        L.ACL.revoke('user:alice','dad/','read')
        self.assertEqual(self.ask(Range='bytes=200-299').status_code,403)

    def test_canonical_echo_is_not_caller_input(self):
        r=self.ask('/dad/a+b.mp3',**{'X-Files-URI':'/wfh/private.mp3'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers['X-Files-URI'],'/dad/a%2Bb.mp3')

    def test_list_grant_does_not_read_objects(self):
        L.ACL.revoke('user:alice','dad/','read')
        L.ACL.grant('user:alice','dad/','list','fixture')
        self.assertEqual(self.ask().status_code,403)

    def test_admin_is_only_a_grant(self):
        self.assertEqual(self.ask('/wfh/private.mp3',user='admin',**{'Remote-Groups':'files-admin'}).status_code,403)
        L.ACL.grant('group:files-admin','','read','fixture')
        self.assertEqual(self.ask('/wfh/private.mp3',user='admin',**{'Remote-Groups':'files-admin'}).status_code,200)

    def test_sibling_prefix_does_not_inherit(self):
        self.assertEqual(self.ask('/dadtaxes/secret.mp3').status_code,403)
        self.assertEqual(self.ask('/dad/../wfh/private.mp3').status_code,403)

    def test_media_routes_are_closed_when_media_is_off(self):
        self.assertFalse(L.MEDIA)
        for uri in ('/_media/r/dad/a.mp3/0123456789ab/master.m3u8','/_media/api/item/dad/a.mp3'):
            r=self.ask(uri)
            self.assertEqual(r.status_code,403,uri)
            self.assertNotIn('X-Files-URI',r.headers)

    def test_a_page_load_of_audio_or_video_goes_to_the_viewer(self):
        safari_nav='text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
        for uri, loc, extra in [('/dad/a.mp3','/_files/view?uri=%2Fdad%2Fa.mp3',{'Sec-Fetch-Dest':'document'}),
                                ('/dad/a%20b.MOV','/_files/view?uri=%2Fdad%2Fa%2520b.MOV',{'Sec-Fetch-Dest':'document'}),
                                ('/dad/a.mp3','/_files/view?uri=%2Fdad%2Fa.mp3',{'Accept':safari_nav})]:
            r=self.ask(uri,**extra)
            self.assertEqual(r.status_code,303,uri)
            self.assertEqual(r.headers['Location'],loc)
            self.assertNotIn('X-Files-URI',r.headers)
            self.assertEqual(r.headers['Cache-Control'],'no-store')

    def test_the_player_and_downloads_get_the_object(self):
        nav='text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
        for uri, extra in [('/dad/a.mp3',{'Sec-Fetch-Dest':'video'}),('/dad/a.mp3',{'Sec-Fetch-Dest':'audio'}),('/dad/a.mp3',{}),
                           ('/dad/a.mp3',{'Range':'bytes=0-1','Accept':'audio/*;q=0.9,*/*;q=0.8'}),
                           ('/dad/a.mp3',{'Range':'bytes=0-','Accept':'*/*'}),
                           ('/dad/a.mp3',{'Sec-Fetch-Dest':'audio','Accept':nav}),
                           ('/dad/a.mp3?download=1',{'Sec-Fetch-Dest':'document'}),('/dad/a.mp3?download=1',{'Accept':nav}),
                           ('/dad/a.pdf',{'Sec-Fetch-Dest':'document'}),('/dad/a.html',{'Sec-Fetch-Dest':'document'}),('/dad/a.pdf',{'Accept':nav}),
                           ('/dad/a.mp3',{'Accept':'application/x-text/html-like'}),('/dad/a.mp3',{'Accept':'text/htmlx'})]:
            dest=extra
            r=self.ask(uri,**extra)
            self.assertEqual(r.status_code,200,(uri,dest))
            self.assertIn('X-Files-URI',r.headers)

    def test_a_page_load_without_read_is_still_denied(self):
        r=self.ask('/wfh/private.mp3',**{'Sec-Fetch-Dest':'document'})
        self.assertEqual(r.status_code,403)
        self.assertNotIn('Location',r.headers)

    def test_unknown_bucket_is_denied(self):
        r=self.client.get('/_files/authz',base_url='http://graveyard.kelliher.info',headers={'Remote-User':'alice','X-Forwarded-Uri':'/dad/a.mp3','X-Forwarded-Method':'GET'})
        self.assertEqual(r.status_code,403)


class HomeAuthorisation(unittest.TestCase):
    def setUp(self):
        L.app.config['TESTING'] = True
        self.client = L.app.test_client()
        for g in L.ACL.list_grants():
            L.ACL.revoke(g['subject'], g['path'], g['perm'])
        keys = tempfile.mkdtemp()
        for owner, key_id in (('mom', 'GKMOM'), ('kid', 'GKKID')):
            with open(os.path.join(keys, owner), 'w') as f:
                f.write(f'AWS_ACCESS_KEY_ID={key_id}\nAWS_SECRET_ACCESS_KEY=fixture-{owner}\n')
        self.places = L.PLACES
        L.PLACES = Places(Mock(), 'files', 'http://127.0.0.1:3900', 'spain', Config(signature_version='s3v4'), keys_dir=keys)
        for perm in ('read', 'list', 'write'):
            L.ACL.grant('user:mom', 'users/mom/', perm, 'fixture')
            L.ACL.grant('user:kid', 'users/kid/', perm, 'fixture')
            L.ACL.grant('group:files-admin', '', perm, 'fixture')
        L.ACL.grant('user:admin', 'users/mom/', 'read', 'fixture')

    def tearDown(self):
        L.PLACES = self.places

    def ask(self, uri='/users/mom/photos/a.jpg', user='admin', groups='files-admin', method='GET'):
        h = {'X-Forwarded-Uri': uri, 'X-Forwarded-Method': method, 'Remote-Groups': groups}
        if user is not None:
            h['Remote-User'] = user
        return self.client.get('/_files/authz', base_url='http://files.kelliher.info', headers=h)

    def test_the_owner_and_the_named_user_are_both_served_with_the_owners_key(self):
        for user in ('mom', 'admin'):
            r = self.ask(user=user)
            self.assertEqual(r.status_code, 200, user)
            signed = r.headers['X-Files-Signed']
            self.assertTrue(signed.startswith('/u-mom/photos/a.jpg?'), signed)
            self.assertIn('X-Amz-Credential=GKMOM%2F', signed)
            self.assertNotIn('GKKID', signed)
            self.assertNotIn('X-Files-URI', r.headers)

    def test_an_ungranted_user_and_a_group_member_are_refused(self):
        for user, groups in (('kid', ''), ('kid', 'files-admin'), ('kid', 'files-admin,mom,admin'), ('stranger', 'mom')):
            r = self.ask(user=user, groups=groups)
            self.assertEqual(r.status_code, 403, (user, groups))
            self.assertNotIn('X-Files-Signed', r.headers)

    def test_the_root_group_grant_alone_does_not_open_a_home(self):
        L.ACL.revoke('user:admin', 'users/mom/', 'read')
        self.assertEqual(self.ask().status_code, 403)

    def test_the_named_row_reaches_no_other_home_and_does_not_climb(self):
        for uri in ('/users/kid/a.jpg', '/users/mom2/a.jpg', '/users/momma/a.jpg', '/users/mom/../kid/a.jpg',
                    '/users/mom/%2e%2e/kid/a.jpg', '/users/a.jpg'):
            r = self.ask(uri)
            self.assertEqual(r.status_code, 403, uri)
            self.assertNotIn('X-Files-Signed', r.headers)

    def test_a_list_or_write_row_does_not_read(self):
        L.ACL.revoke('user:admin', 'users/mom/', 'read')
        L.ACL.grant('user:admin', 'users/mom/', 'list', 'fixture')
        L.ACL.grant('user:admin', 'users/mom/', 'write', 'fixture')
        self.assertEqual(self.ask().status_code, 403)

    def test_revoking_the_row_closes_the_home_on_the_next_request(self):
        self.assertEqual(self.ask().status_code, 200)
        L.ACL.revoke('user:admin', 'users/mom/', 'read')
        self.assertEqual(self.ask().status_code, 403)
        self.assertEqual(self.ask(user='mom').status_code, 200)


if __name__=='__main__':unittest.main(verbosity=2)
