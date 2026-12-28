from __future__ import annotations

import argparse
import logging
import math
import os
import time
from typing import Any

from services.todo_gateway.notion_sink import (
    NotionTodoSink,
    PermanentSinkError,
    TransientSinkError,
)
from services.todo_gateway.repository import PostgresQueueRepository

LOGGER = logging.getLogger("todo_worker")

# Adaptive polling defaults. The base interval preserves the historical
# TODO_WORKER_POLL_SECONDS behaviour (responsiveness when work is flowing).
# While the queue stays empty the interval grows exponentially up to the max,
# which defaults to 900s so it stays above the 300s scale-to-zero window of
# the free Neon compute: the database can suspend between polls instead of
# being kept awake by a fixed 2s loop (~180 CU-hours/month at 0.25 CU, above
# the 100 CU-hours free allowance; see README for the full estimate).
DEFAULT_POLL_SECONDS = 2.0
DEFAULT_POLL_MAX_SECONDS = 900.0
DEFAULT_POLL_BACKOFF_FACTOR = 2.0
MIN_POLL_SECONDS = 0.2


class PollBackoff:
    """Exponential backoff for empty-queue polling.

    ``delay_for_empty_poll`` returns the delay to sleep now and grows the
    next one by ``factor``, capped at ``max_seconds``. ``reset`` is called
    as soon as a poll reserves work, restoring the base interval so new
    work is picked up without added latency.
    """

    def __init__(
        self,
        base_seconds: float,
        max_seconds: float,
        factor: float = DEFAULT_POLL_BACKOFF_FACTOR,
    ) -> None:
        base = float(base_seconds)
        ceiling = float(max_seconds)
        multiplier = float(factor)
        self.base_seconds = (
            max(MIN_POLL_SECONDS, base) if math.isfinite(base) else DEFAULT_POLL_SECONDS
        )
        self.max_seconds = (
            max(self.base_seconds, ceiling)
            if math.isfinite(ceiling)
            else DEFAULT_POLL_MAX_SECONDS
        )
        self.factor = (
            max(1.0, multiplier) if math.isfinite(multiplier) else DEFAULT_POLL_BACKOFF_FACTOR
        )
        self._current = self.base_seconds

    @property
    def current_seconds(self) -> float:
        return self._current

    def delay_for_empty_poll(self) -> float:
        delay = self._current
        if self.factor > 1.0:
            self._current = min(self.max_seconds, self._current * self.factor)
        return delay

    def reset(self) -> None:
        self._current = self.base_seconds


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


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


def run_loop(
    queue: Any,
    sink: Any,
    backoff: PollBackoff,
    *,
    once: bool = False,
    sleep=time.sleep,
) -> int:
    while True:
        result = process_once(queue, sink)
        LOGGER.info("worker iteration %s", result)
        if once:
            return 0
        if result["reserved"] == 0:
            delay = backoff.delay_for_empty_poll()
            LOGGER.debug("queue empty; next poll in %.1f seconds", delay)
            sleep(delay)
        else:
            backoff.reset()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=_float_env("TODO_WORKER_POLL_SECONDS", DEFAULT_POLL_SECONDS),
        help="base/minimum poll interval in seconds (env TODO_WORKER_POLL_SECONDS)",
    )
    parser.add_argument(
        "--poll-max-seconds",
        type=float,
        default=_float_env("TODO_WORKER_POLL_MAX_SECONDS", DEFAULT_POLL_MAX_SECONDS),
        help="maximum poll interval in seconds while the queue stays empty "
        "(env TODO_WORKER_POLL_MAX_SECONDS)",
    )
    parser.add_argument(
        "--poll-backoff-factor",
        type=float,
        default=_float_env(
            "TODO_WORKER_POLL_BACKOFF_FACTOR", DEFAULT_POLL_BACKOFF_FACTOR
        ),
        help="multiplier applied to the poll interval after each empty poll "
        "(env TODO_WORKER_POLL_BACKOFF_FACTOR)",
    )
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

    queue, sink = build_from_env()
    backoff = PollBackoff(
        args.poll_seconds, args.poll_max_seconds, args.poll_backoff_factor
    )
    return run_loop(queue, sink, backoff, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
