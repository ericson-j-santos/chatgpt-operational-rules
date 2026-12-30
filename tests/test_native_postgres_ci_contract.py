"""Native DB CI preconditions. These static tests do not claim live PostgreSQL E2E."""
from pathlib import Path
import unittest

SOURCE = Path(__file__).resolve().parents[1]/'.github/workflows/validate-rules.yml'
STEP = 'Start and verify native PostgreSQL 16 without containers'


def verify(src: str) -> bool:
    required = (
        'runs-on: [self-hosted, Linux, X64, rules-ubuntu24-ephemeral, "r97-${{ github.run_id }}-${{ github.run_attempt }}-validate"]',
        'name: '+STEP,
        '--auth-host=scram-sha-256',
        '/usr/lib/postgresql/16/bin',
        'SHOW server_version_num',
        "--owner=postgres todo_reservation_test",
        'NATIVE_POSTGRES_VERSION_MISMATCH',
        'NATIVE_POSTGRES_IDENTITY_MISMATCH',
        "listen_addresses=127.0.0.1",
        'Run shared triage reservation E2E with real PostgreSQL',
        'TRIAGE_TEST_DSN: host=127.0.0.1 port=5432 dbname=todo_reservation_test',
        'python scripts/triage_reservation_e2e.py',
        'python -m unittest -v tests/test_feature_pr_admission.py tests/test_native_postgres_ci_contract.py',
    )
    if src.count('ticket=/run/rules-ephemeral') != 2 or src.count('systemd-detect-virt --vm --quiet') != 2:
        return False
    if src.count('$GITHUB_RUN_ID:$GITHUB_RUN_ATTEMPT:$GITHUB_JOB:$EXPECTED_SHA:') != 2:
        return False
    if src.count('runs-on: [self-hosted,') != 4 or src.count('before checkout') != 3:
        return False
    if any(x in src for x in ('ALTER ROLE', 'systemctl start postgresql', 'runs-on: ubuntu-', 'runs-on: windows-')):
        return False
    if any(v not in src for v in required):
        return False
    if src.count('name: '+STEP)!=1:
        return False
    if 'job.services.' in src or 'image: postgres:' in src:
        return False
    if '\n    services:\n' in src or '\n    container:\n' in src:
        return False
    return src.index('name: '+STEP) < src.index('name: Run shared triage reservation E2E')


class NativePostgresCiContracts(unittest.TestCase):
    def setUp(self):
        self.text=SOURCE.read_text(encoding='utf-8')
    def test_native_preconditions_are_present(self):
        self.assertTrue(verify(self.text))
    def test_docker_service_reintroduced_is_rejected(self):
        self.assertFalse(verify(self.text+'\n    services:\n      triage-postgres:\n        image: postgres:16\n'))
    def test_no_postgres_identity_verification_is_rejected(self):
        self.assertFalse(verify(self.text.replace('NATIVE_POSTGRES_IDENTITY_MISMATCH', 'IDENTITY_BYPASSED')))
    def test_old_service_port_reference_is_rejected(self):
        self.assertFalse(verify(self.text.replace('port=5432 dbname=', 'port=${{ job.services.triage-postgres.ports[5432] }} dbname=')))
    def test_version_check_not_optional(self):
        self.assertFalse(verify(self.text.replace('NATIVE_POSTGRES_VERSION_MISMATCH', 'WRONG_VERSION_ACCEPTED')))
    def test_must_verify_service_before_triage(self):
        self.assertFalse(verify(self.text.replace('name: Start and verify native PostgreSQL 16 without containers','name: Native PostgreSQL omitted')))

    def test_hosted_or_shared_db_is_blocked(self):
        self.assertFalse(verify(self.text.replace('runs-on: [self-hosted, Windows, X64, rules-windows-ephemeral, "r97-${{ github.run_id }}-${{ github.run_attempt }}-gateway-windows-policy"]', 'runs-on: windows-latest')))
        self.assertFalse(verify(self.text + '\nALTER ROLE postgres'))

    def test_missing_execution_fails_closed(self):
        block = self.text.split('  reject-incomplete:\n')[1].split('  debian-installer-isolated:\n')[0]
        for job in ('validate', 'gateway-windows-policy', 'debian-installer-isolated'):
            self.assertIn(f"needs.{job}.result != 'success'", block)
        for requirement in ('always()', 'permissions: {}', 'exit 1'):
            self.assertIn(requirement, block)
        self.assertNotIn('uses:', block)

    def test_windows_checks_precede_checkout(self):
        block = self.text.split('  gateway-windows-policy:\n')[1].split('uses: actions/checkout')[0]
        for requirement in ('Test-Allocation', 'ReparsePoint', 'GetAccessRules', 'GetOwner',
                            'GITHUB_RUN_ATTEMPT', 'LastBootUpTime', 'Allocation mismatch'):
            self.assertIn(requirement, block)

    def test_ready_requires_same_revision_and_installer_steps(self):
        for fragment in ("needs.validate.outputs.prior_installer == 'true'",
                         "needs.debian-installer-isolated.result == 'skipped'",
                         "github.event.pull_request.draft == false", ".base.sha == $base",
                         ".number == $pr", ".head.sha == $sha", ".head_repository.full_name == $repo", "gh api --paginate", ".expired == false",
                         "Evidence digest mismatch", "Invalid installer receipt",
                         "Install, replay and inject readiness failure", "Preserve isolated installer evidence"):
            self.assertIn(fragment, self.text)
