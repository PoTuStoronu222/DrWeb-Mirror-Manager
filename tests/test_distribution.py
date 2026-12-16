import tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from pathlib import Path
from manager import Manager
from distribution import mirror_handler

class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        self.m=Manager(root/'state',root/'mirror',root/'vendor')
        target=self.m.generations/'20261216T000000-12345678'
        target.mkdir(); (target/'test.bin').write_bytes(b'example')
        (target/'secret.key').write_bytes(b'not for distribution')
        (target/'link').symlink_to(target/'secret.key')
        (self.m.mirror/'current').symlink_to(Path('generations')/target.name)
        self.http=ThreadingHTTPServer(('127.0.0.1',0),mirror_handler(self.m))
        self.thread=threading.Thread(target=self.http.serve_forever,daemon=True); self.thread.start()
        self.url='http://127.0.0.1:'+str(self.http.server_port)
    def tearDown(self):
        self.http.shutdown(); self.http.server_close(); self.thread.join(); self.tmp.cleanup()
    def test_read(self):
        with urlopen(self.url+'/base/test.bin') as r: self.assertEqual(r.read(),b'example')
        with urlopen(Request(self.url+'/base/test.bin',method='HEAD')) as r: self.assertEqual(r.headers['Content-Length'],'7')
    def test_private_paths(self):
        for p in ('/state/admin-password','/base/secret.key','/base/link','/base/%2e%2e/state/admin-password','/base/','/base/%2e%2e%2fvendor/drweb32.key'):
            with self.assertRaises(HTTPError) as err: urlopen(self.url+p)
            self.assertEqual(err.exception.code,404)
