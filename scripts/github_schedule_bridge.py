#!/usr/bin/env python3
"""Ponte idempotente GitHub Actions -> TODO Gateway para o ciclo horário do TODO Global."""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from scripts.todo_event_bus import make_idempotency_key, utc_now_iso

DEFAULT_REPOSITORY = "ericson-j-santos/chatgpt-operational-rules"
DEFAULT_WORKFLOW = "todo-global-hourly-cycle.yml"
DEFAULT_BRANCH = "main"
DEFAULT_GATEWAY_URL = "http://127.0.0.1:8094"
DEFAULT_STATE_FILE = "todo-global-hourly-bridge-state.json"
TERMINAL_STATUSES = {"CONCLUÍDO", "CANCELADO"}
ALLOWED_RUN_EVENTS = {"schedule", "workflow_dispatch"}
READY_AUTOMATION_STATES = {"READY_FOR_AI", "READY"}
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
FAR_FUTURE = "9999-12-31T23:59:59Z"


@dataclass(frozen=True)
class WorkflowRun:
    run_id: int
    event: str
    head_branch: str
    head_sha: str
    html_url: str
    created_at: str


class BridgeError(RuntimeError):
    pass


def _candidate_sort_key(item: dict[str, Any]) -> tuple[int, str, str]:
    todo = item.get("todo") or {}
    priority = str(todo.get("priority") or "").strip().upper()
    rank = PRIORITY_RANK.get(priority, len(PRIORITY_RANK))
    created_at = str(todo.get("created_at") or item.get("created_at") or FAR_FUTURE)
    key = str(item.get("idempotency_key") or "")
    return rank, created_at, key


def _select_dispatch_candidate(
    items: list[Any],
    continuation_basis: set[str],
    scheduler_key: str,
    *,
    only_keys: set[str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, int]]:
    counters = {
        "duplicate_or_existing": 0,
        "skipped_terminal": 0,
        "skipped_untyped": 0,
        "skipped_not_ready": 0,
        "eligible": 0,
        "skipped_by_capacity": 0,
    }
    candidates: list[dict[str, Any]] = []

    for raw in items:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("idempotency_key") or "")
        if not key or key == scheduler_key:
            continue
        if only_keys is not None and key not in only_keys:
            continue

        todo = raw.get("todo") or {}
        if not isinstance(todo, dict):
            continue
        status = str(todo.get("status") or "").strip().upper()
        if status in TERMINAL_STATUSES:
            counters["skipped_terminal"] += 1
            continue

        action = str(todo.get("automation_action") or "").strip()
        if not action:
            counters["skipped_untyped"] += 1
            continue

        automation_state = str(todo.get("automation_state") or "").strip().upper()
        if automation_state and automation_state not in READY_AUTOMATION_STATES:
            counters["skipped_not_ready"] += 1
            continue

        basis_event_id = str(raw.get("event_id") or "")
        if basis_event_id and basis_event_id in continuation_basis:
            counters["duplicate_or_existing"] += 1
            continue

        candidates.append(raw)

    candidates.sort(key=_candidate_sort_key)
    counters["eligible"] = len(candidates)
    counters["skipped_by_capacity"] = max(0, len(candidates) - 1)
    return (candidates[0] if candidates else None), counters


