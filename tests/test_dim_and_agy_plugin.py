import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import invoke as inv  # noqa: E402
import mcp_server  # noqa: E402


def test_split_dim_model_valid_and_invalid():
    assert inv.split_dim_model("openrouter/meta/muse-ember-1.1:free") == (
        "openrouter",
        "meta/muse-ember-1.1:free",
    )
    assert inv.split_dim_model("openrouter/deepseek/deepseek-v4.1-flash") == (
        "openrouter",
        "deepseek/deepseek-v4.1-flash",
    )
    for bad in ("", "no-slash", "/model", "provider/"):
        with pytest.raises(ValueError):
            inv.split_dim_model(bad)


def test_dim_retry_on_sqlite_lock_only():
    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            return subprocess.CompletedProcess(cmd, 1, "", "Error: database is locked")
        return subprocess.CompletedProcess(cmd, 0, "OK", "")

    with mock.patch("core.invoke.subprocess.run", side_effect=fake_run), mock.patch("core.invoke.time.sleep") as msleep:
        proc = inv._run_subprocess_with_retry("dim", ["dim", "exec", "hi"], cwd="/tmp", timeout=10, env={})
    assert proc.returncode == 0
    assert proc.stdout == "OK"
    assert calls["n"] == 3
    assert msleep.call_count == 2

    # Non-lock errors must not retry
    calls["n"] = 0

    def fake_other_err(cmd, **kwargs):
        calls["n"] += 1
        return subprocess.CompletedProcess(cmd, 1, "", "Error: invalid api key")

    with mock.patch("core.invoke.subprocess.run", side_effect=fake_other_err), mock.patch("core.invoke.time.sleep") as msleep:
        proc = inv._run_subprocess_with_retry("dim", ["dim", "exec", "hi"], cwd="/tmp", timeout=10, env={})
    assert proc.returncode == 1
    assert calls["n"] == 1
    assert msleep.call_count == 0


def test_dim_and_codex_dry_run_commands(tmp_path, monkeypatch):
    pkt_dir = tmp_path / "pkt"
    pkt_dir.mkdir()
    pkt = {
        "id": "test-pkt",
        "goal": "say hi",
        "cwd": str(tmp_path),
    }
    (pkt_dir / "packet.json").write_text(json.dumps(pkt), encoding="utf-8")
    (pkt_dir / "HANDOFF.md").write_text("# Handoff\nsay hi\n", encoding="utf-8")

    monkeypatch.setenv("AGENT_RELAY_DIM_MODEL", "openrouter/meta/muse-ember-1.1:free")
    with mock.patch("core.invoke.resolve_binary", return_value="/usr/local/bin/dim"):
        res = inv.invoke_peer("dim", pkt, pkt_dir, cwd=tmp_path, dry_run=True, wait=True)
    assert res.ok is True
    assert res.cmd[:6] == [
        "/usr/local/bin/dim",
        "exec",
        "--provider",
        "openrouter",
        "--model",
        "meta/muse-ember-1.1:free",
    ]

    with mock.patch("core.invoke.resolve_binary", return_value="/usr/local/bin/codex"):
        res2 = inv.invoke_peer("codex", pkt, pkt_dir, cwd=tmp_path, dry_run=True, wait=True)
    assert res2.ok is True
    assert res2.cmd[:6] == [
        "/usr/local/bin/codex",
        "exec",
        "-C",
        str(tmp_path),
        "--skip-git-repo-check",
        "-s",
    ]

    monkeypatch.setenv("AGENT_RELAY_DOUBAO_MODEL", "person-step-5")
    monkeypatch.setenv("AGENT_RELAY_DOUBAO_EFFORT", "high")
    with mock.patch("core.invoke.resolve_binary", return_value="/usr/local/bin/doubao"):
        res3 = inv.invoke_peer("doubao", pkt, pkt_dir, cwd=tmp_path, dry_run=True, wait=True)
    assert res3.ok is True
    assert res3.cmd[:12] == [
        "/usr/local/bin/doubao",
        "-C",
        str(tmp_path),
        "--model",
        "person-step-5",
        "--effort",
        "high",
        "--permission-mode",
        "always_allow",
        "--output-format",
        "stream-json",
        "-p",
    ]


