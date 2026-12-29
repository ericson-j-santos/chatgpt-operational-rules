# TODO Global Event Gateway + Worker

Bootstrap service for the universal asynchronous TODO flow.

## Processes

- Gateway: `uvicorn services.todo_gateway.asgi:app --host 0.0.0.0 --port ${PORT:-8000}`
- Worker: `python -m services.todo_gateway.worker`

## Required environment

- `DATABASE_URL`: PostgreSQL connection string for an isolated TODO bus database/branch.
- `TODO_GATEWAY_TOKEN`: bearer token used by producers to publish events.
- `NOTION_TOKEN`: Notion internal/public integration token with query/insert/update access to TODO Global.
- `NOTION_DATA_SOURCE_ID`: Notion data source UUID for TODO Global.

Do not commit values. Configure them only in the authorized secret store of the target environment.

## Worker polling (adaptive backoff)

Optional environment:

- `TODO_WORKER_POLL_SECONDS` (default `2`): base/minimum poll interval. This
  is the interval right after the worker starts and immediately after any
  poll that reserves work, so responsiveness is unchanged while work flows.
- `TODO_WORKER_POLL_MAX_SECONDS` (default `900`): cap for the poll interval
  while the queue stays empty.
- `TODO_WORKER_POLL_BACKOFF_FACTOR` (default `2`): multiplier applied to the
  interval after each consecutive empty poll, up to the cap. The interval
  resets to the base as soon as a poll reserves work.

Why: a fixed 2s loop keeps the backing PostgreSQL compute awake around the
clock. On Neon free (0.25 CU minimum, 300s scale-to-zero), an always-awake
compute costs ~0.25 CU × 720h ≈ 180 CU-hours/month, above the 100 CU-hours
free allowance (measured in Dec 2026: ~439 active hours ≈ 110 CU-hours in
the shared `reqsys-dev` project). With the defaults above, the interval
reaches the 900s cap after ~9 empty polls; in steady state each poll wakes
the compute once and it suspends again after the 300s window, a duty cycle
of 300/900 ≈ 1/3, i.e. ~0.25 CU × 720h × 1/3 ≈ 60 CU-hours/month in the
worst case of a permanently empty queue — below the free allowance. Any
other client of the same database adds its own consumption on top.

Note: `/readyz` still performs a live `SELECT 1` on every call by design —
its result is never cached, so readiness keeps reflecting the real state
of the queue. Callers that poll `/readyz` frequently (health checks) also
wake the database; that traffic is outside the worker's control and was
left unchanged intentionally.

## Contract

`POST /v1/events` receives `TodoEvent v1`. HTTP 202 means **persisted/accepted by the queue**, not completed.

The gateway additionally rejects operationally invalid terminal states:

- `CONCLUÍDO` requires `completion_criteria` and `evidence`;
- `BLOQUEADO` requires `blocker` and `next_action`.

The worker:

1. reserves events with lease;
2. obtains a PostgreSQL advisory lock for the logical `idempotency_key`;
3. performs idempotent Notion lookup by `Chave de idempotência`;
4. creates or updates exactly one canonical TODO;
5. performs an independent readback of every supplied property, including evidence and next action;
6. acknowledges only after readback succeeds;
7. retries transient failures;
8. sends permanent failures / exhausted transient failures to DLQ.

The daily reconciliation remains a safety net and is not the primary event path.

## Worker lifecycle telemetry

Each worker execution (one polling iteration, the AutoContinue cycle)
emits structured log events through the `todo_worker` logger, using
`extra` fields (same pattern as the gateway):

| Event | When | Fields |
| --- | --- | --- |
| `autocontinue.execution_started` | before the execution runs | `event`, `correlation_id` |
| `autocontinue.execution_completed` | after it returns | `event`, `correlation_id`, `duration_ms`, `result` (integer counters `reserved`/`processed`/`retried`/`dlq` only) |
| `autocontinue.execution_failed` | when it raises (re-raised unchanged) | `event`, `correlation_id`, `duration_ms`, `failure_cause` (exception class name only) |

`correlation_id` is generated per execution as `worker-<uuid4 hex>`
when the caller does not supply one, and is identical across the
started/completed/failed pair of the same execution. Exception
messages, payloads and secrets are never logged. Emission is
fail-safe: a telemetry failure never changes the execution outcome.
Polling behaviour (interval and when the worker sleeps) is unchanged.

## Security

- fail closed when required environment is absent;
- bearer token comparison uses constant-time comparison;
- payload limit: 64 KiB;
- no credentials in logs or queue error text by design;
- Notion errors are reduced to status class instead of response bodies;
- production/deployment and secret configuration require explicit human authorization.

## Safe partial updates and replay

Omitted optional fields are preserved. An explicitly supplied null/empty optional
text or URL clears that field; null clears optional selections. Required state and
identity fields are always checked. An identical persisted payload returns after
a read-only comparison instead of issuing another PATCH. Duplicate, incomplete,
archived or mismatched page results fail closed. Verification compares semantic
values, not Notion-generated IDs, formatting or colors, and never logs field values.

A producer updating an existing page may supply
`todo.expected_page_last_edited_at` from its trusted Notion snapshot. A stale version
blocks the write and requires a new snapshot; it must not be blindly retried.
This precondition is **not atomic server-side compare-and-swap**. It does not
replace the existing shared PostgreSQL idempotency lock, reserve a task for a chat,
or protect against writers that bypass that lock. Do not treat this increment as
completion of the cross-agent portfolio reservation tracked in issue #137.

The integrity suite is part of the existing gate, with positive, negative,
field-by-field false-success, replay, stale-snapshot and preservation controls.
Its MockTransport cases simulate Notion; they do not prove live Notion integration.
Deployment and end-to-end validation against the authorized real destination
remain separate gates, tied to the tested SHA.
