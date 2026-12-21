#!/usr/bin/env python3
"""mcp_server.py — Zero-dependency MCP stdio & CLI-call server for agent-relay.

Usage:
  python3 scripts/mcp_server.py                    # Start MCP stdio server
  python3 scripts/mcp_server.py --call <tool> '{}' # Single-shot tool execution
  python3 scripts/mcp_server.py --test             # Offline smoke test
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.env_map import map_workspace, scan_environments  # noqa: E402
from core.goal_lint import lint_goal  # noqa: E402
from core.patterns import suggest_patterns  # noqa: E402
from core.peers import list_model_presets, probe_all, resolve_model_alias, suggest_to_peer  # noqa: E402
from core.plan import plan_action  # noqa: E402

VERSION = "0.2.0"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "relay_envs",
        "description": "Scan local AI coding agent installations (Claude Code, Codex, Grok, Kimi, ZCode, etc.) and map a workspace path to each agent's storage directories.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Optional project directory to map across agents"},
            },
        },
    },
    {
        "name": "relay_peers",
        "description": "Probe which peer CLIs are ready on this machine for pack/resume and delegate/invoke.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Optional task description to also get a recommended peer"},
            },
        },
    },
    {
        "name": "relay_goal_lint",
        "description": "Harden a rough task description into a falsifiable handoff contract with a VERIFY command.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Task goal or prompt to lint"},
                "verify_cmd": {"type": "string", "description": "Optional explicit shell verification command"},
                "mode": {"type": "string", "enum": ["continue", "review", "implement", "fix"], "description": "Execution mode"},
                "to_peer": {"type": "string", "description": "Target peer name (claude, grok, kimi_code, codex, mimo)"},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "relay_plan",
        "description": "Zero-token dry-run router: inspect target peer, contract readiness, and risks before spending tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Task description"},
                "to_peer": {"type": "string", "description": "Target peer"},
                "from_peer": {"type": "string", "description": "Source peer or 'auto'"},
                "action": {"type": "string", "enum": ["delegate", "pack", "handoff", "bridge"], "description": "Planned relay action"},
                "mode": {"type": "string", "enum": ["continue", "review", "implement", "fix"], "description": "Task mode"},
                "verify_cmd": {"type": "string", "description": "Verification command"},
                "cwd": {"type": "string", "description": "Project directory"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "relay_pack",
        "description": "Pack current session context, touched files, git state, and goal into a compact packet.json + HANDOFF.md.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Handoff goal (optionally including VERIFY:)"},
                "from_peer": {"type": "string", "description": "Source peer or 'auto'"},
                "to_peer": {"type": "string", "description": "Target peer"},
                "budget": {"type": "string", "enum": ["short", "medium"], "description": "Packet context budget"},
                "verify_cmd": {"type": "string", "description": "Shell verification command"},
                "lint_goal": {"type": "boolean", "description": "Run goal-lint before packing"},
                "cwd": {"type": "string", "description": "Project directory"},
            },
        },
    },
    {
        "name": "relay_resume",
        "description": "Load a handoff packet ('latest' or packet_id) and return its resume inject block with file/git staleness checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "packet_id": {"type": "string", "description": "Packet ID or 'latest'"},
                "cwd": {"type": "string", "description": "Project directory"},
            },
        },
    },
    {
        "name": "relay_job_status",
        "description": "Inspect the status and verification result of an async handoff or delegate job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "packet_id": {"type": "string", "description": "Packet ID or 'latest'"},
                "cwd": {"type": "string", "description": "Project directory"},
            },
        },
    },
    {
        "name": "relay_delegate",
        "description": "Delegate a scoped task to another CLI agent peer (dim, doubao, claude, codex, grok, kimi_code, mimo) with optional VERIFY command.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "to_peer": {
                    "type": "string",
                    "description": "Target peer: auto, dim, doubao, claude, codex, grok, kimi_code, or mimo (use 'auto' with a preset model alias)",
                },
                "task": {"type": "string", "description": "Concrete task description (may include VERIFY: ...)"},
                "mode": {
                    "type": "string",
                    "enum": ["implement", "review", "fix"],
                    "description": "Delegation mode (default: implement)",
                },
                "model": {
                    "type": "string",
                    "description": "Model preset alias (free: 1.1, hy4-free, nemotron-550b, flint-free; primary: step-5, qwen4-max, m4, glm-5.4, kimi-3.1-fast, v4.1-fast, v4.1-flash, mimo-2.6-pro, grok-4.7) or full model id",
                },
                "effort": {
                    "type": "string",
                    "description": "Optional reasoning effort for peers that support it (doubao: low|medium|high|xhigh|max, default high)",
                },
                "cwd": {"type": "string", "description": "Working directory for the delegated task"},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default: 180)"},
                "verify_retries": {"type": "integer", "description": "Bounded retries on verify_cmd failure (0-2, default: 0)"},
                "dry_run": {"type": "boolean", "description": "Print command without invoking peer"},
            },
            "required": ["to_peer", "task"],
        },
    },
]

_TOOL_NAMES = {t["name"] for t in TOOLS}
_response_format = "content-length"
_stdout_lock = threading.Lock()


def _mcp_max_workers() -> int:
    raw = os.environ.get("AGENT_RELAY_MCP_MAX_WORKERS", "").strip()
    try:
        return max(1, int(raw)) if raw else 8
    except ValueError:
        return 8


def _ok(payload: Any) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _err(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps({"error": message}, ensure_ascii=False)}], "isError": True}


def _run_cli(
    args: list[str],
    cwd: str | None = None,
    timeout: int = 90,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "relay_cli.py"), *args],
        cwd=cwd or str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def execute_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    if name not in _TOOL_NAMES:
        return _err(f"Unknown tool: {name}")

    try:
        if name == "relay_envs":
            cwd = Path(args["cwd"]).resolve() if args.get("cwd") else Path.cwd()
            return _ok({
                "envs": [e.to_dict() for e in scan_environments()],
                "workspace": map_workspace(cwd),
            })

        if name == "relay_peers":
            rows = probe_all(include_optional=True)
            peers = [
                {
                    "id": r.id,
                    "present": r.present,
                    "evidence": r.evidence,
                    "pack": r.pack,
                    "delegate": r.delegate,
                    "primary": r.primary,
                    "notes": r.notes,
                }
                for r in rows
            ]
            out: dict[str, Any] = {"peers": peers, "model_presets": list_model_presets()}
            task = str(args.get("task") or "").strip()
            if task:
                out["suggested_peer"] = suggest_to_peer(task)
                out["patterns"] = suggest_patterns(task)
            return _ok(out)

        if name == "relay_goal_lint":
            goal = str(args.get("goal") or "").strip()
            if not goal:
                return _err("'goal' is required")
            contract = lint_goal(
                goal,
                verify_cmd=str(args.get("verify_cmd") or ""),
                mode=str(args.get("mode") or ""),
                peer=str(args.get("to_peer") or ""),
            )
            return _ok(contract)

        if name == "relay_plan":
            task = str(args.get("task") or "").strip()
            if not task:
                return _err("'task' is required")
            cwd = Path(args["cwd"]).resolve() if args.get("cwd") else Path.cwd()
            plan = plan_action(
                task=task,
                to_peer=str(args.get("to_peer") or ""),
                from_peer=str(args.get("from_peer") or "auto"),
                mode=str(args.get("mode") or ""),
                verify_cmd=str(args.get("verify_cmd") or ""),
                action=str(args.get("action") or "delegate"),
                cwd=cwd,
            )
            return _ok(plan)

        if name == "relay_pack":
            cmd = ["pack", "--from", str(args.get("from_peer") or "auto"), "--budget", str(args.get("budget") or "short")]
            if args.get("to_peer"):
                cmd.extend(["--to", str(args["to_peer"])])
            if args.get("goal"):
                cmd.extend(["--goal", str(args["goal"])])
            if args.get("verify_cmd"):
                cmd.extend(["--verify-cmd", str(args["verify_cmd"])])
            if args.get("lint_goal"):
                cmd.append("--lint-goal")
            if args.get("cwd"):
                cmd.extend(["--cwd", str(args["cwd"])])
            rc, out, err = _run_cli(cmd, cwd=args.get("cwd"))
            if rc != 0:
                return _err(err or out or f"relay_cli pack exited {rc}")
            return _ok({"status": "packed", "output": out})

        if name == "relay_resume":
            cmd = ["resume", str(args.get("packet_id") or "latest")]
            if args.get("cwd"):
                cmd.extend(["--cwd", str(args["cwd"])])
            rc, out, err = _run_cli(cmd, cwd=args.get("cwd"))
            if rc != 0:
                return _err(err or out or f"relay_cli resume exited {rc}")
            return _ok(out)

        if name == "relay_job_status":
            cmd = ["job-status", "--packet", str(args.get("packet_id") or "latest"), "--json"]
            if args.get("cwd"):
                cmd.extend(["--cwd", str(args["cwd"])])
            rc, out, err = _run_cli(cmd, cwd=args.get("cwd"))
            if rc != 0 and not out:
                return _err(err or f"relay_cli job-status exited {rc}")
            try:
                return _ok(json.loads(out.splitlines()[0] if not out.startswith("{") else out))
            except Exception:
                return _ok({"raw": out})

        if name == "relay_delegate":
            to_peer = str(args.get("to_peer") or "auto").strip()
            task = str(args.get("task") or "").strip()
            model = str(args.get("model") or "").strip()
            effort = str(args.get("effort") or "").strip()
            if not task:
                return _err("'task' is required")
            if model:
                resolved_peer, resolved_model, default_effort = resolve_model_alias(model, peer=to_peer)
                if to_peer in ("", "auto") and resolved_peer:
                    to_peer = resolved_peer
                model = resolved_model
                if not effort and default_effort:
                    effort = default_effort
            if not to_peer or to_peer == "auto":
                return _err("'to_peer' is required unless 'model' matches a known preset alias")
            cmd = ["delegate", "--to", to_peer, "--task", task]
            if model:
                cmd.extend(["--model", model])
            if effort:
                cmd.extend(["--effort", effort])
            if args.get("mode"):
                cmd.extend(["--mode", str(args["mode"])])
            if args.get("cwd"):
                cmd.extend(["--cwd", str(args["cwd"])])
            timeout = int(args.get("timeout") or 180)
            cmd.extend(["--timeout", str(timeout)])
            vretries = int(args.get("verify_retries") or 0)
            if vretries > 0:
                cmd.extend(["--verify-retries", str(min(vretries, 2))])
            if args.get("dry_run"):
                cmd.append("--dry-run")
            extra_env: dict[str, str] = {}
            if model:
                if to_peer == "dim":
                    extra_env["AGENT_RELAY_DIM_MODEL"] = model
                elif to_peer == "doubao":
                    extra_env["AGENT_RELAY_DOUBAO_MODEL"] = model
                elif to_peer == "grok":
                    extra_env["AGENT_RELAY_GROK_MODEL"] = model
                elif to_peer in ("mimo", "mimocode", "mimo_code"):
                    extra_env["AGENT_RELAY_MIMO_MODEL"] = model
                elif to_peer == "gemlatch":
                    extra_env["AGENT_RELAY_GEMLATCH_MODEL"] = model
            if effort:
                if to_peer == "doubao":
                    extra_env["AGENT_RELAY_DOUBAO_EFFORT"] = effort
                elif to_peer == "grok":
                    extra_env["AGENT_RELAY_GROK_EFFORT"] = effort
            rc, out, err = _run_cli(cmd, cwd=args.get("cwd"), timeout=timeout + 15, extra_env=extra_env)
            if rc != 0:
                return _err(err or out or f"relay_cli delegate exited {rc}")
            return _ok({"status": "ok", "peer": to_peer, "model": model, "output": out})

    except subprocess.TimeoutExpired:
        if name == "relay_delegate":
            return _err(
                f"relay_delegate timed out after {args.get('timeout') or 180}s "
                f"(peer={args.get('to_peer') or 'auto'}, model={args.get('model') or 'default'})"
            )
        return _err(f"Tool '{name}' timed out")
    except Exception as exc:
        return _err(str(exc))

    return _err(f"Unhandled tool: {name}")


def handle_rpc(method: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    params = params or {}
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "agent-relay", "version": VERSION},
            "instructions": (
                "agent-relay: cross-product AI agent handoff and delegation. "
                "Use relay_goal_lint and relay_plan (0 tokens) before packing or delegating. "
                "Never put secrets or API keys inside handoff goals."
            ),
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return execute_tool(params.get("name", ""), params.get("arguments"))
    if method == "ping":
        return {}
    if method.startswith("notifications/"):
        return None
    return {"error": {"code": -32601, "message": f"Method not found: {method}"}}


def _send_message(payload: dict[str, Any], *, response_format: str | None = None) -> None:
    fmt = response_format or _response_format
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with _stdout_lock:
        if fmt == "ndjson":
            sys.stdout.buffer.write(encoded + b"\n")
        else:
            header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
            sys.stdout.buffer.write(header + encoded)
        sys.stdout.buffer.flush()


def _dispatch_rpc_reply(req_id: Any, method: str, params: dict[str, Any] | None, fmt: str) -> None:
    try:
        result = handle_rpc(method, params)
        if result is None:
            return
        if "error" in result and len(result) == 1:
            _send_message({"jsonrpc": "2.0", "id": req_id, "error": result["error"]}, response_format=fmt)
        else:
            _send_message({"jsonrpc": "2.0", "id": req_id, "result": result}, response_format=fmt)
    except Exception as exc:
        _send_message(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}},
            response_format=fmt,
        )


def run_stdio() -> None:
    global _response_format
    sys.stderr.write("[agent-relay-mcp] ready, waiting for stdin\n")
    sys.stderr.flush()
    with ThreadPoolExecutor(max_workers=_mcp_max_workers(), thread_name_prefix="relay-mcp") as pool:
        while True:
            req_id = None
            req_fmt = _response_format
            try:
                line = sys.stdin.buffer.readline()
                if not line:
                    break
                header = line.decode("utf-8", errors="replace").strip()
                if not header:
                    continue
                if header.lower().startswith("content-length:"):
                    req_fmt = "content-length"
                    _response_format = req_fmt
                    length = int(header.split(":", 1)[1].strip())
                    while True:
                        sep = sys.stdin.buffer.readline()
                        if not sep or sep in (b"\r\n", b"\n"):
                            break
                    body = sys.stdin.buffer.read(length).decode("utf-8", errors="replace")
                    req = json.loads(body)
                else:
                    req_fmt = "ndjson"
                    _response_format = req_fmt
                    req = json.loads(header)

                req_id = req.get("id")
                method = req.get("method", "")
                params = req.get("params")
                # Dispatch tool calls concurrently so parallel relay_delegate calls do not serialize.
                if method == "tools/call":
                    pool.submit(_dispatch_rpc_reply, req_id, method, params, req_fmt)
                else:
                    _dispatch_rpc_reply(req_id, method, params, req_fmt)
            except json.JSONDecodeError:
                _send_message(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32700, "message": "Parse error"}},
                    response_format=req_fmt,
                )
            except Exception as exc:
                _send_message(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}},
                    response_format=req_fmt,
                )


def _test_mode() -> int:
    init = handle_rpc("initialize", {})
    listed = handle_rpc("tools/list", {})
    assert init and init["serverInfo"]["name"] == "agent-relay"
    assert listed and len(listed["tools"]) == len(TOOLS)
    lint = execute_tool("relay_goal_lint", {"goal": "Fix auth timeout VERIFY: pytest -q"})
    assert lint["isError"] is False
    print(json.dumps({"ok": True, "tools": [t["name"] for t in TOOLS], "version": VERSION}, indent=2))
    return 0


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "--test":
        return _test_mode()
    if argv and argv[0] == "--call":
        if len(argv) < 2:
            sys.stderr.write("usage: mcp_server.py --call <tool> [json-args]\n")
            return 2
        payload = json.loads(argv[2]) if len(argv) > 2 else {}
        res = execute_tool(argv[1], payload)
        print(res["content"][0]["text"])
        return 1 if res.get("isError") else 0
    run_stdio()
    return 0


if __name__ == "__main__":
    sys.exit(main())
