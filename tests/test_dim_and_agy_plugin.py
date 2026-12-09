import json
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
