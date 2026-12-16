import tempfile, time, unittest, threading
from pathlib import Path
from manager import Manager

class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.vendor=self.root/'vendor'; self.vendor.mkdir()
        for n in ('drwupsrv.exe','drwzones.xml','drweb32.key'): (self.vendor/n).touch()
        self.m=Manager(self.root/'state',self.root/'mirror',self.vendor,self.good)
    def tearDown(self): self.tmp.cleanup()
    def good(self,stage,run): (stage/'sample').write_text('v1'); return 0
    def wait(self):
        deadline=time.monotonic()+5
        while self.m.snapshot()['running'] and time.monotonic()<deadline: time.sleep(.01)
        self.assertFalse(self.m.snapshot()['running'])
    def launch(self): self.assertTrue(self.m.start()); self.wait()
    def test_success_and_failure(self):
        self.launch(); old=self.m.current(); self.assertEqual(self.m.snapshot()['result'],'ok')
        def fail(stage,run): (stage/'sample').write_text('bad'); return 5
        self.m.runner=fail; self.launch()
        self.assertEqual(self.m.current(),old); self.assertEqual((old/'sample').read_text(),'v1')
        self.assertEqual(self.m.snapshot()['code'],5)
    def test_incremental(self):
        self.launch(); old=self.m.current()
        def good(stage,run): self.assertEqual((stage/'sample').read_text(),'v1'); (stage/'sample').write_text('v2'); return 0
        self.m.runner=good; self.launch(); self.assertNotEqual(self.m.current(),old); self.assertEqual((old/'sample').read_text(),'v1')
    def test_blocked(self):
        self.m.configure(True,60); self.m.runner=lambda *_:12; self.launch(); self.assertFalse(self.m.snapshot()['enabled']); self.assertIsNone(self.m.current())
    def test_empty(self):
        self.m.runner=lambda *_:0; self.launch(); self.assertEqual(self.m.snapshot()['result'],'error'); self.assertIsNone(self.m.current())
    def test_parallel(self):
        gate=threading.Event()
        def run(*a): gate.wait(2); return self.good(*a)
        self.m.runner=run; self.assertTrue(self.m.start()); self.assertFalse(self.m.start()); gate.set(); self.wait()
    def test_config(self):
        with self.assertRaises(ValueError): self.m.configure(True,0)
        self.m.configure(True,120); m=Manager(self.root/'state',self.root/'mirror',self.vendor,self.good); self.assertEqual(m.snapshot()['interval'],120)
    def test_missing(self):
        (self.vendor/'drweb32.key').unlink()
        with self.assertRaises(ValueError): self.m.start()
    def test_supported_key_names(self):
        (self.vendor/'drweb32.key').unlink()
        for name in ('agent.key','SL123456789.key'):
            p=self.vendor/name; p.touch()
            self.assertTrue(self.m.ready()); p.unlink()
        self.assertFalse(self.m.ready())
    def test_multiple_keys(self):
        (self.vendor/'agent.key').touch()
        self.assertFalse(self.m.ready())
    def test_missing_license_reported(self):
        self.m.configure(True,60); self.m.runner=lambda *_:13; self.launch()
        self.assertFalse(self.m.snapshot()['enabled']); self.assertIsNone(self.m.current())
    def test_symlink(self):
        def run(stage,run): (stage/'bad').symlink_to(self.vendor/'drweb32.key'); return 0
        self.m.runner=run; self.launch(); self.assertIsNone(self.m.current())
    def test_command(self):
        args=self.m.command(self.root/'mirror',self.root/'state'); self.assertIn('90',args); self.assertIn('download',args); self.assertTrue(any(x.startswith('--key-dir=Z:') for x in args))
    def test_restart_interrupted(self):
        from manager import save
        save(self.root/'state'/'status.json',{'result':'running'})
        m=Manager(self.root/'state',self.root/'mirror',self.vendor,self.good); self.assertEqual(m.snapshot()['result'],'error')
if __name__=='__main__': unittest.main()