def test_agy_plugin_layout_and_mcp_delegate_schema():
    plugin_json = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["name"] == "agent-relay"

    mcp_cfg = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
    assert "agent-relay" in mcp_cfg["mcpServers"]

    assert (REPO_ROOT / "rules" / "AGENTS.md").is_file()
    skill_link = REPO_ROOT / "skills" / "agent-relay" / "SKILL.md"
    assert skill_link.is_file()
    assert "agent-relay" in skill_link.read_text(encoding="utf-8")

    tool_names = {t["name"] for t in mcp_server.TOOLS}
    assert "relay_delegate" in tool_names
    res = mcp_server.execute_tool("relay_delegate", {"to_peer": "", "task": ""})
    assert res["isError"] is True


def test_elite_model_presets_and_alias_resolution():
    from core import peers as peers_mod

    free_rows = peers_mod.list_model_presets(tier="free")
    primary_rows = peers_mod.list_model_presets(tier="primary")
    assert {r["alias"] for r in free_rows} >= {"1.1", "hy4-free", "nemotron-550b", "flint-free"}
    assert {r["alias"] for r in primary_rows} >= {"step-5", "qwen4-max", "m4", "glm-5.4", "grok-4.7"}

    assert peers_mod.resolve_model_alias("1.1") == ("dim", "openrouter/meta/muse-ember-1.1:free", "high")
    assert peers_mod.resolve_model_alias("hy4flash-free") == ("dim", "magpie/auto/hy4flash-free", "")
    assert peers_mod.resolve_model_alias("step-5") == ("doubao", "person-step-5", "high")
    assert peers_mod.resolve_model_alias("qwen4-max", peer="auto") == ("doubao", "person-qwen4-max", "high")
    assert peers_mod.resolve_model_alias("grok-4.7") == ("grok", "grok-4.7", "medium")
    # Unknown full model id passes through untouched
    assert peers_mod.resolve_model_alias("openrouter/custom/model", peer="dim") == ("dim", "openrouter/custom/model", "")

    # CLI models --json & MCP relay_delegate auto-routing dry-run
    out = subprocess.check_output(
        [sys.executable, str(SCRIPTS_DIR / "relay_cli.py"), "models", "--tier", "free", "--json"],
        text=True,
    )
    data = json.loads(out)
    assert len(data["models"]) == 5
    assert any(m["alias"] == "gemini-web" and m["peer"] == "gemlatch" for m in data["models"])

    dry = mcp_server.execute_tool(
        "relay_delegate",
        {"to_peer": "auto", "model": "hy4-free", "task": "ping", "dry_run": True},
    )
    assert dry["isError"] is False
    payload = json.loads(dry["content"][0]["text"])
    assert payload["peer"] == "dim"
    assert payload["model"] == "magpie/auto/hy4flash-free"
    assert "magpie" in payload["output"] and "auto/hy4flash-free" in payload["output"]

    dry_grok = mcp_server.execute_tool(
        "relay_delegate",
        {"to_peer": "auto", "model": "grok-4.7", "mode": "review", "task": "审查 peers.py", "dry_run": True},
    )
    assert dry_grok["isError"] is False
    grok_payload = json.loads(dry_grok["content"][0]["text"])
    assert grok_payload["peer"] == "grok"
    assert grok_payload["model"] == "grok-4.7"
    assert "--model grok-4.7" in grok_payload["output"]
    assert "--reasoning-effort medium" in grok_payload["output"]
    assert "--no-memory" in grok_payload["output"]
    assert "--no-subagents" in grok_payload["output"]
    assert "--output-format json" in grok_payload["output"]
    assert "--verbatim" in grok_payload["output"]
    assert "--no-auto-update" in grok_payload["output"]
    assert "--no-plan" in grok_payload["output"]
    assert "--system-prompt-file" not in grok_payload["output"]
    assert "--disallowed-tools" not in grok_payload["output"]
    assert "--add-dir" not in grok_payload["output"]


def test_grok_lean_env_and_stdout_unwrap():
    text, sid = inv.unwrap_grok_stdout(
        '{"type":"result","result":"{\\"done\\":[\\"ok\\"]}","sessionId":"sess-1","text":"{\\"done\\":[\\"ok\\"]}"}'
    )
    assert sid == "sess-1"
    assert "done" in text
    assert inv.unwrap_grok_stdout("plain answer") == ("plain answer", "")

    env = inv.grok_lean_env({"PATH": "/usr/bin"})
    assert env["GROK_CURSOR_MCPS_ENABLED"] == "false"
    assert env["GROK_DISABLE_AUTOUPDATER"] == "1"
    overlay = json.loads(env["GROK_CONFIG"])
    assert overlay["features"]["codebase_indexing"] is False
    assert overlay["features"]["image_gen"] is False

    kept = inv.grok_lean_env({"AGENT_RELAY_GROK_FULL": "1", "PATH": "/usr/bin"})
    assert "GROK_CONFIG" not in kept

    indexed = inv.grok_lean_env({"AGENT_RELAY_GROK_INDEX": "1"})
    assert "codebase_indexing" not in json.loads(indexed["GROK_CONFIG"])["features"]

    assert inv.grok_cold_lean({}) is False
    assert inv.grok_cold_lean({"AGENT_RELAY_GROK_LEAN": "1"}) is True
    assert inv.grok_cold_lean({"AGENT_RELAY_GROK_LEAN": "1", "AGENT_RELAY_GROK_FULL": "1"}) is False
    child = inv.peer_subprocess_env("grok", Path("/tmp"), lean=True)
    if "GROK_CONFIG" not in os.environ:
        assert "GROK_CONFIG" not in child


