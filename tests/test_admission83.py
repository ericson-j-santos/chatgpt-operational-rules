import unittest, hashlib, json, time, sqlite3
from pathlib import Path
from unittest.mock import patch
from scripts import command_gateway as g

class Admission83(unittest.TestCase):
    def test_signed_once(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        s = json.loads('''{"repo":"ericson-j-santos/reqsys-engineering-orchestrator","head":"2a359caa5989b8e4b5f258e307d46741fbb8d022","base":"a6f8b3c3295fbf0feceb17506068a65473aafebf","open":true,"mergeable":true,"protected":false,"branch":"main","pr":83,"draft":false,"runs":[[52597240773,"Native Desktop Migration","queued",null],[52597240798,"CI","queued",null],[52597240783,"Agent Core v0.1 — GitHub diagnostics","pending",null],[52597240757,"CI Reliability Evidence (Observe)","queued",null]]}''')
        s.update(environment='dev',cost_centavos=0,exclusive_writer=True,
                 residual_risk_accepted=True,protection_observed=True,
                 independent_report_sha256='1'*64,writer_audit_sha256='2'*64,
                 owner_decision_sha256='3'*64)
        for run in s['runs']:
            run[2:]=['completed','success']
        keys={role:Ed25519PrivateKey.generate() for role in ('builder','validator','owner')}
        pub={k:v.public_key().public_bytes_raw().hex() for k,v in keys.items()}
        policy=dict(admission83=dict(enabled=True,environment='dev',public_keys=pub))
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        end=int(time.time())+120
        def run_case(data, second=None):
            chain=json.dumps(['noteri83-compensatory-v1',data,end,
                hashlib.sha256(Path(g.__file__).read_bytes()).hexdigest(),
                '14561f3815351e5528e768d411bae22f4739485ae70304f86daa03463f36c766'],
                sort_keys=True,separators=(',',':')).encode()
            sig={}
            for k,v in keys.items():
                sig[k]=v.sign(k.encode()+chain)
                chain+=sig[k]
            reads=iter([data,second or data])
            return g.admission83(policy,lambda:next(reads),sig,end,db)
        with patch('socket.gethostname',return_value='Noteri'),patch.object(g.sys,'platform','win32'):
            for k,v in [('head','a'*40),('base','0'*40),('exclusive_writer',False),
                        ('protected',True),('protection_observed',False),('runs',[]),
                        ('residual_risk_accepted',False),('cost_centavos',1)]:
                with self.subTest(k=k):
                    self.assertFalse(run_case(dict(s,**{k:v})))
            self.assertFalse(run_case(s,dict(s,head='f'*40)))
            self.assertTrue(run_case(s))
            self.assertFalse(run_case(s))
