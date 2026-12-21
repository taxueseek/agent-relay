"""Regression tests for real-world agent-relay reliability issues.

Covers:
1. MCP stdio server dispatches concurrent `tools/call` requests in parallel
   instead of serializing them on the reader thread.
2. `invoke_peer` timeout/error paths preserve captured stderr, write a valid
   `result.json` with friction, and `cmd_delegate` prints self-evident error
   diagnostics (never a nonexistent `result:` path).
3. Scoped `delegate` without `--session` does not pollute `primary` with an
   unrelated project's session via `scope="all"` global fallback.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import evidence as ev  # noqa: E402
from core import invoke as inv  # noqa: E402
import mcp_server  # noqa: E402
import relay_cli  # noqa: E402


def _frame_ndjson(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def test_mcp_stdio_runs_concurrent_tool_calls_in_parallel(monkeypatch):
    """Two overlapping tools/call requests must overlap in time, not run serially."""
    active = 0
    max_active = 0
    barrier = threading.Barrier(2, timeout=2.0)
    lock = threading.Lock()

    def slow_execute_tool(name: str, arguments: dict | None = None):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        try:
            # Both workers must reach this barrier simultaneously; if serialized,
            # the first call will hit BrokenBarrierError after 2s!
            barrier.wait()
            time.sleep(0.05)
            return mcp_server._ok({"echo": (arguments or {}).get("tag")})
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(mcp_server, "execute_tool", slow_execute_tool)

    req1 = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "relay_peers", "arguments": {"tag": "a"}}}
    req2 = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "relay_peers", "arguments": {"tag": "b"}}}
    fake_stdin = io.BytesIO(_frame_ndjson(req1) + _frame_ndjson(req2))
    fake_stdout = io.BytesIO()

    class _StreamWrap:
        def __init__(self, buf: io.BytesIO):
            self.buffer = buf

    monkeypatch.setattr(sys, "stdin", _StreamWrap(fake_stdin))
    monkeypatch.setattr(sys, "stdout", _StreamWrap(fake_stdout))

    t0 = time.monotonic()
    mcp_server.run_stdio()
    elapsed = time.monotonic() - t0

    assert max_active == 2, f"Expected 2 concurrent tool calls, saw max_active={max_active}"
    assert elapsed < 1.5, f"Concurrent calls took too long ({elapsed:.2f}s)"

    lines = [ln for ln in fake_stdout.getvalue().decode("utf-8").splitlines() if ln.strip()]
    assert len(lines) == 2
    by_id = {json.loads(ln)["id"]: json.loads(ln) for ln in lines}
    assert set(by_id.keys()) == {1, 2}
    assert json.loads(by_id[1]["result"]["content"][0]["text"])["echo"] == "a"
    assert json.loads(by_id[2]["result"]["content"][0]["text"])["echo"] == "b"


def test_timeout_preserves_stderr_and_writes_result_json(tmp_path):
    """On TimeoutExpired, invoke_peer must keep stderr and always write result.json."""
    pkt_dir = tmp_path / "pkt"
    pkt_dir.mkdir()
    pkt = {
        "id": "timeout-pkt",
        "goal": "write out.txt VERIFY: test -s out.txt",
        "verify_cmd": "test -s out.txt",
        "cwd": str(tmp_path),
    }
    (pkt_dir / "packet.json").write_text(json.dumps(pkt), encoding="utf-8")
    (pkt_dir / "HANDOFF.md").write_text("# Handoff\nwrite out.txt\n", encoding="utf-8")

    exc = subprocess.TimeoutExpired(
        cmd=["dim", "exec", "hi"],
        timeout=5,
        output="partial stdout line\n",
        stderr="AI_APICallError: upstream slow\n",
    )

    with (
        mock.patch("core.invoke.resolve_binary", return_value="/usr/local/bin/dim"),
        mock.patch("core.invoke._run_subprocess_with_retry", side_effect=exc),
    ):
        res = inv.invoke_peer("dim", pkt, pkt_dir, cwd=tmp_path, timeout=5, wait=True)

    assert res.ok is False
    assert res.exit_code == 124
    # Captured stderr must not be discarded
    stderr_text = Path(res.stderr_path).read_text(encoding="utf-8")
    assert "AI_APICallError: upstream slow" in stderr_text
    assert "timeout after 5s" in stderr_text

    # result.json must exist at packet root and carry structured failure/friction
    rj_path = pkt_dir / "result.json"
    assert rj_path.is_file(), "result.json must be written on timeout"
    rj = json.loads(rj_path.read_text(encoding="utf-8"))
    assert rj["exit_code"] == 124
    assert rj["peer"] == "dim"
    assert any("timeout after 5s" in f for f in rj["friction"])
    assert rj["verify"]["result"] == "fail"
    assert rj["verify"]["exit_code"] == 124


def test_resolve_session_respects_allow_global_fallback_false(tmp_path, monkeypatch):
    """When allow_global_fallback=False, missing project session must NOT pull unrelated global sessions."""
    calls: list[dict] = []

    def fake_list_sessions(peer, limit=5, cwd=None, scope="project", prefer_native=True):
        calls.append({"peer": peer, "scope": scope, "cwd": cwd})
        if scope == "all":
            return [{"path": "/unrelated/other-project/session.jsonl", "agent": "claude", "id": "other-1"}]
        return []

    monkeypatch.setattr(ev, "list_sessions", fake_list_sessions)

    # Default behavior still allows global fallback for pack/resume compatibility
    found_default = ev.resolve_session(peer="auto", cwd=tmp_path)
    assert found_default["path"] == "/unrelated/other-project/session.jsonl"

    # Scoped mode refuses cross-project leakage
    calls.clear()
    with pytest.raises(FileNotFoundError):
        ev.resolve_session(peer="auto", cwd=tmp_path, allow_global_fallback=False)
    assert all(c["scope"] != "all" for c in calls)


def test_cmd_delegate_isolated_cwd_skips_unrelated_primary_and_surfaces_error(tmp_path, monkeypatch, capsys):
    """cmd_delegate in an isolated cwd must not leak unrelated primary files, and must surface timeout error."""
    isolated = tmp_path / "isolated_run"
    isolated.mkdir()

    # Force resolve_session to fail when allow_global_fallback=False (simulating no session for isolated cwd)
    seen_kwargs: dict = {}

    def fake_resolve_session(*, session=None, peer="auto", cwd=None, allow_global_fallback=True):
        seen_kwargs["allow_global_fallback"] = allow_global_fallback
        if not allow_global_fallback:
            raise FileNotFoundError("no project session")
        return {"path": "/unrelated/plugin-fast-adapt/s.jsonl", "peer": "claude", "id": "leak"}

    monkeypatch.setattr(relay_cli, "discover_sd_root", lambda: Path("/fake/sd"))
    monkeypatch.setattr(relay_cli, "resolve_session", fake_resolve_session)
    monkeypatch.setattr(relay_cli, "resolve_binary", lambda peer, force_zcode=False: "/usr/local/bin/dim")
    monkeypatch.setattr(relay_cli, "RELAY_HOME", tmp_path / "relay_home")
    monkeypatch.setattr(
        relay_cli,
        "packet_dir",
        lambda slug, pid: (tmp_path / "relay_home" / slug / pid),
    )

    def fake_timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(
            cmd=["dim", "exec"],
            timeout=3,
            output="",
            stderr="upstream 504 gateway timeout\n",
        )

    monkeypatch.setattr(inv, "_run_subprocess_with_retry", fake_timeout_run)

    ns = relay_cli.build_parser().parse_args(
        ["delegate", "--to", "dim", "--cwd", str(isolated), "--timeout", "3", "--task", "Create a.txt VERIFY: test -s a.txt"]
    )
    rc = relay_cli.cmd_delegate(ns)
    out = capsys.readouterr().out

    assert rc == 124
    assert seen_kwargs.get("allow_global_fallback") is False
    assert "DELEGATE_FAIL peer=dim" in out
    assert "error:" in out and "timeout after 3s" in out

    # Check printed result: path exists and packet has no leaked primary files
    result_line = [ln for ln in out.splitlines() if ln.startswith("result:")][0]
    result_path = Path(result_line.split("result:", 1)[1].strip())
    assert result_path.is_file(), f"Printed result path does not exist: {result_path}"
    pkt = json.loads((result_path.parent / "packet.json").read_text(encoding="utf-8"))
    assert pkt["files"]["primary"] == []


def test_kimi_session_in_project_does_not_partial_word_match():
    """Isolated dir 'run_longcat' must NOT match unrelated Kimi dir 'wd_longcat-harness-bench-14397_...'."""
    from core.session_discover import session_in_project

    unrelated = "/home/tester/.kimi-code/sessions/wd_longcat-harness-bench-14397_3ef8d3774bf9/session_abc/agents/main/wire.jsonl"
    assert session_in_project(unrelated, "kimi_code", Path("/tmp/live_verify/run_longcat")) is False

    # Genuine project dir match still works
    matching = "/home/tester/.kimi-code/sessions/wd_agent-relay_3ef8d3774bf9/session_abc/agents/main/wire.jsonl"
    assert session_in_project(matching, "kimi_code", Path("/workspace/agent-relay")) is True


def test_zcode_list_sessions_respects_project_scope(tmp_path, monkeypatch):
    """list_sessions('zcode', scope='project') must NOT return unrelated global zcode DB sessions."""
    isolated = tmp_path / "run_muse"
    isolated.mkdir()

    class _FakeEcho:
        @staticmethod
        def zcode_db_list_sessions(limit=5, keyword=""):
            return [
                {
                    "id": "sess_other",
                    "path": "zcode://sess_other",
                    "agent": "zcode",
                    "cwd": "/workspace/other-project",
                }
            ]

    monkeypatch.setattr(ev, "discover_sd_root", lambda: Path("/fake/sd"))
    monkeypatch.setattr(ev, "_ensure_echolib", lambda: (_FakeEcho, Path("/fake/sd")))
    monkeypatch.setattr(ev, "load_sd_recall_module", lambda: None)
    monkeypatch.setattr(ev, "run_sd_recall", lambda *a, **kw: (1, "", ""))

    scoped = ev.list_sessions("zcode", limit=5, scope="project", cwd=isolated, prefer_native=False)
    assert scoped == []

    # Under scope='all', global sessions remain discoverable
    all_rows = ev.list_sessions("zcode", limit=5, scope="all", cwd=isolated, prefer_native=False)
    assert len(all_rows) == 1 and all_rows[0]["id"] == "sess_other"

