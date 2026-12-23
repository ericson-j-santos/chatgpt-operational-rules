"""Deterministic tests for the candidate worker and transaction protocol.
PostgreSQL and Notion are NOT contacted by these tests.
"""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from services.todo_gateway import worker
from services.todo_gateway.repository import PostgresQueueRepository, ReservedEvent
from services.todo_gateway.notion_sink import PermanentSinkError, TransientSinkError

class Queue(PostgresQueueRepository):
    def __init__(self, *, attempts=2, lease=True, lock=True, row=True):
        self.item = ReservedEvent(SimpleNamespace(event_id='evt-test', idempotency_key='a'*64), 2)
        self.attempts, self.lease, self.lock, self.row = attempts, lease, lock, row
        self.calls=[]; self.state='PROCESSING'; self.open=False; self.pinned=False
        self.commits=0; self.rollbacks=0
    def reserve(self, **kw): return [self.item]
    @contextmanager
    def _connect(self):
        self.open=True
        try:
            yield self
        except BaseException:
            self.rollbacks+=1
            raise
        else: self.commits+=1
        finally:
            self.open=False; self.pinned=False
    def cursor(self): return self
    def __enter__(self): return self
    def __exit__(self,*_): pass
    def execute(self, sql, params):
        assert self.open
        self.calls.append((sql,params))
        if 'pg_try_advisory_xact_lock' in sql: self.result=(self.lock,)
        elif 'FOR UPDATE SKIP LOCKED' in sql:
            assert 'attempts=%s' in sql and "state='PROCESSING'" in sql and 'lease_until > clock_timestamp()' in sql
            assert params==(self.item.event.event_id,self.item.event.idempotency_key,self.item.attempts)
            self.pinned=self.row and self.lease and self.state=='PROCESSING' and self.attempts==params[2]
            self.result=(params[0],) if self.pinned else None
        elif 'ack_event' in sql:
            assert self.pinned; self.state='PROCESSED'; self.result=(True,)
        elif 'fail_event' in sql:
            assert self.pinned; self.state='DLQ' if params[2]==1 else 'PENDING'; self.result=(self.state,)
        else: raise AssertionError(sql)
    def fetchone(self): return self.result

@pytest.mark.parametrize('kw',[{'attempts':3},{'lease':False},{'lock':False},{'row':False}])
def test_invalid_reservation_never_calls_sink_or_transitions(kw):
    queue=Queue(**kw); sink=MagicMock()
    r=worker.process_once(queue,sink)
    assert r['stale_or_busy']==1 and r['processed']==0
    sink.upsert.assert_not_called()
    assert not any('ack_event' in q or 'fail_event' in q for q,_ in queue.calls)


def test_success_holds_row_during_sink_and_no_second_effect():
    queue=Queue(); sink=MagicMock()
    def upsert(event):
        assert queue.open and queue.pinned
        # Lease expires during IO. A competing reserve must skip the locked row.
        queue.lease=False
        assert queue.pinned
    sink.upsert.side_effect=upsert
    assert worker.process_once(queue,sink)['processed']==1
    assert queue.state=='PROCESSED' and queue.commits==1
    assert worker.process_once(queue,sink)['stale_or_busy']==1
    assert sink.upsert.call_count==1

@pytest.mark.parametrize('error,state,field',[(PermanentSinkError('invalid'),'DLQ','dlq'),(TransientSinkError('unavailable'),'PENDING','retried')])
def test_failure_transition_uses_same_pinned_row(error,state,field):
    queue=Queue(); sink=MagicMock(); sink.upsert.side_effect=error
    assert worker.process_once(queue,sink)[field]==1
    assert queue.state==state and queue.commits==1


def test_unfinalized_guard_rolls_back():
    queue=Queue()
    with pytest.raises(RuntimeError,match='without final transition'):
        with queue.reservation_guard(queue.item) as claim: assert claim is not None
    assert queue.rollbacks==1 and queue.commits==0


def test_ack_failure_never_uses_unbound_fail():
    queue=Queue(); sink=MagicMock(); original=queue.execute
    def rejected(sql, params):
        original(sql,params)
        if 'ack_event' in sql: queue.result=(False,)
    queue.execute=rejected
    with pytest.raises(RuntimeError,match='ack rejected'): worker.process_once(queue,sink)
    assert queue.rollbacks==1
    assert not any('fail_event' in q for q,_ in queue.calls)
