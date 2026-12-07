"""Tests for the kanban worker turn-end stop guard."""

from __future__ import annotations

import pytest

from agent.kanban_stop import (
    build_kanban_stop_nudge,
    kanban_stop_nudge_enabled,
    session_called_kanban_terminal,
)


@pytest.fixture
def clear_kanban_env(monkeypatch):
    for var in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_STOP_NUDGE"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_env_can_disable(clear_kanban_env):
    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_abc")
    clear_kanban_env.setenv("HERMES_KANBAN_STOP_NUDGE", "0")
    assert kanban_stop_nudge_enabled() is False
    assert build_kanban_stop_nudge(messages=[]) is None


def test_nudge_disabled_inside_delegated_child(clear_kanban_env):
    from agent.delegation_context import delegated_child_context

    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_parent")

    assert kanban_stop_nudge_enabled() is True
    with delegated_child_context():
        assert kanban_stop_nudge_enabled() is False
        assert build_kanban_stop_nudge(messages=[]) is None
    assert kanban_stop_nudge_enabled() is True


def test_nudge_disabled_inside_non_dispatcher_context(clear_kanban_env):
    from agent.delegation_context import non_dispatcher_owned_context

    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_parent")

    assert kanban_stop_nudge_enabled() is True
    with non_dispatcher_owned_context():
        assert kanban_stop_nudge_enabled() is False
        assert build_kanban_stop_nudge(messages=[]) is None
    assert kanban_stop_nudge_enabled() is True


def test_nudge_when_no_terminal_tool(clear_kanban_env):
    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_46be8aa5")
    messages = [
        {"role": "user", "content": "work kanban task"},
        {
            "role": "assistant",
            "content": "Let me write the comprehensive recipe.",
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "kanban_heartbeat", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "name": "kanban_heartbeat", "tool_call_id": "1", "content": "ok"},
    ]
    nudge = build_kanban_stop_nudge(messages=messages, attempts=0)
    assert nudge is not None
    assert "kanban_complete" in nudge
    assert "kanban_block" in nudge
    assert "t_46be8aa5" in nudge


def test_no_nudge_after_kanban_complete(clear_kanban_env):
    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_abc")
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "kanban_complete", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "name": "kanban_complete", "tool_call_id": "1", "content": "done"},
    ]
    assert session_called_kanban_terminal(messages) is True
    assert build_kanban_stop_nudge(messages=messages) is None


# ── Integration: agent nudge + dispatcher bounded retry ──────────────
# These tests verify the two layers compose correctly: the agent-side
# nudge fires first (up to 2 attempts), and if the worker still exits
# without a terminal call, the dispatcher's bounded retry (streak of 3)
# handles it.  See also tests/hermes_cli/test_kanban_core_functionality.py
# for the dispatcher-side streak tests.


@pytest.mark.parametrize(
    "tool_name,who",
    [
        ("kanban_request_review", "build worker handing off for same-card review"),
        ("kanban_request_changes", "review agent sending the card back"),
        ("kanban_schedule", "worker parking the card on a timed wait"),
    ],
)
def test_no_nudge_after_handoff_tool(clear_kanban_env, tool_name, who):
    """Handoff tools end the worker's turn just like complete/block.

    Both move the card out of ``running``, and the worker is told to call
    them — goals.py's continuation/finalize prompts name
    ``kanban_request_review``; the force-loaded sdlc-review skill names
    ``kanban_request_changes``. Nudging afterwards asks a worker that did
    the right thing to close a card it must not close.
    """
    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_handoff")
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": tool_name, "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "name": tool_name, "tool_call_id": "1", "content": "ok"},
    ]
    assert session_called_kanban_terminal(messages) is True, who
    assert build_kanban_stop_nudge(messages=messages) is None


