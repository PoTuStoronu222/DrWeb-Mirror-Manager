import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from exporter import ExportDestination
from manager import Manager

class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.dest=self.root/'external'; self.dest.mkdir()
        self.src=self.root/'src'; self.src.mkdir()
        (self.src/'file.vdb').write_bytes(b'first')
        self.e=ExportDestination(self.dest)
    def tearDown(self): self.tmp.cleanup()
    def test_publish_replace(self):
        self.e.publish(self.src,5)
        self.assertEqual((self.dest/'base/file.vdb').read_bytes(),b'first')
        (self.src/'file.vdb').write_bytes(b'second')
        self.e.publish(self.src,6)
        self.assertEqual((self.dest/'base/file.vdb').read_bytes(),b'second')
        self.assertFalse((self.dest/'.previous').exists())
    def test_unmanaged_refused(self):
        (self.dest/'base').mkdir(); (self.dest/'base/old').write_text('keep')
        with self.assertRaises(ValueError): self.e.publish(self.src,5)
        self.assertEqual((self.dest/'base/old').read_text(),'keep')
    def test_failure_retains_copy(self):
        self.e.publish(self.src,5)
        with patch('exporter.shutil.copytree',side_effect=OSError('fail')):
            with self.assertRaises(OSError): self.e.publish(self.src,5)
        self.assertEqual((self.dest/'base/file.vdb').read_bytes(),b'first')
    def test_recover_interrupted_rename(self):
        self.e.publish(self.src,5)
        (self.dest/'base').rename(self.dest/'.previous')
        with patch('exporter.shutil.copytree',side_effect=OSError('fail')):
            with self.assertRaises(OSError): self.e.publish(self.src,5)
        self.assertEqual((self.dest/'base/file.vdb').read_bytes(),b'first')
    def test_symlink_refused(self):
        self.e.publish(self.src,5)
        (self.src/'bad').symlink_to(self.src/'file.vdb')
        with self.assertRaises(ValueError): self.e.publish(self.src,5)
        self.assertEqual((self.dest/'base/file.vdb').read_bytes(),b'first')
    def test_settings_persist(self):
        m=Manager(self.root/'state',self.root/'mirror',self.root/'vendor',export_root=self.dest)
        m.export_settings(True)
        n=Manager(self.root/'state',self.root/'mirror',self.root/'vendor',export_root=self.dest)
        self.assertTrue(n.snapshot()['export']['enabled'])
        n.export_settings(False)
        self.assertFalse(n.snapshot()['export']['enabled'])