def test_grok_cold_lean_opt_in_flags():
    env = os.environ.copy()
    env["AGENT_RELAY_GROK_LEAN"] = "1"
    out = subprocess.check_output(
        [
            sys.executable,
            str(SCRIPTS_DIR / "relay_cli.py"),
            "delegate",
            "--to",
            "grok",
            "--model",
            "grok-4.7",
            "--task",
            "ping",
            "--dry-run",
        ],
        text=True,
        env=env,
    )
    assert "--system-prompt-file" in out
    assert "--disallowed-tools" in out
    assert "image_gen" in out
    assert "GenerateVideo" not in out


def test_complexity_route_prefers_grok_for_review_and_debug():
    from core import result_protocol

    present = {"claude": True, "grok": True, "kimi_code": True, "mimo": True}

    r_review = result_protocol.complexity_route("帮我 review 一下 invoke.py 的边界条件", present)
    assert r_review["recommended_peer"] == "grok"
    assert r_review["complexity"] == "review_debug"

    r_debug = result_protocol.complexity_route("排查这个偶发报错的根因", present)
    assert r_debug["recommended_peer"] == "grok"
    assert r_debug["complexity"] == "review_debug"

    r_arch = result_protocol.complexity_route("重型多文件架构迁移设计", present)
    assert r_arch["recommended_peer"] == "claude"
    assert r_arch["complexity"] == "hard"

    # Respect False / {"present": False} in present map (caught by Grok Build review)
    r_offline = result_protocol.complexity_route("review 代码", {"grok": False, "claude": {"present": True}})
    assert r_offline["recommended_peer"] == "claude"
    r_dict_offline = result_protocol.complexity_route("review 代码", {"grok": {"present": False}, "kimi_code": True})
    assert r_dict_offline["recommended_peer"] == "kimi_code"


def test_suggest_to_peer_and_resolve_model_alias_edge_cases(monkeypatch):
    from core import peers as peers_mod

    def mk(pid: str, *, delegate: bool = True):
        return peers_mod.PeerStatus(
            id=pid,
            present=True,
            evidence=True,
            resume=True,
            pack=True,
            delegate=delegate,
            primary=pid in ("claude", "grok", "kimi_code"),
            markers_found=[],
            binaries_found=[f"/usr/bin/{pid}"] if delegate else [],
        )

    # 1) trivial task from kimi_code stays trivial-tier (mimo), not upgraded to claude
    monkeypatch.setattr(peers_mod, "probe_all", lambda: [mk("claude"), mk("kimi_code"), mk("mimo")])
    r1 = peers_mod.suggest_to_peer("改 typo 两行", from_peer="kimi_code")
    assert r1["recommended_peer"] == "mimo"
    assert r1["complexity"] == "trivial"

    # 2) fallback prefers delegatable dim over pack-only zcode and never returns from_peer
    monkeypatch.setattr(peers_mod, "probe_all", lambda: [mk("claude"), mk("zcode", delegate=False), mk("dim")])
    r2 = peers_mod.suggest_to_peer("普通任务", from_peer="claude")
    assert r2["recommended_peer"] == "dim"

    # 3) only when from_peer is truly the sole peer does it return itself
    monkeypatch.setattr(peers_mod, "probe_all", lambda: [mk("grok")])
    r3 = peers_mod.suggest_to_peer("review 代码", from_peer="grok")
    assert r3["recommended_peer"] == "grok"
    assert r3["reason"] == "仅检测到该 peer"

    # 4) resolve_model_alias normalizes peer case and prevents cross-peer model/effort bleed
    assert peers_mod.resolve_model_alias("grok-4.7", peer="AUTO") == ("grok", "grok-4.7", "medium")
    assert peers_mod.resolve_model_alias("grok-4.7", peer="Grok") == ("grok", "grok-4.7", "medium")
    assert peers_mod.resolve_model_alias("grok-4.7", peer="doubao") == ("doubao", "grok-4.7", "")


