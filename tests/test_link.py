from pathlib import Path
import tempfile,sys,subprocess,json,shutil,unittest
base=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(base/'scripts'))
import update_command_gateway_host as u
g=u.bootstrap

class Link(unittest.TestCase):
    def test_link(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            b=root/'bundle'
            files=[]
            for src,dst in g.RUNTIME_MAP.items():
                p=b/src
                p.parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(base/src,p)
                files.append(dict(path=src,size=p.stat().st_size,sha256=g.sha256_file(p)))
            (b/'MANIFEST.json').write_text(json.dumps(dict(version='local',files=files)))
            c=root/'control'
            c.mkdir()
            for name in ['launch_selected.py','install_command_gateway_host.py']:
                shutil.copyfile(base/'scripts'/name,c/name)
            def run(pin,*args):
                return subprocess.run([sys.executable,'-I','-B',str(c/'launch_selected.py'),
                  '--selected-receipt-sha256',pin,'--diagnose','--repo',str(base),*args],capture_output=True)
            def update():
                return u.switch_checked(b,root,root/'work','a'*40,base)
            result=update()
            self.assertEqual(result,update())
            pin=result['receipt_sha256']
            process=run(pin)
            self.assertEqual(process.returncode,0,process.stderr)
            self.assertEqual(json.loads(process.stdout)['result'],'DIAGNOSTIC_OK')
            self.assertNotEqual(run('0'*64).returncode,0)
            self.assertNotEqual(run(pin,'--policy','elsewhere').returncode,0)
            (Path(result['install_root'])/'config/policy.json').write_bytes(b'{}')
            self.assertNotEqual(run(pin).returncode,0)
