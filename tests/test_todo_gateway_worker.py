from __future__ import annotations

import unittest
from unittest.mock import patch

from services.todo_gateway import worker
from services.todo_gateway.worker import PollBackoff


class PollBackoffTests(unittest.TestCase):
    def test_empty_poll_delays_grow_exponentially_from_base(self):
        backoff = PollBackoff(2.0, 900.0, 2.0)
        delays = [backoff.delay_for_empty_poll() for _ in range(5)]
        self.assertEqual(delays, [2.0, 4.0, 8.0, 16.0, 32.0])

    def test_empty_poll_delay_is_capped_at_max(self):
        backoff = PollBackoff(2.0, 900.0, 2.0)
        delays = [backoff.delay_for_empty_poll() for _ in range(30)]
        self.assertTrue(all(delay <= 900.0 for delay in delays))
        self.assertEqual(delays[-1], 900.0)
        # Steady state stays at the cap instead of growing past it.
        self.assertEqual(backoff.delay_for_empty_poll(), 900.0)

    def test_reset_after_work_restores_base_interval(self):
        backoff = PollBackoff(2.0, 900.0, 2.0)
        for _ in range(4):
            backoff.delay_for_empty_poll()
        self.assertGreater(backoff.current_seconds, 2.0)
        backoff.reset()
        self.assertEqual(backoff.current_seconds, 2.0)
        self.assertEqual(backoff.delay_for_empty_poll(), 2.0)

    def test_base_is_floored_and_max_is_at_least_base(self):
        backoff = PollBackoff(0.01, 1.0, 2.0)
        self.assertEqual(backoff.base_seconds, worker.MIN_POLL_SECONDS)
        backoff = PollBackoff(60.0, 10.0, 2.0)
        self.assertEqual(backoff.max_seconds, 60.0)
        self.assertEqual(backoff.delay_for_empty_poll(), 60.0)

    def test_non_finite_parameters_fall_back_to_defaults(self):
        backoff = PollBackoff(float("inf"), float("inf"), float("inf"))
        self.assertEqual(backoff.base_seconds, worker.DEFAULT_POLL_SECONDS)
        self.assertEqual(backoff.max_seconds, worker.DEFAULT_POLL_MAX_SECONDS)
        delays = [backoff.delay_for_empty_poll() for _ in range(12)]
        self.assertTrue(all(delay <= worker.DEFAULT_POLL_MAX_SECONDS for delay in delays))
        self.assertEqual(delays[-1], worker.DEFAULT_POLL_MAX_SECONDS)

    def test_factor_of_one_keeps_fixed_interval(self):
        backoff = PollBackoff(5.0, 900.0, 1.0)
        delays = [backoff.delay_for_empty_poll() for _ in range(3)]
        self.assertEqual(delays, [5.0, 5.0, 5.0])

    def test_defaults_keep_worst_case_neon_consumption_below_free_allowance(self):
        # Model documented in services/todo_gateway/README.md: at the capped
        # interval, each poll wakes the Neon compute once and it stays active
        # for the 300s scale-to-zero window before suspending again.
        scale_to_zero_seconds = 300.0
        compute_cu = 0.25
        hours_per_month = 24 * 30
        free_allowance_cu_hours = 100.0

        # The cap must exceed the scale-to-zero window, otherwise the
        # compute never suspends between polls.
        self.assertGreater(
            worker.DEFAULT_POLL_MAX_SECONDS, scale_to_zero_seconds
        )
        duty_cycle = scale_to_zero_seconds / worker.DEFAULT_POLL_MAX_SECONDS
        worst_case_cu_hours = compute_cu * hours_per_month * duty_cycle
        self.assertLess(worst_case_cu_hours, free_allowance_cu_hours)


class _StopLoop(Exception):
    pass


class RunLoopTests(unittest.TestCase):
    def test_loop_backs_off_when_empty_and_resets_when_work_arrives(self):
        results = iter(
            [
                {"reserved": 0, "processed": 0, "retried": 0, "dlq": 0},
                {"reserved": 0, "processed": 0, "retried": 0, "dlq": 0},
                {"reserved": 1, "processed": 1, "retried": 0, "dlq": 0},
                {"reserved": 0, "processed": 0, "retried": 0, "dlq": 0},
            ]
        )
        sleeps: list[float] = []

        def fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            if len(sleeps) == 3:
                raise _StopLoop

        backoff = PollBackoff(2.0, 900.0, 2.0)
        with patch.object(
            worker, "process_once", side_effect=lambda q, s: next(results)
        ):
            with self.assertRaises(_StopLoop):
                worker.run_loop(object(), object(), backoff, sleep=fake_sleep)

        # Empty, empty (growing), work (no sleep, reset), empty (base again).
        self.assertEqual(sleeps, [2.0, 4.0, 2.0])

    def test_once_processes_one_iteration_without_sleeping(self):
        with patch.object(
            worker,
            "process_once",
            return_value={"reserved": 0, "processed": 0, "retried": 0, "dlq": 0},
        ) as process:
            rc = worker.run_loop(
                object(),
                object(),
                PollBackoff(2.0, 900.0, 2.0),
                once=True,
                sleep=lambda _: self.fail("sleep must not be called with --once"),
            )
        self.assertEqual(rc, 0)
        process.assert_called_once()


if __name__ == "__main__":
    unittest.main()
