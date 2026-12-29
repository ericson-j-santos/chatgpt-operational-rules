import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts import runner_version_preflight as r


class CandidateTest(unittest.TestCase):
    def test_candidate_matrix(self):
        dep = dict(registration_deprecates_at=None, runtime_deprecates_at=None)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder).resolve()
            (root / "bin").mkdir()
            with self.assertRaisesRegex(RuntimeError, "candidate_listener_invalid"):
                r.check_noteri_candidate(root)
            (root / "bin" / ("Runner.Listener.exe" if os.name == "nt" else "Runner.Listener")).touch()
            for version, status, data, expected in [
                ("2.338.2", "ok", dep, True),
                ("2.328.0", "ok", dep, False),
                ("2.338.2", "http_403", None, False),
                ("2.338.2", "ok", {}, False),
                ("2.338.2", "ok", dict(dep, runtime_deprecates_at="2020-01-01T00:00:00Z"), False),
            ]:
                with self.subTest(version=version, data=data), patch.object(
                    r, "detect_runner_version", return_value=r.RunnerVersion.parse(version)
                ) as detector, patch.object(r, "fetch_deprecation", return_value=(status, data)):
                    result = r.check_noteri_candidate(root)
                    detector.assert_called_once_with(root)
                    self.assertIs(result["candidate_version_ok"], expected)
                    self.assertFalse(result["registration_authorized"])
                    self.assertFalse(result["job_received"])
                    self.assertIsNone(result["runtime_supported_now"])
            with self.assertRaisesRegex(RuntimeError, "runner_temp_missing"):
                r.runner_root_from_environment()
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                with self.assertRaisesRegex(RuntimeError, "use_job_preflight"):
                    r.check_noteri_candidate(root)