def test_gemlatch_dry_run_command_and_alias(tmp_path, monkeypatch):
    from core import peers as peers_mod

    assert "gemlatch" in peers_mod.KNOWN_PEERS
    assert peers_mod.resolve_model_alias("gemini-web", peer="auto") == ("gemlatch", "Pro,Thinking", "")
    assert peers_mod.resolve_model_alias("gemini-web", peer="grok") == ("grok", "gemini-web", "")

    pkt_dir = tmp_path / "pkt"
    pkt_dir.mkdir()
    pkt = {"id": "gl-pkt", "goal": "audit module", "cwd": str(tmp_path)}
    (pkt_dir / "packet.json").write_text(json.dumps(pkt), encoding="utf-8")
    (pkt_dir / "HANDOFF.md").write_text("# Handoff\naudit module\n", encoding="utf-8")

    monkeypatch.setenv("AGENT_RELAY_GEMLATCH_MENTION", "my-mcp")
    monkeypatch.setenv("AGENT_RELAY_GEMLATCH_MODEL", "Pro,Thinking")
    monkeypatch.setenv("AGENT_RELAY_GEMLATCH_UI_MODE", "task")
    with mock.patch("core.invoke.resolve_binary", return_value="/usr/local/bin/gemlatch"):
        res = inv.invoke_peer("gemlatch", pkt, pkt_dir, cwd=tmp_path, dry_run=True, wait=True)
    assert res.ok is True
    assert res.cmd[0:3] == ["/usr/local/bin/gemlatch", "delegate", "--task-file"]
    assert "--workspace" in res.cmd and str(tmp_path) in res.cmd
    assert "--mention" in res.cmd and "my-mcp" in res.cmd
    assert "--new-chat" in res.cmd
    assert "--format" in res.cmd and "json" in res.cmd
    assert "--web-model" in res.cmd and "Pro,Thinking" in res.cmd
    assert "--ui-mode" in res.cmd and "task" in res.cmd


def test_unwrap_gemlatch_stdout_success_and_error_codes():
    ok_raw = json.dumps({
        "status": "completed",
        "task_id": "t-42",
        "summary": "Fixed parser edge case",
        "changed_files": ["src/parser.rs"],
    })
    text, tid = inv.unwrap_gemlatch_stdout(ok_raw, exit_code=0)
    assert tid == "t-42"
    data = json.loads(text)
    assert data["done"] == ["Fixed parser edge case"]
    assert data["files"] == ["src/parser.rs"]
    assert data["friction"] == []
    assert data["verify"] == "pass"

    rl_raw = json.dumps({
        "status": "rate_limited",
        "task_id": "t-43",
        "retry_after_sec": 120,
        "error": "Pro quota exhausted",
    })
    text2, tid2 = inv.unwrap_gemlatch_stdout(rl_raw, exit_code=15)
    assert tid2 == "t-43"
    data2 = json.loads(text2)
    assert data2["verify"] == "fail"
    assert len(data2["friction"]) == 1
    assert "rate_limited" in data2["friction"][0]
    assert "retry_after_sec=120" in data2["friction"][0]
    assert "Pro quota exhausted" in data2["friction"][0]

    # Non-JSON exit=4 (needs_human) must still emit structured friction
    text3, tid3 = inv.unwrap_gemlatch_stdout("CAPTCHA required", exit_code=4)
    assert tid3 == ""
    data3 = json.loads(text3)
    assert data3["friction"] and "needs_human" in data3["friction"][0]
    assert data3["verify"] == "unknown"


def test_mcp_delegate_passes_gemlatch_model_env(monkeypatch):
    captured = {}

    def fake_run_cli(cmd, cwd=None, timeout=180, extra_env=None):
        captured["cmd"] = cmd
        captured["extra_env"] = extra_env or {}
        return 0, "DRY_RUN: gemlatch delegate ...", ""

    monkeypatch.setattr(mcp_server, "_run_cli", fake_run_cli)
    res = mcp_server.execute_tool(
        "relay_delegate",
        {"task": "check repo", "model": "gemini-web", "dry_run": True},
    )
    assert res.get("isError") is not True
    assert captured["cmd"][:4] == ["delegate", "--to", "gemlatch", "--task"]
    assert captured["extra_env"].get("AGENT_RELAY_GEMLATCH_MODEL") == "Pro,Thinking"