def test_nudge_still_fires_for_non_terminal_kanban_tool(clear_kanban_env):
    """Widening the set must not swallow the case the guard exists for."""
    clear_kanban_env.setenv("HERMES_KANBAN_TASK", "t_abc")
    messages = [
        {
            "role": "assistant",
            "content": "Let me open the review next.",
            "tool_calls": [
                {
                    "id": "1",
                    "type": "function",
                    "function": {"name": "kanban_comment", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "name": "kanban_comment", "tool_call_id": "1", "content": "ok"},
    ]
    assert session_called_kanban_terminal(messages) is False
    nudge = build_kanban_stop_nudge(messages=messages)
    assert nudge is not None
    # The nudge offers every worker exit, not just close-out; a card that must go
    # through review must never be steered to ``kanban_complete`` alone.
    assert "kanban_request_review" in nudge and "kanban_block" in nudge


# ── Compression pruned the handoff evidence: the board is the authority (#165251) ──

def _worker_board(tmp_path, monkeypatch, *, hand_off: bool) -> str:
    """A temp board with this 'worker's claimed task; ``hand_off`` ends the run
    with ``review_requested`` exactly as ``kanban_request_review`` does."""
    import json as _json
    from pathlib import Path as _Path

    home = tmp_path / "kanban-home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.setattr(_Path, "home", lambda: tmp_path)
    for key in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD",
                "HERMES_KANBAN_RUN_ID", "HERMES_KANBAN_CLAIM_LOCK"):
        monkeypatch.delenv(key, raising=False)

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    with kbc.connect_closing() as conn:
        tid = kb.create_task(conn, title="compression handoff", assignee="builder",
                              workspace_kind="scratch")
        assert kb.claim_task(conn, tid) is not None
        run_id = kb.get_task(conn, tid).current_run_id
        if hand_off:
            ok, reason = kb.request_review(conn, tid, summary="implemented",
                                           expected_run_id=run_id, with_reason=True)
            assert ok, reason
            assert kb.get_task(conn, tid).status == "review"
    monkeypatch.setenv("HERMES_KANBAN_TASK", tid)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    return tid


@pytest.mark.parametrize("handed_off,expect_nudge", [(True, False), (False, True)])
def test_board_run_state_decides_the_nudge(clear_kanban_env, tmp_path, monkeypatch,
                                           handed_off, expect_nudge):
    """The live transcript is not the only handoff evidence: once this run's
    outcome is durably terminal on the board, the guard must not nudge even
    though ``messages`` shows no terminal call — and while the run still owns
    the card, the nudge must keep firing."""
    _worker_board(tmp_path, monkeypatch, hand_off=handed_off)
    nudge = build_kanban_stop_nudge(messages=[])
    assert (nudge is not None) is expect_nudge


def test_compression_pruning_the_handoff_rows_keeps_the_guard_silent(clear_kanban_env,
                                                                    tmp_path, monkeypatch):
    """#165251 end to end: the compressor summarizes away the middle turn that
    carried ``kanban_request_review``; the stop guard must read the board, not
    the pruned transcript, and stay silent about an already-handed-off card."""
    from agent.context_compressor import ContextCompressor

    _worker_board(tmp_path, monkeypatch, hand_off=True)

    messages: list[dict] = [{"role": "system", "content": "sys"}]

    def _fill(tag: str, count: int) -> None:
        for i in range(count):
            messages.append({"role": "user", "content": f"{tag}{i} " + "z" * 900})
            messages.append({"role": "assistant", "content": f"{tag} reply {i} " + "y" * 900})

    _fill("before", 14)
    messages.append({
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "k1", "type": "function",
                        "function": {"name": "kanban_request_review", "arguments": "{}"}}],
    })
    messages.append({"role": "tool", "name": "kanban_request_review",
                     "tool_call_id": "k1", "content": "ok"})
    # 80 rows ≈ 18K tokens after the handoff pair: far beyond the ~8K lean tail
    # budget (0.20 × 40960), so the pair lands in the compressible middle.
    _fill("after", 40)

    compressor = ContextCompressor(
        model="test-model", threshold_percent=0.75, protect_first_n=5, protect_last_n=20,
        quiet_mode=True, config_context_length=40960, provider="test",
    )
    compressor._generate_summary = lambda *a, **k: "Summary of earlier turns."
    compressed = compressor.compress(messages, current_tokens=100_000)

    # The premise: no live row still carries the terminal call (an archive
    # pointer inside the summary text may still name the tool — that is not
    # evidence the guard can read).
    assert session_called_kanban_terminal(compressed) is False
    # The guard's promise: no false protocol-violation nudge for this worker.
    assert build_kanban_stop_nudge(messages=compressed) is None