def _json_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    body = None
    effective_headers = {"Accept": "application/json", "User-Agent": "todo-global-hourly-bridge/1"}
    if headers:
        effective_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        effective_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=effective_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(262144)
            data = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(data, dict):
                raise BridgeError("JSON response must be an object")
            return data
    except HTTPError as exc:
        raise BridgeError(f"HTTP {exc.code} calling {url.split('?')[0]}") from exc
    except (URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
        raise BridgeError(f"request failed for {url.split('?')[0]}: {type(exc).__name__}") from exc


def _github_headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def latest_successful_run(
    repository: str,
    workflow: str,
    branch: str,
    *,
    github_token: str = "",
) -> WorkflowRun | None:
    workflow_ref = quote(workflow, safe="")
    query = urlencode({"status": "success", "per_page": 20})
    url = f"https://api.github.com/repos/{repository}/actions/workflows/{workflow_ref}/runs?{query}"
    data = _json_request("GET", url, headers=_github_headers(github_token))
    runs = data.get("workflow_runs") or []
    if not isinstance(runs, list):
        raise BridgeError("GitHub workflow_runs must be a list")
    eligible = [
        item
        for item in runs
        if isinstance(item, dict)
        and item.get("event") in ALLOWED_RUN_EVENTS
        and item.get("head_branch") == branch
        and item.get("conclusion") == "success"
    ]
    if not eligible:
        return None
    item = max(eligible, key=lambda value: int(value.get("id") or 0))
    return WorkflowRun(
        run_id=int(item["id"]),
        event=str(item["event"]),
        head_branch=str(item["head_branch"]),
        head_sha=str(item.get("head_sha") or ""),
        html_url=str(item.get("html_url") or ""),
        created_at=str(item.get("created_at") or ""),
    )


def _gateway_json(
    method: str,
    gateway_url: str,
    token: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not token:
        raise BridgeError("TODO_GATEWAY_TOKEN is required")
    url = gateway_url.rstrip("/") + path
    return _json_request(
        method,
        url,
        headers={"Authorization": f"Bearer {token}"},
        payload=payload,
    )


def publish_todo4_dev(*, resume: bool = False) -> None:
    """One controlled invocation inside the DEV service, after startup."""
    import httpx
    from scripts.todo_event_bus import TodoEvent
    from services.todo_gateway.notion_sink import NotionTodoSink, _property_value, _version

    def require(ok):
        if not ok:
            raise BridgeError("TODO-4 validation stopped; inspect receipts before retry")

    key = "00dca8e6aad6d365f8b153819872edc6640c1ee7f9a7a88e4a6527872b7c91ec"
    page = "3db4c12bae7c81b28903f703d51e23a4"
    ds = "663a8805d9a648dc92a0308d7a9e87ac"
    require(os.getenv("RENDER_SERVICE_ID") == "srv-dakr45m7bikc73fm67lg")
    require(os.environ["NOTION_DATA_SOURCE_ID"].replace("-", "") == ds)
    token = os.environ["TODO_GATEWAY_TOKEN"]
    require(bool(token.strip()) and token == token.strip())
    import psycopg
    eid = "evt-todo4-render-readyz-dco1v5lckfvc73fbp25g"
    def receipt():
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=15) as db:
            db.execute("SET TRANSACTION READ ONLY")
            return db.execute(
                "SELECT payload,state,attempts FROM todo_bus.queue_events WHERE event_id=%s",
                (eid,)).fetchone()

    approved = os.environ.get("TODO4_APPROVED_COMMIT", "")
    require(len(approved) == 40 and approved == os.environ.get("RENDER_GIT_COMMIT"))
    require(os.environ.get("TODO4_RUN_MODE") == ("resume" if resume else "dev"))
    for attempt in range(3):
        try:
            prior = receipt()
            break
        except psycopg.OperationalError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    require(not resume or prior is not None)
    sink = NotionTodoSink(os.environ["NOTION_TOKEN"], os.environ["NOTION_DATA_SOURCE_ID"])
    try:
        sink._request("GET", "/v1/users/me")
        sink._request("GET", f"/v1/data_sources/{ds}")
        pid = sink._find_page(key)
        require(pid and pid.replace("-", "") == page)
        before = sink._read_page(pid)
        props = before["properties"]
        if not prior:
            require(_version(before["last_edited_time"]) == _version("2026-12-23T23:12:24.704Z"))
        require(_property_value(props["Identificador externo"], "rich_text") == "reqsys#1693")
        if not prior:
            require(_property_value(props["Correlation ID"], "rich_text") ==
                "todo-global-reqsys-runtime-reconcile-20260920")
        event = dict(schema_version="1.0", event_type="todo.updated",
                     event_id="evt-todo4-render-readyz-dco1v5lckfvc73fbp25g",
                     correlation_id="todo4-render-readyz-dco1v5lckfvc73fbp25g",
                     project="ReqSys", producer="render-dev-todo4",
                     occurred_at=prior[0]["occurred_at"] if prior else utc_now_iso(), idempotency_key=key,
                     todo=dict(title="Integrar TODO Global com ReqSys", type="Implementação",
                               status="BLOQUEADO", external_id="reqsys#1693",
                               blocker=_property_value(props["Bloqueio"], "rich_text"),
                               next_action=_property_value(props["Próxima ação"], "rich_text"),
                               expected_page_last_edited_at="2026-12-23T23:12:24.704Z"))
        model = TodoEvent.from_dict(event)
        expected = sink._properties(model)
        from services.todo_gateway.notion_sink import _properties_match
        require(_properties_match(props, {k: v for k, v in expected.items() if k != "Correlation ID"}))
        if prior:
            require(prior == (event, "PROCESSED", 1))
            require(_properties_match(props, expected))
            current = before
            if not resume:
                raise BridgeError("Existing receipt requires explicit audit before replay")
        body = json.dumps(event, ensure_ascii=False, sort_keys=True).encode()
        port = int(os.environ["PORT"])
        require(0 < port < 65536)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False,
                          follow_redirects=False, timeout=15) as client:
            for _ in range(20):
                try:
                    if client.get("/readyz", timeout=3).status_code == 200:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(1)
            else:
                raise BridgeError("gateway not ready")
            for duplicate in ((True,) if prior else (False, True)):
                response = client.post("/v1/events", content=body, headers={
                    "Authorization": "Bearer " + token, "Content-Type": "application/json"})
                require(response.status_code == 202)
                result = response.json()
                require(result.get("accepted") is True and result.get("duplicate") is duplicate
                        and result.get("event_id") == event["event_id"]
                        and result.get("correlation_id") == event["correlation_id"])
                print(json.dumps({"event_id": event["event_id"], "duplicate": duplicate}))
                if not duplicate:
                    for _ in range(20):
                        time.sleep(3)
                        current = sink._read_page(pid)
                        if _properties_match(current["properties"], expected) and receipt() == (event, "PROCESSED", 1):
                            break
                    else:
                        raise BridgeError("projection not confirmed")
                else:
                    time.sleep(6)
                    require(receipt() == (event, "PROCESSED", 1))
                    require(sink._find_page(key) == pid)
                    after = sink._read_page(pid)
                    require(after["last_edited_time"] == current["last_edited_time"])
                    require(_properties_match(after["properties"], expected))
    finally:
        sink.client.close()



