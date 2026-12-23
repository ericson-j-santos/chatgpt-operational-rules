from __future__ import annotations

import argparse
import logging
import os
import time
import uuid
from typing import Any

from services.todo_gateway.notion_sink import (
    NotionTodoSink,
    PermanentSinkError,
    TransientSinkError,
)
from services.todo_gateway.repository import PostgresQueueRepository

LOGGER = logging.getLogger("todo_worker")

# Structured lifecycle telemetry for each AutoContinue/worker execution
# (one polling iteration). Events are emitted through LOGGER with
# ``extra`` fields, following the gateway pattern (see gateway.py):
#
# - ``autocontinue.execution_started``: before ``process_once`` runs.
#   Fields: event, correlation_id.
# - ``autocontinue.execution_completed``: after ``process_once`` returns.
#   Fields: event, correlation_id, duration_ms, result (the integer
#   counters reserved/processed/retried/dlq only).
# - ``autocontinue.execution_failed``: when ``process_once`` raises.
#   Fields: event, correlation_id, duration_ms, failure_cause (the
#   exception class name only -- never the exception message, payloads
#   or secrets).
#
# Emission is fail-safe: a telemetry failure never changes the outcome
# of the execution itself.
EVENT_EXECUTION_STARTED = "autocontinue.execution_started"
EVENT_EXECUTION_COMPLETED = "autocontinue.execution_completed"
EVENT_EXECUTION_FAILED = "autocontinue.execution_failed"


def emit_lifecycle_event(
    event: str,
    correlation_id: str,
    *,
    duration_ms: float | None = None,
    result: dict[str, int] | None = None,
    failure_cause: str | None = None,
) -> None:
    """Emit one lifecycle event; never raise."""
    extra: dict[str, Any] = {"event": event, "correlation_id": correlation_id}
    if duration_ms is not None:
        extra["duration_ms"] = round(float(duration_ms), 3)
    if result is not None:
        extra["result"] = dict(result)
    if failure_cause is not None:
        extra["failure_cause"] = failure_cause
    try:
        LOGGER.info("autocontinue lifecycle %s", event, extra=extra)
    except Exception:
        # Telemetry must never break the execution it observes.
        pass


def run_execution(
    queue: Any,
    sink: Any,
    *,
    correlation_id: str | None = None,
    clock: Any = time.monotonic,
    emit: Any = emit_lifecycle_event,
) -> dict[str, int]:
    """Run one execution with started/completed/failed telemetry.

    The exception from a failed execution is re-raised unchanged after
    the failed event is emitted, preserving the previous behaviour.
    """
    effective_correlation_id = correlation_id or f"worker-{uuid.uuid4().hex}"

    def _safe_emit(*args: Any, **kwargs: Any) -> None:
        try:
            emit(*args, **kwargs)
        except Exception:
            pass

    started_at = clock()
    _safe_emit(EVENT_EXECUTION_STARTED, effective_correlation_id)
    try:
        result = process_once(queue, sink)
    except Exception as exc:
        _safe_emit(
            EVENT_EXECUTION_FAILED,
            effective_correlation_id,
            duration_ms=(clock() - started_at) * 1000.0,
            failure_cause=type(exc).__name__,
        )
        raise
    _safe_emit(
        EVENT_EXECUTION_COMPLETED,
        effective_correlation_id,
        duration_ms=(clock() - started_at) * 1000.0,
        result=result,
    )
    return result


def process_once(
    queue: Any,
    sink: Any,
    *,
    limit: int = 10,
    lease_seconds: int = 120,
    max_attempts: int = 3,
    backoff_seconds: int = 30,
) -> dict[str, int]:
    reserved = queue.reserve(limit=limit, lease_seconds=lease_seconds)
    result = {"reserved": len(reserved), "processed": 0, "retried": 0, "dlq": 0}
    for item in reserved:
        try:
            with queue.idempotency_lock(item.event.idempotency_key):
                sink.upsert(item.event)
                if not queue.ack(item.event.event_id):
                    raise TransientSinkError(f"ack failed for {item.event.event_id}")
        except PermanentSinkError as exc:
            target = queue.fail(
                item.event.event_id,
                str(exc),
                max_attempts=1,
                backoff_seconds=0,
            )
            result["dlq" if target == "DLQ" else "retried"] += 1
        except Exception as exc:
            target = queue.fail(
                item.event.event_id,
                str(exc),
                max_attempts=max_attempts,
                backoff_seconds=max(backoff_seconds, getattr(exc, "retry_after_seconds", 0)),
            )
            result["dlq" if target == "DLQ" else "retried"] += 1
        else:
            result["processed"] += 1
    return result


def build_from_env():
    database_url = os.environ.get("DATABASE_URL", "")
    notion_token = os.environ.get("NOTION_TOKEN", "")
    data_source_id = os.environ.get("NOTION_DATA_SOURCE_ID", "")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required")
    if not notion_token or not data_source_id:
        raise RuntimeError("NOTION_TOKEN and NOTION_DATA_SOURCE_ID are required")
    from services.todo_gateway.triage_pipeline import TriageProjectionSink
    queue = PostgresQueueRepository(database_url)
    return queue, TriageProjectionSink(notion_token, data_source_id, queue=queue)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

    queue, sink = build_from_env()
    while True:
        result = run_execution(queue, sink)
        if args.once:
            return 0
        if result["reserved"] == 0:
            time.sleep(max(0.2, args.poll_seconds))


if __name__ == "__main__":
    raise SystemExit(main())
