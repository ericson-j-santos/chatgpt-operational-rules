from __future__ import annotations

import logging
import unittest
from unittest.mock import patch

from services.todo_gateway import worker


class _CaptureHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class LifecycleTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _CaptureHandler()
        worker.LOGGER.addHandler(self.handler)
        worker.LOGGER.setLevel(logging.INFO)
        self._propagate = worker.LOGGER.propagate
        worker.LOGGER.propagate = False

    def tearDown(self) -> None:
        worker.LOGGER.removeHandler(self.handler)
        worker.LOGGER.propagate = self._propagate

    def _events(self) -> list[logging.LogRecord]:
        return [r for r in self.handler.records if hasattr(r, "event")]

    def test_completed_execution_emits_started_then_completed(self):
        result_value = {"reserved": 2, "processed": 1, "retried": 1, "dlq": 0}
        ticks = iter([100.0, 100.25])
        with patch.object(worker, "process_once", return_value=result_value):
            result = worker.run_execution(
                object(),
                object(),
                correlation_id="corr-test-1",
                clock=lambda: next(ticks),
            )
        self.assertEqual(result, result_value)
        events = self._events()
        self.assertEqual(
            [r.event for r in events],
            [worker.EVENT_EXECUTION_STARTED, worker.EVENT_EXECUTION_COMPLETED],
        )
        for record in events:
            self.assertEqual(record.correlation_id, "corr-test-1")
        completed = events[1]
        self.assertEqual(completed.duration_ms, 250.0)
        self.assertEqual(completed.result, result_value)

    def test_failed_execution_emits_started_then_failed_and_reraises(self):
        ticks = iter([10.0, 10.5])
        with patch.object(
            worker,
            "process_once",
            side_effect=RuntimeError("sensitive detail must not be logged"),
        ):
            with self.assertRaises(RuntimeError):
                worker.run_execution(
                    object(),
                    object(),
                    correlation_id="corr-test-2",
                    clock=lambda: next(ticks),
                )
        events = self._events()
        self.assertEqual(
            [r.event for r in events],
            [worker.EVENT_EXECUTION_STARTED, worker.EVENT_EXECUTION_FAILED],
        )
        failed = events[1]
        self.assertEqual(failed.correlation_id, "corr-test-2")
        self.assertEqual(failed.duration_ms, 500.0)
        # Only the named cause (exception class) is recorded, never the message.
        self.assertEqual(failed.failure_cause, "RuntimeError")
        for record in events:
            self.assertNotIn(
                "sensitive detail", record.getMessage() + str(record.__dict__)
            )

    def test_correlation_id_is_generated_when_not_supplied(self):
        with patch.object(
            worker,
            "process_once",
            return_value={"reserved": 0, "processed": 0, "retried": 0, "dlq": 0},
        ):
            worker.run_execution(object(), object())
        events = self._events()
        self.assertEqual(len(events), 2)
        generated = events[0].correlation_id
        self.assertTrue(generated.startswith("worker-"))
        self.assertEqual(events[1].correlation_id, generated)

    def test_telemetry_failure_never_breaks_execution(self):
        def exploding_emit(*args, **kwargs):
            raise RuntimeError("telemetry backend down")

        result_value = {"reserved": 1, "processed": 1, "retried": 0, "dlq": 0}
        with patch.object(worker, "process_once", return_value=result_value):
            result = worker.run_execution(object(), object(), emit=exploding_emit)
        self.assertEqual(result, result_value)

    def test_emit_lifecycle_event_swallows_logger_errors(self):
        with patch.object(worker.LOGGER, "info", side_effect=RuntimeError("boom")):
            # Must not raise.
            worker.emit_lifecycle_event(worker.EVENT_EXECUTION_STARTED, "corr-x")


if __name__ == "__main__":
    unittest.main()
