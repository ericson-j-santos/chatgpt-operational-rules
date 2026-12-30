import tempfile, unittest, json
from pathlib import Path
from unittest.mock import patch
from scripts import install_command_gateway_host as g

class Switch(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name).resolve()
        self.bundle=self.root/'bundle'
        files=[]
        for src,dst in g.RUNTIME_MAP.items():
            for base,name,data in [(self.bundle,src,b'{}'),(self.root,dst,b'old')]:
                p=base/name
                p.parent.mkdir(exist_ok=True,parents=True)
                p.write_bytes(data)
            files.append(dict(path=src,size=2,sha256=g.sha256_bytes(b'{}')))
        (self.bundle/'MANIFEST.json').write_text(json.dumps(dict(version='test',files=files)))
    def switch(self,k='a',probe=lambda p:True):
        return g.install_versioned(self.bundle,self.root,self.root/'work',k*40,probe=probe)
    def test_replay(self):
        with (self.root/'bin/command_gateway.py').open('rb') as f:
            a=self.switch()
            with patch.object(g,'install_bundle',side_effect=AssertionError):
                self.assertEqual(a,self.switch())
            self.assertEqual(f.read(),b'old')
    def test_reverse(self):
        a=self.switch()
        with self.assertRaises(g.HostBootstrapError):
            self.switch('b',lambda p:g.selected_runtime(self.root,_trial=True)==a)
        self.assertEqual(g.selected_runtime(self.root),a)
    def test_denied(self):
        a=self.switch()
        real=g.os.replace
        def deny(src,dst):
            if dst.name=='active.version':
                e=PermissionError()
                e.winerror=5
                raise e
            return real(src,dst)
        with patch.object(g.os,'replace',deny),self.assertRaises(PermissionError):
            self.switch('b')
        self.assertEqual(g.selected_runtime(self.root),a)
    def test_lock(self):
        (self.root/'.switch.lock').mkdir()
        with self.assertRaises(OSError):self.switch()
    def test_path(self):
        (self.root/'active.version').write_text('../')
        with self.assertRaises(g.HostBootstrapError):self.switch()
    def test_tamper(self):
        (self.switch()/'config/policy.json').write_bytes(b'x')
        with self.assertRaises(g.HostBootstrapError):self.switch()
    @unittest.skipUnless(g.os.name=='posix','fork')
    def test_crash(self):
        a=self.switch()
        pid=g.os.fork()
        if not pid:
            def probe(p):
                if g.selected_runtime(self.root,_trial=True)==p:
                    g.os._exit(31)
                return True
            self.switch('b',probe)
            g.os._exit(1)
        self.assertEqual(g.os.waitpid(pid,0)[1],31<<8)
        self.assertEqual(g.selected_runtime(self.root),a)
        self.assertEqual(self.switch('b').name,'b'*40)
    def test_missing_receipt(self):
        first=self.switch()
        def disrupt(slot):
            if slot != first:
                (slot/'install-receipt.json').unlink()
            return True
        with self.assertRaises(OSError):
            self.switch('b',disrupt)
        with self.assertRaises(g.HostBootstrapError):
            self.switch('b')
        self.assertEqual(g.selected_runtime(self.root),first)
