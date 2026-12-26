"""Local investigation probes for the current paths of #141027 and #149598."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from gateway.session_controls import AuthorityConnection
from tests.gateway.test_session_authority_cancel_settlement import (
    ACTOR, REF, _authority, _wire_turn_agent,
)
from tests.gateway.test_session_steer_stale_busy_refusal import _claim_without_agent
from tests.gateway.test_session_mutation_model_busy import _owner, _running_model
from tests.fixtures.storage_read import session_row
from tests.waiting import async_wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize("verb,status", [("steer", "queued"), ("redirect", "redirected")])
async def test_current_owner_corrects_before_running_turn_finishes(tmp_path, monkeypatch, verb, status):
    db, authority = _authority(tmp_path, monkeypatch)
    with db:
        release = await _claim_without_agent(authority, monkeypatch)
        generation = authority._handle(REF).execution_generation
        calls = []
        agent = SimpleNamespace(
            interrupted=0,
            steer=lambda text: calls.append(("steer", text)) or True,
            redirect=lambda text: calls.append(("redirect", text)) or True,
        )
        _wire_turn_agent(authority, generation, agent)
        connection = AuthorityConnection(authority, object(), {"user_id": "human"})
        connection.actor = ACTOR
        try:
            before = [r.admission_id for r in db.admissions.list(session_id="s", pending_only=False)]
            reply = await connection.dispatch({"id": 1, "method": "session." + verb, "params": {
                "session_id": "s", "text": "FOLLOWUP", "execution_generation": generation,
            }})
            assert reply["result"]["status"] == status, reply
            assert calls == [(verb, "FOLLOWUP")]
            assert not release.is_set(), "the correction must reach the agent before turn completion"
            assert [r.admission_id for r in db.admissions.list(session_id="s", pending_only=False)] == before
            print(json.dumps({"verb": verb, "receipt": reply["result"], "delivered_before_release": True,
                              "additional_fifo_admissions": 0}))
        finally:
            release.set()
            await asyncio.wait_for(authority.sessions["s"].task, 5)
            await connection.close()


@pytest.mark.asyncio
async def test_current_owner_returns_pending_pick_without_mutating_running_model(tmp_path, monkeypatch):
    from gateway.session_contract import Submission
    started, release = asyncio.Event(), asyncio.Event()

    async def handle(event):
        started.set()
        await release.wait()
        return "done"

    store, db, authority, owner, ref = _owner(tmp_path, monkeypatch, handle)
    try:
        await authority.submit(owner.actor, Submission("running", ref, {"text": "RUNNING"}, "queue"))
        await asyncio.wait_for(started.wait(), 5)
        snap = session_row(db, ref.session_id)
        reply = await owner.dispatch({"id": 2, "method": "session.mutate", "params": {
            "session_id": ref.session_id, "request_id": "pick", "operation": "model",
            "expected_revision": snap["runtime_revision"], "expected_generation": snap["runtime_generation"],
            "payload": {"model": "picked"},
        }})
        assert reply["result"]["status"] == "deferred", reply
        assert reply["result"]["model"] == "picked", reply
        assert _running_model(authority, ref) == "frozen"
        assert not release.is_set()
        print(json.dumps({"busy_model_receipt": reply["result"], "running_model": "frozen"}))
        release.set()
        await async_wait_until(lambda: _running_model(authority, ref) == "picked", timeout=10,
                               what="pending model committed at the boundary")
    finally:
        release.set()
        await owner.close()
        store.close_all_db_handles()
