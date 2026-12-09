"""Tests for agent-relay MCP server and bin/agent-relay.js entry."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import mcp_server  # noqa: E402


class TestAgentRelayMcp(unittest.TestCase):
    def test_initialize_and_tools_list(self):
        init = mcp_server.handle_rpc("initialize", {})
        self.assertEqual(init["serverInfo"]["name"], "agent-relay")
        self.assertEqual(init["serverInfo"]["version"], mcp_server.VERSION)

        listed = mcp_server.handle_rpc("tools/list", {})
        names = [t["name"] for t in listed["tools"]]
        self.assertEqual(
            names,
            [
                "relay_envs",
                "relay_peers",
                "relay_goal_lint",
                "relay_plan",
                "relay_pack",
                "relay_resume",
                "relay_job_status",
                "relay_delegate",
            ],
        )

    def test_goal_lint_and_plan(self):
        lint = mcp_server.execute_tool(
            "relay_goal_lint",
            {"goal": "Fix auth timeout VERIFY: pytest -q tests/test_auth.py", "to_peer": "claude"},
        )
        self.assertFalse(lint["isError"])
        data = json.loads(lint["content"][0]["text"])
        self.assertEqual(data["grade"], "ready")

        plan = mcp_server.execute_tool(
            "relay_plan",
            {"task": "Review src/auth.py", "to_peer": "codex", "action": "delegate"},
        )
        self.assertFalse(plan["isError"])

    def test_envs_with_temp_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = mcp_server.execute_tool("relay_envs", {"cwd": tmp})
            self.assertFalse(res["isError"])
            payload = json.loads(res["content"][0]["text"])
            self.assertIn("envs", payload)
            self.assertIn("workspace", payload)

    def test_unknown_tool_returns_error(self):
        res = mcp_server.execute_tool("unknown_tool", {})
        self.assertTrue(res["isError"])

    def test_node_cli_version_and_help(self):
        node = shutil.which("node")
        if not node:
            return
        ver = subprocess.run(
            [node, str(REPO_ROOT / "bin" / "agent-relay.js"), "--version"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(ver.stdout.strip(), mcp_server.VERSION)

        hlp = subprocess.run(
            [node, str(REPO_ROOT / "bin" / "agent-relay.js"), "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("agent-relay", hlp.stdout)
        self.assertIn("MCP stdio server", hlp.stdout)


if __name__ == "__main__":
    unittest.main()
