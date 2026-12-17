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
        self.m.runner=good; self.launch(); self.assertEqual(self.m.current(),old); self.assertEqual((self.m.previous()/'sample').read_text(),'v1'); self.assertEqual((old/'sample').read_text(),'v2')
    def test_clone_does_not_restore_source_modes(self):
        import os
        self.launch(); source=self.m.current()/'sample'
        source.chmod(0o400); os.utime(source,(1700000000,1700000000))
        def update(stage,run):
            p=stage/'sample'
            self.assertEqual(p.stat().st_mtime,1700000000)
            self.assertTrue(p.stat().st_mode & 0o200)
            p.write_text('v2'); return 0
        self.m.runner=update; self.launch()
        self.assertEqual(self.m.snapshot()['result'],'ok')
        self.assertEqual((self.m.current()/'sample').read_text(),'v2')
        self.assertEqual((self.m.previous()/'sample').read_text(),'v1')
    def test_clone_under_forbidden_permission_changes(self):
        import os
        from contextlib import ExitStack
        from unittest.mock import patch
        self.launch()
        old=self.m.current()
        nested=old/'90'/'nested'
        nested.mkdir(parents=True)
        (nested/'db.vdb').write_bytes(b'\x00\x01data')
        (nested/'empty').touch()
        os.utime(nested/'db.vdb',ns=(1700000000000000123,1700000000000000123))
        os.utime(nested,ns=(1700000000000000456,1700000000000000456))
        stage=self.m.generations/'.20261217T090000-12345678'
        stage.mkdir()
        with ExitStack() as stack:
            for name in ('os.chmod','os.fchmod','os.chown','os.fchown','os.setxattr',
                         'shutil.copystat','shutil.copymode','subprocess.run'):
                stack.enter_context(patch(name,side_effect=PermissionError('metadata changes forbidden')))
            self.m.clone_base(old,stage)
        self.assertEqual((stage/'sample').read_bytes(),(old/'sample').read_bytes())
        self.assertEqual((stage/'90/nested/db.vdb').read_bytes(),b'\x00\x01data')
        self.assertEqual((stage/'90/nested/empty').stat().st_size,0)
        self.assertEqual((stage/'90/nested/db.vdb').stat().st_mtime_ns,1700000000000000123)
        self.assertEqual((stage/'90/nested').stat().st_mtime_ns,1700000000000000456)
    def test_clone_rejects_symlink_without_modifying_old(self):
        self.launch()
        old=self.m.current()
        (old/'link').symlink_to(self.vendor/'drweb32.key')
        stage=self.m.generations/'.20261217T090000-12345678'
        stage.mkdir()
        with self.assertRaises(RuntimeError): self.m.clone_base(old,stage)
        self.assertTrue((old/'link').is_symlink())
        self.assertEqual(list(stage.iterdir()),[])
    def test_copy_failure_pauses_and_keeps_stderr(self):
        from unittest.mock import patch
        import subprocess
        self.launch(); self.m.configure(True,30)
        with patch.object(self.m,'clone_base',side_effect=subprocess.CalledProcessError(1,['cp'],stderr='Permission denied: test fixture')):
            self.launch()
        s=self.m.snapshot()
        self.assertEqual(s['result'],'error'); self.assertFalse(s['enabled'])
        self.assertIsNone(s['code']); self.assertIn('скопировать',s['message'])
        self.assertEqual((self.m.current()/'sample').read_text(),'v1')
        logs=list((self.m.state/'runs').glob('*/manager-error.log'))
        self.assertEqual(len(logs),1); self.assertIn('Permission denied: test fixture',logs[0].read_text())
    def test_blocked(self):
        self.m.configure(True,60); self.m.runner=lambda *_:12; self.launch(); self.assertFalse(self.m.snapshot()['enabled']); self.assertIsNone(self.m.current())
    def test_empty(self):
        self.m.runner=lambda *_:0; self.launch(); self.assertEqual(self.m.snapshot()['result'],'error'); self.assertIsNone(self.m.current())
    def test_live_progress(self):
        gate=threading.Event(); entered=threading.Event()
        def run(stage,run_dir):
            (stage/'sample').write_bytes(b'12345'); entered.set(); gate.wait(3); return 0
        self.m.runner=run
        self.assertIsNone(self.m.snapshot()['progress'])
        self.m.start()
        try:
            self.assertTrue(entered.wait(2))
            with self.m.lock: self.m.progress_sample_at=-5
            p=self.m.snapshot()['progress']
            self.assertEqual(p['phase'],'download'); self.assertGreaterEqual(p['elapsed'],0)
            self.assertEqual(p['stage'],{'files':1,'bytes':5})
            self.assertEqual(self.m.snapshot()['files'],0)
        finally: gate.set(); self.wait()
        self.assertIsNone(self.m.snapshot()['progress'])
        self.assertEqual(self.m.snapshot()['files'],1)
    def test_enable_after_verified_update(self):
        self.assertFalse(self.m.snapshot()['enabled'])
        self.m.runner=lambda *_:9
        self.assertTrue(self.m.start(True)); self.wait()
        self.assertFalse(self.m.snapshot()['enabled'])
        self.m.runner=self.good
        self.assertTrue(self.m.start(True)); self.wait()
        self.assertTrue(self.m.snapshot()['enabled'])
        self.assertEqual(self.m.snapshot()['license_status'],'accepted')
        self.m.runner=lambda *_:12
        self.assertTrue(self.m.start(True)); self.wait()
        self.assertFalse(self.m.snapshot()['enabled'])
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
    def test_upload_and_replace_key(self):
        self.m.configure(True,60)
        self.m.upload_key('agent.key', b'first')
        self.assertFalse(self.m.snapshot()['enabled'])
        self.assertEqual(self.m.snapshot()['license_status'],'unchecked')
        old=self.m.key_directory()
        self.m.upload_key('drweb32.key',b'second')
        self.assertEqual(self.m.key_files()[0].read_bytes(),b'second')
        self.assertEqual(self.m.key_files()[0].stat().st_mode & 0o777,0o600)
        self.assertFalse(old.exists())
        self.assertTrue(self.m.ready())
        self.assertEqual((self.vendor/'drweb32.key').read_bytes(),b'')
        self.assertIn('license',next(x for x in self.m.command(self.root/'mirror',self.root/'state') if x.startswith('--key-dir=')))
        restarted=Manager(self.root/'state',self.root/'mirror',self.vendor,self.good)
        self.assertEqual(restarted.key_files()[0].read_bytes(),b'second')
    def test_bad_key(self):
        for name,data in [('../agent.key',b'x'),('a.exe',b'x'),('agent.key',b''),('agent.key',b'x'*1048577)]:
            with self.assertRaises(ValueError): self.m.upload_key(name,data)
    def test_key_while_running(self):
        gate=threading.Event()
        self.m.runner=lambda *a: (gate.wait(2),self.good(*a))[1]
        self.m.start()
        try:
            with self.assertRaises(ValueError): self.m.upload_key('agent.key',b'x')
        finally: gate.set(); self.wait()
    def test_no_changes(self):
        self.launch(); old=self.m.current()
        self.m.runner=lambda *_:8; self.launch()
        self.assertEqual(self.m.current(),old); self.assertEqual(self.m.snapshot()['result'],'ok')
        self.assertEqual(self.m.snapshot()['files'],1)
        self.assertEqual(len(self.m.history()),2)
    def test_retry_once(self):
        calls=[]
        def run(*a):
            calls.append(1)
            return 6 if len(calls)==1 else self.good(*a)
        self.m.runner=run; self.launch()
        self.assertEqual(len(calls),2); self.assertEqual(self.m.snapshot()['result'],'ok')
    def test_code8_without_mirror(self):
        self.m.runner=lambda *_:8; self.launch()
        self.assertEqual(self.m.snapshot()['result'],'error')
    def test_schedule_persists(self):
        self.m.configure(True,30,120)
        m=Manager(self.root/'state',self.root/'mirror',self.vendor,self.good)
        self.assertEqual(m.next_run,self.m.next_run); self.assertEqual(m.config['timeout'],120)
    def test_engine_upload(self):
        import struct
        exe=bytearray(128); exe[:2]=b'MZ'; struct.pack_into('<I',exe,60,64); exe[64:70]=b'PE\x00\x00d\x86'
        self.m.configure(True,30)
        self.m.upload_engine(bytes(exe),b'<zones/>')
        self.assertTrue(self.m.ready()); self.assertFalse(self.m.snapshot()['enabled'])
        self.assertIn('engine',self.m.command(self.root/'mirror',self.root/'state')[3])
        old=self.m.engine_directory()
        with self.assertRaises(ValueError): self.m.upload_engine(b'bad',b'<zones/>')
        self.assertEqual(self.m.engine_directory(),old)
        self.assertEqual(Manager(self.root/'state',self.root/'mirror',self.vendor,self.good).engine_directory(),old)
    def test_orphan_is_not_rollback(self):
        self.launch()
        orphan=self.m.generations/'20991231T235959-abcd1234'
        orphan.mkdir(); (orphan/'sample').write_text('unpublished')
        self.assertFalse(self.m.snapshot()['rollback_available'])
        with self.assertRaises(ValueError): self.m.rollback()
    def test_rollback(self):
        self.launch(); first=self.m.current()
        def second(stage,run): (stage/'sample').write_text('v2'); return 0
        self.m.runner=second; self.launch()
        self.m.configure(True,30)
        self.m.rollback()
        self.assertEqual(self.m.current(),first)
        self.assertEqual((self.m.current()/'sample').read_text(),'v1')
        self.assertFalse(self.m.snapshot()['enabled'])
        self.assertEqual(self.m.snapshot()['result'],'rollback')
        self.assertIsNone(self.m.snapshot()['last_success'])
    def test_legacy_migration(self):
        from manager import save
        root=self.root/'legacy'; gens=root/'generations'; gens.mkdir(parents=True)
        a=gens/'20261216T000000-12345678'; a.mkdir(); (a/'sample').write_text('legacy')
        b=gens/'20261215T000000-12345678'; b.mkdir(); (b/'sample').write_text('older')
        (root/'current').symlink_to(Path('generations')/a.name)
        save(self.root/'state'/'previous.json',{'name':b.name})
        m=Manager(self.root/'state',root,self.vendor,self.good)
        self.assertEqual(m.current(),root/'base')
        self.assertFalse(a.exists()); self.assertFalse((root/'current').is_symlink())
        self.assertEqual((m.current()/'sample').read_text(),'legacy')
        self.assertEqual(m.previous(),b)
        self.assertEqual(Manager(self.root/'state',root,self.vendor,self.good).current(),root/'base')
    def test_unknown_folder_untouched(self):
        root=self.root/'unknown'; root.mkdir(); (root/'existing').write_text('keep')
        with self.assertRaises(RuntimeError): Manager(self.root/'state',root,self.vendor,self.good)
        self.assertEqual(list(root.iterdir()),[root/'existing'])
        self.assertEqual((root/'existing').read_text(),'keep')
    def test_interrupted_publish(self):
        self.launch()
        backup=self.m.generations/'20261216T000000-12345678'
        self.m.storage.set_previous(backup.name)
        self.m.current().rename(backup)
        m=Manager(self.root/'state',self.root/'mirror',self.vendor,self.good)
        self.assertEqual((m.current()/'sample').read_text(),'v1')
        self.assertIsNone(m.previous())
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