def _scheduler_event(run: WorkflowRun) -> tuple[dict[str, Any], str]:
    external_id = "todo-global-hourly-cycle"
    key = make_idempotency_key("AI Control Plane", "Automação", external_id)
    correlation_id = f"gh-hourly-{run.run_id}"
    event = {
        "schema_version": "1.0",
        "event_id": f"evt-gh-hourly-{run.run_id}",
        "event_type": "todo.updated",
        "occurred_at": utc_now_iso(),
        "correlation_id": correlation_id,
        "idempotency_key": key,
        "project": "AI Control Plane",
        "producer": "github-actions-hourly-bridge",
        "todo": {
            "title": "Ciclo horário governado do TODO Global",
            "type": "Automação",
            "external_id": external_id,
            "status": "EM ANDAMENTO",
            "priority": "P1",
            "source": "GitHub",
            "origin": "GitHub Actions",
            "origin_url": run.html_url or None,
            "next_action": "reconciliar e continuar TODOs tipados executáveis",
            "evidence": f"workflow_run_id={run.run_id};head_sha={run.head_sha}",
        },
    }
    return event, key


def process_tick(
    run: WorkflowRun,
    gateway_url: str,
    gateway_token: str,
    *,
    only_keys: set[str] | None = None,
) -> dict[str, Any]:
    event, scheduler_key = _scheduler_event(run)
    publish = _gateway_json("POST", gateway_url, gateway_token, "/v1/events", event)

    todos = _gateway_json("GET", gateway_url, gateway_token, "/v1/todos?limit=200")
    continuations = _gateway_json("GET", gateway_url, gateway_token, "/v1/continuations?limit=200")
    continuation_basis = {
        str(item.get("basis_event_id") or "")
        for item in continuations.get("items", [])
        if isinstance(item, dict)
    }

    selected, counters = _select_dispatch_candidate(
        list(todos.get("items", [])),
        continuation_basis,
        scheduler_key,
        only_keys=only_keys,
    )

    requested = 0
    failures = 0
    details: list[dict[str, str]] = []
    selected_key = ""

    if selected is not None:
        selected_key = str(selected.get("idempotency_key") or "")
        correlation_id = f"gh-hourly-{run.run_id}-{selected_key[:12]}"
        try:
            result = _gateway_json(
                "POST",
                gateway_url,
                gateway_token,
                f"/v1/todos/{quote(selected_key, safe='')}/continue",
                {"correlation_id": correlation_id},
            )
        except BridgeError as exc:
            failures += 1
            details.append({"idempotency_key": selected_key, "result": "error", "detail": str(exc)[:160]})
        else:
            if bool(result.get("duplicate")):
                counters["duplicate_or_existing"] += 1
            else:
                requested = 1
            details.append(
                {
                    "idempotency_key": selected_key,
                    "request_id": str(result.get("request_id") or ""),
                    "result": "duplicate" if result.get("duplicate") else "requested",
                }
            )

    if failures:
        raise BridgeError(f"continuation request failures={failures}")

    return {
        "run_id": run.run_id,
        "run_event": run.event,
        "run_url": run.html_url,
        "head_sha": run.head_sha,
        "scheduler_event_id": event["event_id"],
        "scheduler_event_duplicate": bool(publish.get("duplicate")),
        "requested": requested,
        "duplicate_or_existing": counters["duplicate_or_existing"],
        "skipped_terminal": counters["skipped_terminal"],
        "skipped_untyped": counters["skipped_untyped"],
        "skipped_not_ready": counters["skipped_not_ready"],
        "eligible": counters["eligible"],
        "skipped_by_capacity": counters["skipped_by_capacity"],
        "selected_idempotency_key": selected_key,
        "details": details,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise BridgeError("state file must contain a JSON object")
    return data


def save_state(path: Path, run: WorkflowRun, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = {
        "last_run_id": run.run_id,
        "last_run_url": run.html_url,
        "last_head_sha": run.head_sha,
        "processed_at": utc_now_iso(),
        "result": {
            "requested": result["requested"],
            "duplicate_or_existing": result["duplicate_or_existing"],
            "skipped_terminal": result["skipped_terminal"],
            "skipped_untyped": result["skipped_untyped"],
            "skipped_not_ready": result.get("skipped_not_ready", 0),
            "eligible": result.get("eligible", 0),
            "skipped_by_capacity": result.get("skipped_by_capacity", 0),
            "selected_idempotency_key": result.get("selected_idempotency_key", ""),
        },
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)


def run_once(
    *,
    repository: str,
    workflow: str,
    branch: str,
    gateway_url: str,
    gateway_token: str,
    state_file: Path,
    github_token: str = "",
) -> dict[str, Any]:
    run = latest_successful_run(repository, workflow, branch, github_token=github_token)
    if run is None:
        return {"result": "NO_ELIGIBLE_RUN"}

    state = load_state(state_file)
    if int(state.get("last_run_id") or 0) == run.run_id:
        return {"result": "ALREADY_PROCESSED", "run_id": run.run_id}

    result = process_tick(run, gateway_url, gateway_token)
    save_state(state_file, run, result)
    return {"result": "PROCESSED", **result}


def main() -> int:
    parser = argparse.ArgumentParser(description="Ponte GitHub Actions -> TODO Gateway")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_SCHEDULE_REPOSITORY", DEFAULT_REPOSITORY))
    parser.add_argument("--workflow", default=os.environ.get("GITHUB_SCHEDULE_WORKFLOW", DEFAULT_WORKFLOW))
    parser.add_argument("--branch", default=os.environ.get("GITHUB_SCHEDULE_BRANCH", DEFAULT_BRANCH))
    parser.add_argument("--gateway-url", default=os.environ.get("TODO_GATEWAY_URL", DEFAULT_GATEWAY_URL))
    parser.add_argument("--state-file", type=Path, default=Path(os.environ.get("GITHUB_SCHEDULE_STATE_FILE", DEFAULT_STATE_FILE)))
    args = parser.parse_args()

    interval = max(30, min(args.interval_seconds, 900))
    token = os.environ.get("TODO_GATEWAY_TOKEN", "")
    github_token = os.environ.get("GITHUB_TOKEN", "")

    while True:
        try:
            result = run_once(
                repository=args.repository,
                workflow=args.workflow,
                branch=args.branch,
                gateway_url=args.gateway_url,
                gateway_token=token,
                state_file=args.state_file,
                github_token=github_token,
            )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
        except (BridgeError, OSError, ValueError, json.JSONDecodeError) as exc:
            print(
                json.dumps(
                    {"result": "ERROR", "error": str(exc)[:240]},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                flush=True,
            )
            if args.once:
                return 1

        if args.once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] in (["--todo4-dev"], ["--todo4-resume"]):
        try:
            publish_todo4_dev(resume=sys.argv[1] == "--todo4-resume")
        except Exception as exc:
            import traceback
            lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__)
                     if f.name == "publish_todo4_dev"]
            kind = type(exc).__name__
            if kind not in {"BridgeError", "KeyError", "OperationalError", "ReadTimeout",
                            "ConnectTimeout", "PermanentSinkError", "TransientSinkError",
                            "VerificationError", "ConnectError", "ValueError"}:
                kind = "other"
            if kind == "PermanentSinkError":
                import re
                code = re.fullmatch(r"Notion HTTP ([45][0-9]{2})", str(exc))
                kind = "Notion_" + (code.group(1) if code else "shape_or_duplicate")
            print("TODO4_STOPPED line=%d kind=%s" % (lines[-1] if lines else 0, kind), flush=True)
            raise SystemExit(1) from None
        raise SystemExit(0)
    raise SystemExit(main())
