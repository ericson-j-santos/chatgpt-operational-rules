import hashlib
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from scripts import session_launcher as sl


class CandidateFlow(unittest.TestCase):
    def test_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ns = SimpleNamespace(session_id="test", expected_head="a"*40, diagnose=False,
                sync_ref=None, session_prefix=None, require_runner_version_preflight=False,
                repo=root, policy=root/"policy.json")
            listener = root/"bin"/("Runner.Listener.exe" if sys.platform=="win32" else "Runner.Listener")
            listener.parent.mkdir()
            listener.write_bytes(b"test")
            cfg = dict(role='runner', enabled=True, host=socket.gethostname(), head=ns.expected_head,
                repository="ericson-j-santos/reqsys-engineering-orchestrator",
                os=sys.platform, ephemeral=True, root=str(root),
                listener_sha256=hashlib.sha256(b"test").hexdigest())
            policy = dict(require_session_bootstrap=True)
            state = SimpleNamespace(head=ns.expected_head, status_count=0)
            with patch.object(sl, "_python_started_without_bytecode", return_value=True), \
                 patch.object(sl.cg, "load_policy", return_value=policy), \
                 patch.object(sl.cg, "assert_allowed_path"), patch.object(sl.cg, "enforce_session"), \
                 patch.object(sl.cg, "assert_allowed_executable"), \
                 patch.object(sl.cg, "git_state", return_value=state), \
                 patch.object(sl.rvp, "check_noteri_candidate", return_value={"candidate_version_ok":True}) as check:
                with self.assertRaisesRegex(sl.cg.GatewayError, "candidate_profile_missing"):
                    sl.candidate_preflight(ns)
                policy["noteri_ephemeral_candidate"] = cfg
                for key, bad in [("head","x"),("host","other"),("ephemeral",False),("listener_sha256","bad")]:
                    with self.subTest(key=key), patch.dict(cfg, {key:bad}), self.assertRaises(sl.cg.GatewayError):
                        sl.candidate_preflight(ns)
                check.assert_not_called()
                self.assertFalse(sl.candidate_preflight(ns)["execution_authorized"])
                check.assert_called_once_with(root)
                with patch.dict(cfg, {"role":"windows_host", "host":"Noteri", "guest_os":"linux"}), \
                     patch.object(sl.sys, "platform", "win32"), patch.object(sl.socket, "gethostname", return_value="Noteri"):
                    binary = root/"qemu.exe"
                    binary.write_bytes(b"fixture")
                    cfg["qemu_path"] = str(binary)
                    with self.assertRaisesRegex(sl.cg.GatewayError, "candidate_qemu_digest_invalid"):
                        sl.candidate_preflight(ns)
                    cfg["qemu_sha256"] = hashlib.sha256(b"fixture").hexdigest()
                    host = sl.candidate_preflight(ns)
                    self.assertTrue(host["host_integrity_ok"])
                    self.assertFalse(host["guest_validated"])
                    self.assertFalse(host["registration_authorized"])
                    check.assert_called_once()
                    with patch.object(sl.sys, "platform", "linux"), self.assertRaises(sl.cg.GatewayError):
                        sl.candidate_preflight(ns)
                ns.require_runner_version_preflight = True
                with self.assertRaisesRegex(sl.cg.GatewayError, "candidate_arguments_invalid"):
                    sl.candidate_preflight(ns)

    def test_restricted_arguments(self):
        for name in ("qemu", "qemu-system-x86_64", "runner.listener"):
            with patch.object(sl.cg, "assert_allowed_executable", return_value=name):
                for tail in ([], ["--version", "extra"], ["run"]):
                    with self.assertRaisesRegex(sl.cg.GatewayError, "candidate_command_out_of_scope"):
                        sl.cg.validate_command([str(Path.cwd()/name)] + tail, 1, {})
