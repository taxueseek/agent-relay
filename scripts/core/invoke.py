"""L2: invoke another product CLI with a handoff packet (real call)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .packet import load_packet, render_handoff_md, save_packet
from .result_protocol import (
    extract_verify_cmd,
    mode_instruction,
    parse_one_screen_result,
    run_verify,
    write_result_json,
)


@dataclass
class InvokeResult:
    peer: str
    ok: bool
    exit_code: int
    cmd: list[str]
    stdout_path: str
    stderr_path: str
    duration_sec: float
    summary: str
    error: str = ""
    session_id: str = ""
    resume_cmd: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def find_zcode_session_after(
    *,
    started_after_unix: float,
    marker: str = "agent-relay",
) -> dict[str, str] | None:
    """Locate the ZCode session created by a headless -p run (for user-visible resume)."""
    try:
        from .paths import discover_sd_root
        import sys

        sd = discover_sd_root()
        if not sd:
            return None
        scripts = str(sd / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import echolib  # type: ignore

        rows = echolib.zcode_db_list_sessions(limit=20, keyword="") or []
        if isinstance(rows, dict):
            rows = rows.get("sessions") or []
        best = None
        best_ts = 0.0
        for r in rows:
            if not isinstance(r, dict):
                continue
            sid = str(r.get("id") or "")
            if not sid.startswith("sess_"):
                continue
            title = str(r.get("title") or r.get("summary") or "")
            created = str(r.get("created") or r.get("modified") or "")
            # parse ISO loosely
            ts = 0.0
            try:
                from datetime import datetime

                c = created.replace("Z", "+00:00")
                ts = datetime.fromisoformat(c).timestamp()
            except Exception:
                # fallback: agent dir mtime
                ad = Path.home() / ".zcode" / "cli" / "agents" / sid
                if ad.exists():
                    ts = ad.stat().st_mtime
            if ts + 2 < started_after_unix:  # small clock skew allowance
                continue
            score = ts
            if marker and marker.lower() in title.lower():
                score += 1e9
            if "agent-relay" in title.lower() or "接力" in title:
                score += 1e8
            if score >= best_ts:
                best_ts = score
                best = {
                    "id": sid,
                    "title": title[:120],
                    "created": created,
                    "modified": str(r.get("modified") or ""),
                }
        return best
    except Exception:
        return None


def parse_kimi_session_from_stdout(text: str) -> str:
    """Parse: To resume this session: kimi -r session_xxx"""
    import re

    m = re.search(r"kimi\s+(-r|-S|--session)\s+(session_[A-Za-z0-9-]+)", text or "")
    if m:
        return m.group(2)
    m = re.search(r"(session_[0-9a-fA-F-]{8,})", text or "")
    return m.group(1) if m else ""


def parse_mimo_session_from_text(text: str) -> str:
    """Parse ses_* session ids from mimo stdout/stderr."""
    m = re.search(r"\b(ses_[A-Za-z0-9]+)\b", text or "")
    return m.group(1) if m else ""


def find_mimo_session_after(
    *,
    started_after_unix: float,
    marker: str = "agent-relay",
) -> dict[str, str] | None:
    """Newest mimocode session dir under ~/.local/share/mimocode/memory/sessions."""
    roots = [
        Path.home() / ".local" / "share" / "mimocode" / "memory" / "sessions",
        Path.home() / ".local" / "state" / "mimocode",
    ]
    best = None
    best_score = -1.0
    for root in roots:
        if not root.is_dir():
            continue
        for d in root.iterdir():
            if not d.is_dir() or not d.name.startswith("ses_"):
                continue
            try:
                mtime = d.stat().st_mtime
            except OSError:
                continue
            if mtime + 2 < started_after_unix:
                continue
            score = float(mtime)
            title = d.name
            for meta_name in ("meta.json", "session.json", "info.json"):
                mp = d / meta_name
                if mp.is_file():
                    try:
                        data = json.loads(mp.read_text(encoding="utf-8"))
                        title = str(data.get("title") or data.get("name") or title)[:160]
                    except Exception:
                        pass
            if marker and marker.lower() in title.lower():
                score += 1e12
            if "agent-relay" in title.lower():
                score += 1e11
            if score > best_score:
                best_score = score
                best = {
                    "id": d.name,
                    "title": title,
                    "path": str(d),
                    "created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mtime)),
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mtime)),
                }
    return best


def mimo_default_model() -> str:
    """Model for mimo run: env > config.json > known-good default."""
    env = (os.environ.get("AGENT_RELAY_MIMO_MODEL") or "").strip()
    if env:
        return env
    for cfg in (
        Path.home() / ".config" / "mimocode" / "mimocode.json",
        Path.home() / ".config" / "mimocode" / "mimocode.jsonc",
    ):
        if not cfg.is_file():
            continue
        try:
            raw = cfg.read_text(encoding="utf-8")
            raw = re.sub(r"//.*?$", "", raw, flags=re.M)
            data = json.loads(raw)
            m = (data.get("model") or "").strip()
            if m:
                return m
        except Exception:
            continue
    return "deepseek/deepseek-v4-flash"


DIM_DEFAULT_MODEL = "openrouter/meta/muse-ember-1.1:free"
DOUBAO_DEFAULT_MODEL = "person-step-5"
DOUBAO_DEFAULT_EFFORT = "high"
GROK_DEFAULT_MODEL = "grok-4.7"
GROK_DEFAULT_EFFORT = "medium"


def dim_default_model() -> str:
    """Model spec for dim exec: env AGENT_RELAY_DIM_MODEL > default (supports preset aliases)."""
    from .peers import resolve_model_alias

    env = (os.environ.get("AGENT_RELAY_DIM_MODEL") or "").strip()
    if not env:
        return DIM_DEFAULT_MODEL
    _, resolved, _ = resolve_model_alias(env, peer="dim")
    return resolved or DIM_DEFAULT_MODEL


def doubao_default_model() -> str:
    """Model id for doubao CLI: env AGENT_RELAY_DOUBAO_MODEL > default (supports preset aliases)."""
    from .peers import resolve_model_alias

    env = (os.environ.get("AGENT_RELAY_DOUBAO_MODEL") or "").strip()
    if not env:
        return DOUBAO_DEFAULT_MODEL
    _, resolved, _ = resolve_model_alias(env, peer="doubao")
    return resolved or DOUBAO_DEFAULT_MODEL


def doubao_default_effort() -> str:
    """Reasoning effort for doubao CLI: env AGENT_RELAY_DOUBAO_EFFORT > high."""
    env = (os.environ.get("AGENT_RELAY_DOUBAO_EFFORT") or "").strip()
    return env or DOUBAO_DEFAULT_EFFORT


def grok_default_model() -> str:
    """Model id for native grok CLI: env AGENT_RELAY_GROK_MODEL > grok-4.7 (supports preset aliases)."""
    from .peers import resolve_model_alias

    env = (os.environ.get("AGENT_RELAY_GROK_MODEL") or "").strip()
    if not env:
        return GROK_DEFAULT_MODEL
    _, resolved, _ = resolve_model_alias(env, peer="grok")
    return resolved or GROK_DEFAULT_MODEL


def grok_default_effort() -> str:
    """Reasoning effort for native grok CLI: env AGENT_RELAY_GROK_EFFORT > medium."""
    env = (os.environ.get("AGENT_RELAY_GROK_EFFORT") or "").strip()
    return env or GROK_DEFAULT_EFFORT


def gemlatch_default_mention() -> str:
    """Custom MCP App mention name for gemlatch delegate."""
    env = (os.environ.get("AGENT_RELAY_GEMLATCH_MENTION") or "").strip()
    return env or "gemlatch"


def gemlatch_default_model() -> str:
    """Optional --web-model gate for gemlatch delegate (env AGENT_RELAY_GEMLATCH_MODEL)."""
    from .peers import resolve_model_alias

    env = (os.environ.get("AGENT_RELAY_GEMLATCH_MODEL") or "").strip()
    if not env:
        return ""
    _, resolved, _ = resolve_model_alias(env, peer="gemlatch")
    return resolved


def gemlatch_default_ui_mode() -> str:
    """Optional --ui-mode gate for gemlatch delegate (env AGENT_RELAY_GEMLATCH_UI_MODE)."""
    return (os.environ.get("AGENT_RELAY_GEMLATCH_UI_MODE") or "").strip()


_GROK_TRUTHY = {"1", "true", "yes", "on"}

# Process-local only. These do not write ~/.grok/config.toml.
_GROK_LEAN_ENV = {
    "GROK_DISABLE_AUTOUPDATER": "1",
    "GROK_WORKFLOWS": "0",
    "GROK_MEMORY": "0",
    "GROK_LSP_TOOLS": "0",
    "GROK_AUTO_WAKE": "0",
    "GROK_SESSION_RECAP": "0",
    "GROK_SESSION_SEARCH": "0",
    "GROK_TITLE_REFRESH": "0",
    "GROK_FEEDBACK_ENABLED": "0",
    "GROK_VOICE_MODE": "0",
    "GROK_CLOUD_AGENTS": "0",
    "GROK_CAMPAIGNS": "0",
    "GROK_MCP_AUTO_RESTART": "0",
    "GROK_MCP_STARTUP_TIMEOUT_SECS": "8",
    "GROK_CURSOR_MCPS_ENABLED": "false",
    "GROK_CLAUDE_MCPS_ENABLED": "false",
    "GROK_CURSOR_SKILLS_ENABLED": "false",
    "GROK_CLAUDE_SKILLS_ENABLED": "false",
    "GROK_CURSOR_HOOKS_ENABLED": "false",
    "GROK_CLAUDE_HOOKS_ENABLED": "false",
    "GROK_CURSOR_RULES_ENABLED": "false",
    "GROK_CLAUDE_RULES_ENABLED": "false",
    "GROK_MANAGED_MCPS_ENABLED": "false",
}

_GROK_LEAN_FEATURES = {
    "codebase_indexing": False,
    "lsp_tools": False,
    "image_gen": False,
    "video_gen": False,
    "mcp_liveness_watchers": False,
    "mcp_auto_restart": False,
    "auto_wake": False,
    "session_recap": False,
    "session_search": False,
    "voice_mode": False,
    "telemetry": False,
    "cloud_agents": False,
    "feedback": False,
}

GROK_LEAN_SYSTEM_PROMPT = """You are a headless coding agent launched by agent-relay.
The user message is the whole task. Finish it with files and shell in the working directory.
Stay on that task. Do not spawn subagents.
When you finish, print one JSON object and nothing after it:
{"done":["..."],"files":["..."],"open":[],"verify":"pass|fail|unknown"}
"""


def _grok_flag_on(env: dict[str, str], name: str) -> bool:
    return (env.get(name) or "").strip().lower() in _GROK_TRUTHY


def grok_lean_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Env for one grok child. Caller overrides win. AGENT_RELAY_GROK_FULL=1 keeps the parent env."""
    env = dict(base if base is not None else os.environ)
    if _grok_flag_on(env, "AGENT_RELAY_GROK_FULL"):
        return env
    for key, value in _GROK_LEAN_ENV.items():
        env.setdefault(key, value)
    features = dict(_GROK_LEAN_FEATURES)
    if _grok_flag_on(env, "AGENT_RELAY_GROK_INDEX"):
        features.pop("codebase_indexing", None)
    overlay_features = features
    existing = (env.get("GROK_CONFIG") or "").strip()
    if existing:
        try:
            current = json.loads(existing)
        except json.JSONDecodeError:
            current = None
        if isinstance(current, dict):
            prior = current.get("features")
            merged = dict(overlay_features)
            if isinstance(prior, dict):
                merged.update(prior)
            current["features"] = merged
            env["GROK_CONFIG"] = json.dumps(current, separators=(",", ":"))
    else:
        env["GROK_CONFIG"] = json.dumps({"features": overlay_features}, separators=(",", ":"))
    return env


def grok_cold_lean(env: dict[str, str] | None = None) -> bool:
    """Cold-start profile. Off by default: a warm Grok leader already cached the stock prompt and tool list."""
    src = env if env is not None else os.environ
    if _grok_flag_on(src, "AGENT_RELAY_GROK_FULL"):
        return False
    return _grok_flag_on(src, "AGENT_RELAY_GROK_LEAN")


def peer_subprocess_env(peer: str, packet_dir: Path, *, lean: bool) -> dict[str, str]:
    env = {**os.environ, "AGENT_RELAY_PACKET": str(packet_dir)}
    if (peer or "").lower().strip() == "grok" and lean and grok_cold_lean(env):
        env = grok_lean_env(env)
    return env


def unwrap_grok_stdout(stdout: str) -> tuple[str, str]:
    """Split grok --output-format json into (assistant text, session id).

    Plain text and any other JSON object are returned unchanged with an empty id.
    """
    raw = stdout or ""
    stripped = raw.strip()
    if not stripped.startswith("{"):
        return raw, ""
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return raw, ""
    if not isinstance(data, dict):
        return raw, ""
    session_id = str(data.get("sessionId") or data.get("session_id") or "")
    if data.get("type") != "result" and not session_id:
        return raw, ""
    text = data.get("result")
    if not isinstance(text, str):
        text = data.get("text") if isinstance(data.get("text"), str) else ""
    return text, session_id


_GEMLATCH_EXIT_LABELS = {
    4: "needs_human (Gemini login/CAPTCHA/Allow-Deny required)",
    5: "timeout (gemlatch delegate timed out)",
    13: "gate_mismatch (--ui-mode or --web-model gate did not match)",
    15: "rate_limited (Gemini Web model rate limited)",
}


def unwrap_gemlatch_stdout(stdout: str, exit_code: int = 0) -> tuple[str, str]:
    """Convert gemlatch delegate --format json output into (one-screen text, task_id)."""
    raw = stdout or ""
    stripped = raw.strip()
    data: dict[str, Any] | None = None
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            data = None
    if data is None:
        if exit_code in _GEMLATCH_EXIT_LABELS:
            payload = {
                "done": [],
                "files": [],
                "open": [],
                "friction": [f"gemlatch exit={exit_code}: {_GEMLATCH_EXIT_LABELS[exit_code]}"],
                "verify": "unknown",
            }
            return json.dumps(payload, ensure_ascii=False), ""
        return raw, ""

    task_id = str(data.get("task_id") or data.get("taskId") or "")
    status = str(data.get("status") or "").strip().lower()
    summary = str(data.get("summary") or data.get("report") or data.get("message") or "").strip()
    files_raw = data.get("changed_files") or data.get("files") or []
    files = [str(f) for f in files_raw if f] if isinstance(files_raw, list) else []
    done: list[str] = []
    open_items: list[str] = []
    friction: list[str] = []

    if summary:
        if exit_code == 0 and status not in ("failed", "error", "needs_human", "rate_limited", "gate_mismatch"):
            done.append(summary[:400])
        else:
            open_items.append(summary[:400])

    err = str(data.get("error") or data.get("reason") or "").strip()
    if exit_code in _GEMLATCH_EXIT_LABELS:
        msg = _GEMLATCH_EXIT_LABELS[exit_code]
        retry_after = data.get("retry_after_sec")
        if retry_after is not None:
            msg = f"{msg} retry_after_sec={retry_after}"
        if err:
            msg = f"{msg}: {err[:200]}"
        friction.append(msg)
    elif status in ("needs_human", "rate_limited", "gate_mismatch"):
        msg = status
        retry_after = data.get("retry_after_sec")
        if retry_after is not None:
            msg = f"{msg} retry_after_sec={retry_after}"
        if err:
            msg = f"{msg}: {err[:200]}"
        friction.append(msg)
    elif err:
        friction.append(err[:240])

    verify = "pass" if (exit_code == 0 and status in ("ok", "done", "completed", "success", "")) else "fail"
    payload = {
        "done": done,
        "files": files[:20],
        "open": open_items,
        "friction": friction,
        "verify": verify,
    }
    return json.dumps(payload, ensure_ascii=False), task_id


def _unwrap_peer_stdout(peer: str, raw_stdout: str, exit_code: int = 0) -> tuple[str, str]:
    if peer == "grok":
        return unwrap_grok_stdout(raw_stdout)
    if peer == "gemlatch":
        return unwrap_gemlatch_stdout(raw_stdout, exit_code=exit_code)
    return raw_stdout, ""


def split_dim_model(spec: str) -> tuple[str, str]:
    """Split 'provider/model_id' into (provider, model_id); fail fast if invalid."""
    raw = (spec or "").strip()
    parts = raw.split("/", 1)
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise ValueError(f"Invalid dim model spec (expected 'provider/model_id'): {spec!r}")
    return parts[0].strip(), parts[1].strip()


def _run_doubao_stream(
    cmd: list[str],
    *,
    cwd: str,
    timeout: int,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run doubao -p --output-format stream-json and terminate cleanly after final reply.

    doubao CLI 2.39.x sometimes keeps im_stream open after SSE_REPLY_END (type=2)
    instead of exiting. Collecting text_delta events and stopping cleanly once the
    turn finishes prevents hanging until timeout.
    """
    import selectors

    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdout is not None and proc.stderr is not None
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, "stderr")

    text_parts: list[str] = []
    raw_out: list[str] = []
    raw_err: list[str] = []
    deadline = time.time() + timeout
    reply_end_at: float | None = None
    got_result = False

    try:
        while sel.get_map():
            now = time.time()
            if now >= deadline:
                proc.kill()
                proc.wait(timeout=5)
                raise subprocess.TimeoutExpired(cmd, timeout, "".join(raw_out), "".join(raw_err))
            if reply_end_at is not None and now - reply_end_at >= 2.0:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                break
            wait_s = min(0.5, deadline - now)
            for key, _ in sel.select(timeout=wait_s):
                line = key.fileobj.readline()
                if not line:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "stdout":
                    raw_out.append(line)
                    s = line.strip()
                    if s.startswith("{"):
                        try:
                            ev = json.loads(s)
                            etype = ev.get("type")
                            if etype == "stream_event":
                                delta = (ev.get("event") or {}).get("delta") or {}
                                if delta.get("type") == "text_delta" and delta.get("text"):
                                    text_parts.append(str(delta["text"]))
                                    reply_end_at = None
                            elif etype == "result":
                                got_result = True
                                if isinstance(ev.get("result"), str) and not text_parts:
                                    text_parts.append(ev["result"])
                                reply_end_at = time.time()
                        except Exception:
                            pass
                else:
                    raw_err.append(line)
                    if '"eventName":"SSE_REPLY_END"' in line and '"type":2' in line:
                        reply_end_at = time.time()
                    elif '"eventName":"SSE_STREAM_MSG_NOTIFY"' in line:
                        reply_end_at = None
    finally:
        sel.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    rc = 0 if (got_result or (reply_end_at is not None and text_parts)) else (proc.returncode or 0)
    stdout_text = "".join(text_parts) if text_parts else "".join(raw_out)
    return subprocess.CompletedProcess(cmd, rc, stdout_text, "".join(raw_err))


def _run_subprocess_with_retry(
    peer: str,
    cmd: list[str],
    *,
    cwd: str,
    timeout: int,
    env: dict[str, str],
    max_retries: int = 4,
) -> subprocess.CompletedProcess[str]:
    """Run peer subprocess; handle doubao stream exit and dim SQLite lock retry."""
    if peer == "doubao" and "--output-format" in cmd and "stream-json" in cmd:
        return _run_doubao_stream(cmd, cwd=cwd, timeout=timeout, env=env)
    attempt = 0
    while True:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        if (
            peer == "dim"
            and proc.returncode != 0
            and "database is locked" in (proc.stderr or "").lower()
            and attempt < max_retries
        ):
            attempt += 1
            time.sleep(0.5 * (2 ** (attempt - 1)))
            continue
        return proc


def find_kimi_session_after(*, started_after_unix: float, marker: str = "agent-relay") -> dict[str, str] | None:
    """Newest kimi-code session dir after timestamp, optionally matching marker in wire.jsonl."""
    root = Path.home() / ".kimi-code" / "sessions"
    if not root.is_dir():
        return None
    best = None
    best_score = -1.0
    for d in root.rglob("session_*"):
        if not d.is_dir():
            continue
        mtime = d.stat().st_mtime
        if mtime + 2 < started_after_unix:
            continue
        sid = d.name  # session_uuid
        score = mtime
        title = ""
        wire = d / "agents" / "main" / "wire.jsonl"
        if wire.exists():
            try:
                with wire.open(encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh):
                        if i > 40:
                            break
                        if marker and marker.lower() in line.lower():
                            score += 1e12
                        if "agent-relay" in line.lower() or "接手任务" in line:
                            score += 1e11
                        if not title and ("prompt" in line or "user" in line.lower()):
                            title = line[:160]
            except Exception:
                pass
        if score > best_score:
            best_score = score
            best = {
                "id": sid,
                "title": title[:120] or sid,
                "path": str(wire if wire.exists() else d),
                "created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mtime)),
                "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mtime)),
            }
    return best


def find_claude_session_after(
    *,
    cwd: Path,
    started_after_unix: float,
    marker: str = "agent-relay",
) -> dict[str, str] | None:
    """Find Claude Code jsonl session created by a recent -p invoke."""
    # project dir encoding matches Claude: replace / with -
    enc = str(cwd.resolve()).replace("/", "-")
    if enc.startswith("-"):
        enc = enc[1:]
    # Claude uses path like -Users-...
    proj = Path.home() / ".claude" / "projects" / f"-{enc}" if not enc.startswith("-") else Path.home() / ".claude" / "projects" / enc
    # also try exact Claude style
    candidates = [
        Path.home() / ".claude" / "projects" / ("-" + str(cwd.resolve()).lstrip("/").replace("/", "-")),
        Path.home() / ".claude" / "projects" / str(cwd.resolve()).replace("/", "-"),
    ]
    # de-dup
    seen = set()
    dirs = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            dirs.append(c)
    best = None
    best_score = -1.0
    for proj_dir in dirs:
        if not proj_dir.is_dir():
            continue
        for f in proj_dir.glob("*.jsonl"):
            mtime = f.stat().st_mtime
            if mtime + 2 < started_after_unix:
                continue
            # scan first ~40 lines for marker in user message
            title = ""
            hit_marker = False
            try:
                with f.open(encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh):
                        if i > 60:
                            break
                        try:
                            o = json.loads(line)
                        except Exception:
                            continue
                        msg = o.get("message") if isinstance(o.get("message"), dict) else {}
                        role = msg.get("role") or o.get("type") or o.get("role")
                        content = msg.get("content") or o.get("content") or ""
                        if isinstance(content, list):
                            parts = []
                            for b in content:
                                if isinstance(b, dict):
                                    parts.append(str(b.get("text") or ""))
                                else:
                                    parts.append(str(b))
                            content = " ".join(parts)
                        text = str(content)
                        if role in ("user", "human") or o.get("type") == "user":
                            if not title:
                                title = text[:160].replace("\n", " ")
                            if marker and marker.lower() in text.lower():
                                hit_marker = True
                            if "agent-relay" in text.lower() or "接手任务" in text:
                                hit_marker = True
            except Exception:
                continue
            score = mtime
            if hit_marker:
                score += 1e12
            if score > best_score:
                best_score = score
                best = {
                    "id": f.stem,
                    "title": title or f.stem,
                    "path": str(f),
                    "created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mtime)),
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mtime)),
                }
    return best


def peer_resume_cmd(peer: str, session_id: str) -> str:
    peer = (peer or "").lower().strip()
    if peer == "kimi":
        peer = "kimi_code"
    if peer == "zcode":
        binary = resolve_binary("zcode") or "zcode"
        if binary.endswith(".cjs"):
            node = shutil.which("node") or "node"
            return f'{node} "{binary}" --resume {session_id}'
        return f"{binary} --resume {session_id}"
    if peer == "claude":
        binary = resolve_binary("claude") or "claude"
        return f"{binary} --resume {session_id}"
    if peer == "grok":
        binary = resolve_binary("grok") or "grok"
        return f"{binary} --resume {session_id}"
    if peer == "kimi_code":
        binary = resolve_binary("kimi_code") or "kimi"
        # official: kimi -r session_...  or kimi -S session_...
        return f"{binary} -r {session_id}"
    if peer in ("mimo", "mimocode", "mimo_code"):
        binary = resolve_binary("mimo") or "mimo"
        return f"{binary} -s {session_id}"
    if peer == "dim":
        binary = resolve_binary("dim") or "dim"
        return f"{binary} exec resume {session_id}"
    if peer == "codex":
        binary = resolve_binary("codex") or "codex"
        return f"{binary} exec resume {session_id}"
    if peer == "doubao":
        binary = resolve_binary("doubao") or "doubao"
        return f"{binary} --resume {session_id}"
    if peer == "gemlatch":
        binary = resolve_binary("gemlatch") or "gemlatch"
        return f"{binary} wait {session_id}"
    return f"{peer} --resume {session_id}"


def _preferred_terminal_app() -> str:
    """Prefer Ghostty when installed; else Terminal."""
    env = (os.environ.get("AGENT_RELAY_TERMINAL") or "").strip()
    if env:
        return env
    if Path("/Applications/Ghostty.app").exists():
        return "Ghostty"
    return "Terminal"


def open_peer_visible(peer: str, session_id: str, cwd: Path) -> tuple[bool, str]:
    """Open Ghostty/Terminal resumed on the peer session so the user can see chat."""
    if not session_id:
        return False, "no session_id"
    shell_line = peer_resume_cmd(peer, session_id)
    term = _preferred_terminal_app()
    try:
        log = Path.home() / ".agents" / "relay" / f"visible-{peer}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        script = Path.home() / ".agents" / "relay" / f"open-{peer}-{session_id[-12:]}.sh"
        script.write_text(
            "#!/bin/zsh\n"
            f"export PATH=\"{Path.home()}/.kimi-code/bin:{Path.home()}/.local/bin:/usr/local/bin:$PATH\"\n"
            f"cd {shlex_quote(str(cwd))}\n"
            f"echo 'agent-relay visible {peer} session: {session_id}'\n"
            f"echo 'terminal: {term}'\n"
            f"echo 'Run resume now...'\n"
            f"exec {shell_line}\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        with log.open("a", encoding="utf-8") as lf:
            lf.write(f"\n# {time.strftime('%Y-%m-%dT%H:%M:%S')} {peer} resume {session_id} via {term}\n")
            lf.write(f"script: {script}\n")
            if term.lower() == "ghostty":
                # macOS: open -na Ghostty.app --args -e <command>
                r = subprocess.run(
                    [
                        "open",
                        "-na",
                        "Ghostty.app",
                        "--args",
                        "-e",
                        str(script),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            else:
                r = subprocess.run(
                    ["open", "-a", term if term.endswith(".app") else term, str(script)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            lf.write(f"open {term} exit={r.returncode} err={r.stderr!r}\n")
            if r.returncode == 0:
                return True, f"opened {term} via {script}"
            # fallback Terminal
            r2 = subprocess.run(
                ["open", "-a", "Terminal", str(script)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if r2.returncode == 0:
                return True, f"opened Terminal fallback via {script} (ghostty failed: {r.stderr})"
            return False, f"open failed: {r.stderr or r.stdout}"
    except Exception as e:
        return False, str(e)


# back-compat alias
def zcode_resume_cmd(session_id: str) -> str:
    return peer_resume_cmd("zcode", session_id)


def open_zcode_visible(session_id: str, cwd: Path) -> tuple[bool, str]:
    return open_peer_visible("zcode", session_id, cwd)


def shlex_quote(s: str) -> str:
    import shlex

    return shlex.quote(s)


def zcode_invoke_enabled() -> bool:
    """ZCode headless invoke is OFF by default (no reliable public CLI).

    Opt-in only:
      AGENT_RELAY_ENABLE_ZCODE_INVOKE=1
    or pass force_zcode=True from CLI --force-zcode.
    """
    v = (os.environ.get("AGENT_RELAY_ENABLE_ZCODE_INVOKE") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def resolve_binary(peer: str, *, force_zcode: bool = False) -> str | None:
    """Return executable path.

    ZCode: by default only accepts a real `zcode`/`z-code` on PATH.
    App-bundle zcode.cjs is experimental and requires opt-in
    (env AGENT_RELAY_ENABLE_ZCODE_INVOKE or force_zcode).
    """
    peer = (peer or "").lower().strip()
    if peer == "kimi":
        peer = "kimi_code"
    if peer in ("mimocode", "mimo_code", "mimo-code"):
        peer = "mimo"
    mapping = {
        "claude": ["claude"],
        "grok": ["grok"],
        "zcode": ["zcode", "z-code"],
        "codex": ["codex"],
        "kimi_code": ["kimi", "kimi-cli"],
        "mimo": ["mimo", "mimocode"],
        "dim": ["dim"],
        "doubao": ["doubao"],
        "gemlatch": ["gemlatch"],
    }
    # prefer explicit install locations first for kimi
    if peer == "kimi_code":
        for c in (
            Path.home() / ".kimi-code" / "bin" / "kimi",
            Path.home() / ".local" / "bin" / "kimi-cli",
        ):
            if c.is_file() and os.access(c, os.X_OK):
                return str(c)
    if peer == "mimo":
        for c in (
            Path.home() / ".mimocode" / "bin" / "mimo",
            Path.home() / ".local" / "bin" / "mimo",
        ):
            if c.is_file() and os.access(c, os.X_OK):
                return str(c)
    if peer == "dim":
        c = Path.home() / ".local" / "bin" / "dim"
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    if peer == "doubao":
        c = Path.home() / ".local" / "bin" / "doubao"
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    if peer == "gemlatch":
        c = Path.home() / ".local" / "bin" / "gemlatch"
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    for name in mapping.get(peer, [peer]):
        p = shutil.which(name)
        if p:
            return p
    # Experimental: app-bundled headless CLI — disabled by default
    if peer == "zcode" and (force_zcode or zcode_invoke_enabled()):
        candidates = [
            Path("/Applications/ZCode.app/Contents/Resources/glm/zcode.cjs"),
            Path.home() / "Applications/ZCode.app/Contents/Resources/glm/zcode.cjs",
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
    return None


def _zcode_cmd_prefix(binary: str) -> list[str]:
    """zcode.cjs needs node; a real zcode bin does not."""
    if binary.endswith(".cjs") or binary.endswith("zcode.cjs"):
        node = shutil.which("node") or "node"
        return [node, binary]
    return [binary]


def _cmd_for_log(cmd: list[str]) -> list[str]:
    """Redact long prompt blobs from logged cmd."""
    out: list[str] = []
    skip_next_prompt = False
    for i, part in enumerate(cmd):
        if skip_next_prompt:
            h = hashlib.sha256(part.encode("utf-8", errors="replace")).hexdigest()[:12]
            out.append(f"<prompt len={len(part)} sha={h}>")
            skip_next_prompt = False
            continue
        if part in ("-p", "--single", "--prompt-file"):
            out.append(part)
            # -p / --single take next arg as prompt; --prompt-file is a path (keep)
            if part in ("-p", "--single"):
                skip_next_prompt = True
            continue
        if len(part) > 200:
            h = hashlib.sha256(part.encode("utf-8", errors="replace")).hexdigest()[:12]
            out.append(f"<blob len={len(part)} sha={h}>")
        else:
            out.append(part)
    return out


def _format_budget_line(timeout: int | None, max_turns: int | None) -> str:
    parts = []
    if timeout is not None and timeout > 0:
        parts.append(f"timeout={int(timeout)}s")
    if max_turns is not None and max_turns > 0:
        parts.append(f"max_turns={int(max_turns)}")
    if not parts:
        return ""
    return f"budget: {', '.join(parts)} (pace work to finish and run verify_cmd within budget)\n"


def _build_verify_retry_prompt(
    goal: str,
    verify: dict[str, Any],
    attempt: int,
    max_retries: int,
    remaining_timeout: int,
) -> str:
    stdout_snip = (verify.get("stdout") or "").strip()[:400]
    stderr_snip = (verify.get("stderr") or "").strip()[:400]
    note = (verify.get("note") or "").strip()
    lines = [
        f"Verification failed (retry {attempt}/{max_retries}, remaining_timeout={remaining_timeout}s).",
        f"goal: {goal}",
        f"verify_cmd: {verify.get('cmd') or ''}",
        f"exit_code: {verify.get('exit_code')}",
    ]
    if note:
        lines.append(f"note: {note}")
    if stdout_snip:
        lines.append(f"stdout:\n{stdout_snip}")
    if stderr_snip:
        lines.append(f"stderr:\n{stderr_snip}")
    lines.append(
        'Fix the specific failure above, re-run verify_cmd, and end with JSON: '
        '{"done":[],"files":[],"open":[],"friction":[],"verify":"pass|fail|unknown"}'
    )
    return "\n".join(lines)


def _cmd_with_prompt(
    cmd: list[str], old_prompt: str, new_prompt: str, prompt_file: Path
) -> list[str]:
    prompt_file.write_text(new_prompt, encoding="utf-8")
    return [new_prompt if arg == old_prompt else arg for arg in cmd]


def build_handoff_prompt(
    pkt: dict[str, Any],
    packet_dir: Path,
    mode: str,
    extra: str = "",
    *,
    local_handoff: Path | None = None,
    lean: bool = True,
    timeout: int | None = None,
    max_turns: int | None = None,
) -> str:
    """Build callee prompt. lean=True (default): short, pointer-heavy, low token tax."""
    handoff_path = packet_dir / "HANDOFF.md"
    if not handoff_path.exists():
        handoff_path.write_text(render_handoff_md(pkt), encoding="utf-8")
    read_handoff = local_handoff if local_handoff and local_handoff.exists() else handoff_path
    primary = (pkt.get("files") or {}).get("primary") or []
    if lean:
        primary = primary[:3]
    primary_block = "\n".join(f"- {p}" for p in primary) or "- (none)"
    mode = (mode or "continue").lower()
    mode_instr = mode_instruction(mode, lean=lean)
    nexts = list(pkt.get("next_actions") or [])[: 3 if lean else 8]
    extra_s = (extra or "").strip()
    if lean and len(extra_s) > 240:
        extra_s = extra_s[:240] + "…"
    vcmd = pkt.get("verify_cmd") or extract_verify_cmd(str(pkt.get("goal") or ""))
    fps = pkt.get("fingerprints") or []
    fp_line = ""
    if fps and lean:
        # only show stale risk for primary fingerprints
        bits = []
        for fp in fps[:3]:
            if isinstance(fp, dict) and fp.get("path"):
                bits.append(f"{Path(fp['path']).name}:{fp.get('sha256','')[:8]}")
        if bits:
            fp_line = "fingerprints: " + ", ".join(bits) + "\n"
    budget_line = _format_budget_line(timeout, max_turns)

    if lean:
        return (
            f"agent-relay 接手 mode={mode}。{mode_instr}\n"
            f"goal: {pkt.get('goal')}\n"
            f"verify_cmd: {vcmd or '(none — still report JSON)'}\n"
            f"{budget_line}"
            f"HANDOFF: {read_handoff}\n"
            f"packet: {packet_dir / 'packet.json'}\n"
            f"primary:\n{primary_block}\n"
            f"{fp_line}"
            f"next:\n" + "\n".join(f"- {a}" for a in nexts) + "\n"
            f"extra: {extra_s or '(无)'}\n"
            f"output JSON (report env/task blockers in friction if any): "
            f'{{"done":[],"files":[],"open":[],"friction":[],"verify":"pass|fail|unknown"}}'
        )

    return f"""你正在通过 agent-relay 从另一个 Agent 接手任务（mode={mode}）。

## 上下文与完成标准
1. 文件与 git 是真源；HANDOFF 与 primary 是起点，按需读取相关文件。
2. {mode_instr}
3. {budget_line.strip() or '合理分配步骤，完成目标并验证。'}
4. 结束时输出一屏 JSON（环境/任务阻塞写入 friction）：{{"done":[],"files":[],"open":[],"friction":[],"verify":"pass|fail|unknown"}}

## 接力包
- packet_id: {pkt.get('id')}
- goal: {pkt.get('goal')}
- verify_cmd: {vcmd or '(none)'}
- from → to: {(pkt.get('routing') or {}).get('from_peer')} → {(pkt.get('routing') or {}).get('to_peer')}
- HANDOFF 路径: {read_handoff}
- 全局 HANDOFF: {handoff_path}
- packet.json: {packet_dir / 'packet.json'}

## Primary 文件
{primary_block}

## Next actions
{chr(10).join(f'- {a}' for a in nexts)}

## 额外指令
{extra_s or '(无)'}
"""


def _mirror_handoff_into_cwd(cwd: Path, packet_dir: Path) -> Path:
    """Copy HANDOFF into project .relay so sandboxed peers can read it."""
    src = packet_dir / "HANDOFF.md"
    dest_dir = cwd / ".relay"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "HANDOFF.md"
    if src.exists():
        shutil.copy2(src, dest)
    return dest


def append_invoke_history(packet_dir: Path, result: InvokeResult) -> None:
    hist = packet_dir / "invoke" / "history.jsonl"
    hist.parent.mkdir(parents=True, exist_ok=True)
    row = result.to_dict()
    row["cmd"] = _cmd_for_log(result.cmd)
    row["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with hist.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def mark_packet_delegated(packet_dir: Path, pkt: dict[str, Any], result: InvokeResult) -> None:
    """Update packet status after invoke so resume sees progress."""
    try:
        pkt = dict(pkt)
        if result.ok:
            pkt["status"] = "delegated"
            done = list(pkt.get("done") or [])
            done.append(
                f"invoke {result.peer} ok ({result.duration_sec:.1f}s) → {result.stdout_path}"
            )
            pkt["done"] = done[-12:]
        else:
            open_items = list(pkt.get("open") or [])
            open_items.append(
                f"invoke {result.peer} failed exit={result.exit_code}: {(result.error or '')[:200]}"
            )
            pkt["open"] = open_items[-12:]
        save_packet(packet_dir, pkt)
    except Exception:
        pass


def _empty_skills_dir() -> Path:
    d = Path.home() / ".agents" / "relay" / "_empty_skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_async_job(job_path: str | Path) -> int:
    """Background worker: run saved job cmd, finalize history/session/visible."""
    job_path = Path(job_path)
    job = json.loads(job_path.read_text(encoding="utf-8"))
    peer = job["peer"]
    cmd = job["cmd"]
    cwd = Path(job["cwd"])
    packet_dir = Path(job["packet_dir"])
    stdout_path = Path(job["stdout"])
    stderr_path = Path(job["stderr"])
    timeout = int(job.get("timeout") or 600)
    started_unix = float(job.get("started_unix") or time.time())
    marker = job.get("marker") or "agent-relay"
    visible = bool(job.get("visible"))
    t0 = time.time()
    job["status"] = "running"
    job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        proc = _run_subprocess_with_retry(
            peer,
            cmd,
            cwd=str(cwd),
            timeout=timeout,
            env=peer_subprocess_env(peer, packet_dir, lean=bool(job.get("lean", True))),
        )
        raw_stdout = proc.stdout or ""
        text_out, grok_sid = _unwrap_peer_stdout(peer, raw_stdout, proc.returncode)
        stdout_path.write_text(raw_stdout, encoding="utf-8")
        stderr_path.write_text(proc.stderr or "", encoding="utf-8")
        duration = time.time() - t0
        summary = text_out.strip()
        if len(summary) > 2000:
            summary = summary[:2000] + "\n…(truncated)"
        session_id, resume_cmd = "", ""
        if proc.returncode == 0:
            session_id, resume_cmd, summary = _surface_session(
                peer=peer,
                cwd=cwd,
                packet_dir=packet_dir,
                started_unix=started_unix,
                marker=marker,
                stdout=text_out,
                summary=summary,
                visible=visible,
                known_session_id=grok_sid,
            )
        # one-screen result + local verify_cmd
        try:
            pkt = load_packet(packet_dir / "packet.json")
        except Exception:
            pkt = {}
        parsed = parse_one_screen_result(text_out)
        vcmd = (pkt or {}).get("verify_cmd") or extract_verify_cmd(str((pkt or {}).get("goal") or ""))
        verify = run_verify(vcmd, cwd=cwd)
        result_path = write_result_json(
            packet_dir,
            peer=peer,
            parsed=parsed,
            verify=verify,
            duration_sec=duration,
            session_id=session_id,
            exit_code=proc.returncode,
        )
        summary = (summary or "") + f"\n[RESULT] {result_path} verify={verify.get('result')}"
        result = InvokeResult(
            peer=peer,
            ok=proc.returncode == 0,
            exit_code=proc.returncode,
            cmd=cmd,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            duration_sec=duration,
            summary=summary or "(empty stdout)",
            error="" if proc.returncode == 0 else (proc.stderr or "")[:500],
            session_id=session_id,
            resume_cmd=resume_cmd,
        )
        meta = {
            "peer": peer,
            "cmd": _cmd_for_log(cmd),
            "exit_code": proc.returncode,
            "duration_sec": duration,
            "stdout": str(stdout_path),
            "stderr": str(stderr_path),
            "async": True,
            "job": str(job_path),
            "session_id": session_id,
            "result_json": str(result_path),
            "verify": verify,
        }
        meta_path = Path(job.get("meta") or (stdout_path.with_suffix(".meta.json")))
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        append_invoke_history(packet_dir, result)
        try:
            if not pkt:
                pkt = load_packet(packet_dir / "packet.json")
            # attach verify into packet.verification
            pkt = dict(pkt)
            pkt["verification"] = [verify]
            if verify.get("result") == "pass":
                done = list(pkt.get("done") or [])
                done.append(f"verify_cmd pass: {verify.get('cmd')}")
                pkt["done"] = done[-12:]
            mark_packet_delegated(packet_dir, pkt, result)
        except Exception:
            pass
        job["status"] = "done" if result.ok else "failed"
        job["result"] = result.to_dict()
        job["result"]["cmd"] = _cmd_for_log(cmd)
        job["verify"] = verify
        job["result_json"] = str(result_path)
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        done_flag = packet_dir / "invoke" / "LAST_JOB.json"
        done_flag.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # overall success: process ok AND (no verify or verify pass/skipped)
        ok = result.ok and verify.get("result") in ("pass", "skipped", None)
        if verify.get("result") == "fail":
            return 2
        return 0 if ok else (result.exit_code or 1)
    except subprocess.TimeoutExpired:
        job["status"] = "timeout"
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stderr_path.write_text(f"timeout after {timeout}s\n", encoding="utf-8")
        return 124
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 1


def _surface_session(
    *,
    peer: str,
    cwd: Path,
    packet_dir: Path,
    started_unix: float,
    marker: str,
    stdout: str,
    summary: str,
    visible: bool,
    known_session_id: str = "",
) -> tuple[str, str, str]:
    """Return (session_id, resume_cmd, summary_with_hints)."""
    if peer == "kimi":
        peer = "kimi_code"
    hit = None
    if known_session_id:
        hit = {
            "id": known_session_id,
            "title": f"{peer} headless",
            "path": "",
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "modified": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
    else:
        time.sleep(0.35)
        if peer == "zcode":
            hit = find_zcode_session_after(started_after_unix=started_unix - 5, marker=marker or "agent-relay")
        elif peer == "claude":
            hit = find_claude_session_after(
                cwd=cwd, started_after_unix=started_unix - 5, marker=marker or "agent-relay"
            )
        elif peer == "kimi_code":
            sid = parse_kimi_session_from_stdout(stdout)
            if sid:
                hit = {
                    "id": sid,
                    "title": "kimi-code headless",
                    "path": "",
                    "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
            else:
                hit = find_kimi_session_after(
                    started_after_unix=started_unix - 5, marker=marker or "agent-relay"
                )
        elif peer == "mimo":
            sid = parse_mimo_session_from_text(stdout)
            if sid:
                hit = {
                    "id": sid,
                    "title": "mimocode headless",
                    "path": "",
                    "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
            else:
                hit = find_mimo_session_after(
                    started_after_unix=started_unix - 5, marker=marker or "agent-relay"
                )
    if not hit:
        return "", "", summary
    session_id = hit["id"]
    resume_cmd = peer_resume_cmd(peer, session_id)
    term = _preferred_terminal_app()
    vis = packet_dir / "invoke" / "VISIBLE_SESSION.md"
    vis.write_text(
        f"# {peer} 可见会话\n\n"
        f"- peer: `{peer}`\n"
        f"- session_id: `{session_id}`\n"
        f"- title: {hit.get('title', '')}\n"
        f"- path: {hit.get('path', '')}\n"
        f"- created: {hit.get('created', '')}\n"
        f"- open_with: `{term}`\n\n"
        f"## 打开\n\n```bash\ncd {cwd}\n{resume_cmd}\n```\n",
        encoding="utf-8",
    )
    if visible:
        ok_open, msg = open_peer_visible(peer, session_id, cwd)
        summary = (summary or "") + f"\n\n[VISIBLE] session={session_id}\n{msg}\n{resume_cmd}"
    else:
        summary = (summary or "") + f"\n\n[SESSION] {session_id}\n[RESUME] {resume_cmd}"
    return session_id, resume_cmd, summary


def invoke_peer(
    peer: str,
    pkt: dict[str, Any],
    packet_dir: Path,
    *,
    cwd: Path,
    mode: str = "continue",
    extra: str = "",
    timeout: int = 600,
    max_turns: int | None = 12,
    dry_run: bool = False,
    visible: bool = False,
    marker: str = "agent-relay",
    force_zcode: bool = False,
    wait: bool = False,
    lean: bool = True,
    verify_retries: int = 0,
) -> InvokeResult:
    t0 = time.time()
    started_unix = time.time()
    cmd: list[str] = []
    stdout_path = Path("")
    stderr_path = Path("")
    session_id = ""
    resume_cmd = ""
    try:
        peer = peer.lower().strip()
        if peer == "zcode" and not (force_zcode or zcode_invoke_enabled()):
            return InvokeResult(
                peer=peer,
                ok=False,
                exit_code=78,  # EX_CONFIG
                cmd=[],
                stdout_path="",
                stderr_path="",
                duration_sec=time.time() - t0,
                summary="",
                error=(
                    "zcode invoke 默认关闭（无稳定 PATH CLI，headless 体验难验证）。"
                    "仍可用 pack/resume 交接。"
                    "若坚持试验：export AGENT_RELAY_ENABLE_ZCODE_INVOKE=1 或 --force-zcode"
                ),
                session_id="",
                resume_cmd="",
            )
        binary = resolve_binary(peer, force_zcode=force_zcode)
        if not binary:
            return InvokeResult(
                peer=peer,
                ok=False,
                exit_code=127,
                cmd=[],
                stdout_path="",
                stderr_path="",
                duration_sec=time.time() - t0,
                summary="",
                error=f"binary not found for peer={peer}; pack/resume still works",
            )

        local_handoff = _mirror_handoff_into_cwd(cwd, packet_dir)
        prompt = build_handoff_prompt(
            pkt,
            packet_dir,
            mode,
            extra,
            local_handoff=local_handoff,
            lean=lean,
            timeout=timeout,
            max_turns=max_turns,
        )
        out_dir = packet_dir / "invoke"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        prompt_file = out_dir / f"{peer}-{ts}.prompt.md"
        stdout_path = out_dir / f"{peer}-{ts}.stdout.txt"
        stderr_path = out_dir / f"{peer}-{ts}.stderr.txt"
        meta_path = out_dir / f"{peer}-{ts}.meta.json"
        prompt_file.write_text(prompt, encoding="utf-8")

        # lean: only cwd + packet + handoff-related dirs (avoid dumping entire ~/.agents skill forest)
        add_dirs: list[str] = []
        lean_dirs = [cwd, packet_dir]
        if not lean:
            lean_dirs.extend(
                [
                    Path.home() / ".agents" / "skills" / "agent-relay",
                    Path.home() / ".agents" / "relay",
                    Path.home() / ".agents",
                ]
            )
        else:
            lean_dirs.append(Path.home() / ".agents" / "skills" / "agent-relay")
        for p in lean_dirs:
            try:
                rp = p.resolve()
                if rp.exists() and str(rp) not in add_dirs:
                    add_dirs.append(str(rp))
            except Exception:
                pass

        empty_skills = _empty_skills_dir()
        if peer == "claude":
            display_name = f"agent-relay-{pkt.get('id', 'session')}"
            turns = int(max_turns or 12)
            cmd = [
                binary,
                "-p",
                prompt,
                "--permission-mode",
                "bypassPermissions",
                "-n",
                display_name,
                "--max-turns",
                str(turns),
            ]
            if lean:
                # skip hooks/plugins tax; no slash skill catalog
                cmd.append("--bare")
                cmd.append("--disable-slash-commands")
            for d in add_dirs:
                cmd.extend(["--add-dir", d])
        elif peer == "grok":
            turns = int(max_turns or 12)
            grok_model = grok_default_model()
            grok_effort = grok_default_effort()
            # Omit --add-dir. Extra directories widen project discovery, and on a
            # large repo that scan dominates startup. Handoff lives in cwd/.relay.
            cmd = [
                binary,
                "--cwd",
                str(cwd),
                "--model",
                grok_model,
                "--always-approve",
                "--permission-mode",
                "bypassPermissions",
                "--prompt-file",
                str(prompt_file),
                "--output-format",
                "json",
                "--verbatim",
                "--no-auto-update",
                "--max-turns",
                str(turns),
            ]
            if grok_effort:
                cmd.extend(["--reasoning-effort", grok_effort])
            if lean:
                cmd.extend(["--no-memory", "--no-subagents", "--no-plan"])
                # Cold profile changes the prompt and tool schema, so it misses the
                # warm prefix cache. Opt in when no Grok process is already hot.
                if grok_cold_lean():
                    if _grok_flag_on(os.environ, "AGENT_RELAY_GROK_NO_WEB"):
                        cmd.append("--disable-web-search")
                    if not _grok_flag_on(os.environ, "AGENT_RELAY_GROK_STOCK_PROMPT"):
                        system_file = out_dir / "grok-lean-system.md"
                        system_file.write_text(GROK_LEAN_SYSTEM_PROMPT, encoding="utf-8")
                        cmd.extend(["--system-prompt-file", str(system_file)])
                    cmd.extend(
                        [
                            "--disallowed-tools",
                            "image_gen,image_edit,image_to_video,reference_to_video,GenerateImage,workflow",
                        ]
                    )
        elif peer == "zcode":
            cmd = [
                *_zcode_cmd_prefix(binary),
                "--cwd",
                str(cwd),
                "--mode",
                "yolo",
                "-p",
                prompt,
            ]
            handoff = packet_dir / "HANDOFF.md"
            if handoff.exists():
                cmd.extend(["--attach", str(handoff)])
            if local_handoff.exists():
                cmd.extend(["--attach", str(local_handoff)])
        elif peer in ("kimi_code", "kimi"):
            peer = "kimi_code"
            cmd = [binary, "-p", prompt]
            # lean: only empty skills-dir + essential add-dir (not whole ~/.agents)
            if lean:
                cmd.extend(["--skills-dir", str(empty_skills)])
            for d in add_dirs:
                cmd.extend(["--add-dir", d])
        elif peer in ("mimo", "mimocode", "mimo_code", "mimo-code"):
            peer = "mimo"
            # mimocode: message MUST come before -f/--file (array would swallow it).
            # Prefer prompt-file content as the sole positional; attach HANDOFF via -f after.
            model = mimo_default_model()
            title = f"agent-relay-{pkt.get('id', 'session')}"
            if marker and "agent-relay" not in (marker or ""):
                title = f"{marker}-{pkt.get('id', 'session')}"[:80]
            # short message points at prompt_file so argv stays small; full text still on disk
            short_msg = (
                f"Read and execute the full handoff prompt at {prompt_file}. "
                f"Also read any attached HANDOFF.md. Do the goal with VERIFY. "
                f"End with one-screen JSON done/files/open/verify."
            )
            cmd = [
                binary,
                "run",
                short_msg,
                "--dir",
                str(cwd),
                "--dangerously-skip-permissions",
                "--title",
                title,
                "-m",
                model,
                "-f",
                str(prompt_file),
            ]
            handoff = packet_dir / "HANDOFF.md"
            if handoff.exists():
                cmd.extend(["-f", str(handoff)])
            if local_handoff.exists() and local_handoff.resolve() != handoff.resolve():
                cmd.extend(["-f", str(local_handoff)])
        elif peer == "dim":
            provider, model_id = split_dim_model(dim_default_model())
            cmd = [
                binary,
                "exec",
                "--provider",
                provider,
                "--model",
                model_id,
                prompt,
            ]
        elif peer == "codex":
            cmd = [
                binary,
                "exec",
                "-C",
                str(cwd),
                "--skip-git-repo-check",
                "-s",
                "workspace-write",
                prompt,
            ]
        elif peer == "doubao":
            cmd = [
                binary,
                "-C",
                str(cwd),
                "--model",
                doubao_default_model(),
                "--effort",
                doubao_default_effort(),
                "--permission-mode",
                "always_allow",
                "--output-format",
                "stream-json",
                "-p",
                prompt,
            ]
        elif peer == "gemlatch":
            cmd = [
                binary,
                "delegate",
                "--task-file",
                str(prompt_file),
                "--workspace",
                str(cwd),
                "--mention",
                gemlatch_default_mention(),
                "--new-chat",
                "--format",
                "json",
            ]
            web_model = gemlatch_default_model()
            if web_model:
                cmd.extend(["--web-model", web_model])
            ui_mode = gemlatch_default_ui_mode()
            if ui_mode:
                cmd.extend(["--ui-mode", ui_mode])
        else:
            cmd = [binary, "-p", prompt]

        if dry_run:
            return InvokeResult(
                peer=peer,
                ok=True,
                exit_code=0,
                cmd=cmd,
                stdout_path="",
                stderr_path="",
                duration_sec=time.time() - t0,
                summary="DRY_RUN: " + " ".join(_cmd_for_log(cmd)),
                error="",
            )

        # ---- async default: spawn job worker, return immediately ----
        if not wait:
            job_id = f"job-{ts}"
            job_path = out_dir / f"{job_id}.json"
            job = {
                "job_id": job_id,
                "status": "queued",
                "peer": peer,
                "cmd": cmd,
                "cwd": str(cwd),
                "packet_dir": str(packet_dir),
                "stdout": str(stdout_path),
                "stderr": str(stderr_path),
                "meta": str(meta_path),
                "prompt_file": str(prompt_file),
                "started_unix": started_unix,
                "marker": marker,
                "visible": visible,
                "timeout": timeout,
                "mode": mode,
                "lean": lean,
            }
            job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (out_dir / "LAST_JOB.json").write_text(
                json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            # worker
            worker = [
                sys.executable,
                "-c",
                (
                    "import sys; sys.path.insert(0, %r); "
                    "from core.invoke import run_async_job; "
                    "raise SystemExit(run_async_job(%r))"
                )
                % (str(Path(__file__).resolve().parent.parent), str(job_path)),
            ]
            logf = out_dir / f"{job_id}.worker.log"
            lf = open(logf, "w", encoding="utf-8")
            proc = subprocess.Popen(
                worker,
                cwd=str(cwd),
                stdout=lf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={**os.environ, "AGENT_RELAY_PACKET": str(packet_dir)},
            )
            job["status"] = "running"
            job["pid"] = proc.pid
            job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (out_dir / "LAST_JOB.json").write_text(
                json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            # mark packet as delegated (async start)
            try:
                pkt2 = dict(pkt)
                pkt2["status"] = "delegated"
                done = list(pkt2.get("done") or [])
                done.append(f"async invoke {peer} started job={job_id} pid={proc.pid}")
                pkt2["done"] = done[-12:]
                save_packet(packet_dir, pkt2)
            except Exception:
                pass
            return InvokeResult(
                peer=peer,
                ok=True,
                exit_code=0,
                cmd=cmd,
                stdout_path=str(stdout_path),
                stderr_path=str(stderr_path),
                duration_sec=time.time() - t0,
                summary=(
                    f"ASYNC_STARTED job={job_id} pid={proc.pid}\n"
                    f"job_file={job_path}\n"
                    f"poll: python3 .../relay_cli.py job-status\n"
                    f"worker_log={logf}"
                ),
                error="",
                session_id="",
                resume_cmd="",
            )

        # ---- sync wait path ----
        proc = _run_subprocess_with_retry(
            peer,
            cmd,
            cwd=str(cwd),
            timeout=timeout,
            env=peer_subprocess_env(peer, packet_dir, lean=lean),
        )
        duration = time.time() - t0
        raw_stdout = proc.stdout or ""
        text_out, grok_sid = _unwrap_peer_stdout(peer, raw_stdout, proc.returncode)
        stdout_path.write_text(raw_stdout, encoding="utf-8")
        stderr_path.write_text(proc.stderr or "", encoding="utf-8")
        summary = text_out.strip()
        if len(summary) > 2000:
            summary = summary[:2000] + "\n…(truncated)"
        meta = {
            "peer": peer,
            "cmd": _cmd_for_log(cmd),
            "exit_code": proc.returncode,
            "duration_sec": duration,
            "prompt_file": str(prompt_file),
            "stdout": str(stdout_path),
            "stderr": str(stderr_path),
            "lean": lean,
            "async": False,
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if peer in ("zcode", "claude", "grok", "kimi_code", "kimi", "mimo") and proc.returncode == 0:
            if peer == "kimi":
                peer = "kimi_code"
            if peer in ("mimocode", "mimo_code", "mimo-code"):
                peer = "mimo"
            session_id, resume_cmd, summary = _surface_session(
                peer=peer,
                cwd=cwd,
                packet_dir=packet_dir,
                started_unix=started_unix,
                marker=marker or "agent-relay",
                stdout=text_out,
                summary=summary,
                visible=visible,
                known_session_id=grok_sid,
            )

        parsed = parse_one_screen_result(text_out)
        vcmd = pkt.get("verify_cmd") or extract_verify_cmd(str(pkt.get("goal") or ""))
        verify = run_verify(vcmd, cwd=cwd)

        # Bounded verification feedback loop: feed specific verify failure back to peer (max 2 retries)
        max_vretries = max(0, min(int(verify_retries or 0), 2))
        verify_attempts = 1
        cur_prompt = prompt
        cur_cmd = cmd
        while (
            verify.get("result") == "fail"
            and verify_attempts <= max_vretries
            and proc.returncode == 0
        ):
            remaining = int(timeout - (time.time() - t0))
            if remaining < 15:
                break
            retry_prompt = _build_verify_retry_prompt(
                str(pkt.get("goal") or ""),
                verify,
                verify_attempts,
                max_vretries,
                remaining,
            )
            (out_dir / f"{peer}-{ts}.retry{verify_attempts}.prompt.md").write_text(
                retry_prompt, encoding="utf-8"
            )
            cur_cmd = _cmd_with_prompt(cur_cmd, cur_prompt, retry_prompt, prompt_file)
            cur_prompt = retry_prompt
            proc = _run_subprocess_with_retry(
                peer,
                cur_cmd,
                cwd=str(cwd),
                timeout=remaining,
                env=peer_subprocess_env(peer, packet_dir, lean=lean),
            )
            duration = time.time() - t0
            raw_stdout = proc.stdout or ""
            text_out, _ = _unwrap_peer_stdout(peer, raw_stdout, proc.returncode)
            stdout_path.write_text(raw_stdout, encoding="utf-8")
            stderr_path.write_text(proc.stderr or "", encoding="utf-8")
            summary = text_out.strip()
            if len(summary) > 2000:
                summary = summary[:2000] + "\n…(truncated)"
            parsed = parse_one_screen_result(text_out)
            verify = run_verify(vcmd, cwd=cwd)
            verify_attempts += 1

        result_path = write_result_json(
            packet_dir,
            peer=peer,
            parsed=parsed,
            verify=verify,
            duration_sec=duration,
            session_id=session_id,
            exit_code=proc.returncode,
        )
        summary = (summary or "") + f"\n[RESULT] {result_path} verify={verify.get('result')}"
        meta["verify"] = verify
        meta["verify_attempts"] = verify_attempts
        meta["result_json"] = str(result_path)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        result = InvokeResult(
            peer=peer,
            ok=proc.returncode == 0,
            exit_code=proc.returncode,
            cmd=cmd,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            duration_sec=duration,
            summary=summary or "(empty stdout)",
            error="" if proc.returncode == 0 else (proc.stderr or "")[:500],
            session_id=session_id,
            resume_cmd=resume_cmd,
        )
        append_invoke_history(packet_dir, result)
        try:
            pkt2 = dict(pkt)
            pkt2["verification"] = [verify]
            mark_packet_delegated(packet_dir, pkt2, result)
        except Exception:
            mark_packet_delegated(packet_dir, pkt, result)
        return result
    except subprocess.TimeoutExpired as e:
        duration = time.time() - t0
        out_s = e.stdout if isinstance(e.stdout, str) else (e.stdout.decode("utf-8", errors="replace") if e.stdout else "")
        err_s = e.stderr if isinstance(e.stderr, str) else (e.stderr.decode("utf-8", errors="replace") if e.stderr else "")
        err_lines = [ln.strip() for ln in err_s.splitlines() if ln.strip()]
        stderr_tail = err_lines[-1][:240] if err_lines else ""
        combined_stderr = (f"{err_s.rstrip()}\n" if err_s.strip() else "") + f"timeout after {timeout}s\n"
        try:
            if stdout_path:
                Path(stdout_path).write_text(out_s or "", encoding="utf-8")
            if stderr_path:
                Path(stderr_path).write_text(combined_stderr, encoding="utf-8")
        except Exception:
            pass
        vcmd = pkt.get("verify_cmd") or extract_verify_cmd(str(pkt.get("goal") or ""))
        friction = [f"timeout after {timeout}s"]
        if stderr_tail:
            friction.append(f"stderr: {stderr_tail}")
        verify = {
            "cmd": vcmd,
            "result": "fail" if vcmd else "skipped",
            "exit_code": 124,
            "stdout": "",
            "stderr": stderr_tail,
            "note": f"timeout after {timeout}s",
        }
        try:
            write_result_json(
                packet_dir,
                peer=peer,
                parsed={"done": [], "files": [], "open": [], "friction": friction, "source": "timeout"},
                verify=verify,
                duration_sec=duration,
                exit_code=124,
            )
        except Exception:
            pass
        err_msg = f"timeout after {timeout}s" + (f" ({stderr_tail})" if stderr_tail else "")
        result = InvokeResult(
            peer=peer,
            ok=False,
            exit_code=124,
            cmd=cmd,
            stdout_path=str(stdout_path) if stdout_path else "",
            stderr_path=str(stderr_path) if stderr_path else "",
            duration_sec=duration,
            summary="",
            error=err_msg,
        )
        try:
            append_invoke_history(packet_dir, result)
            mark_packet_delegated(packet_dir, pkt, result)
        except Exception:
            pass
        return result
    except Exception as e:
        duration = time.time() - t0
        err_peer = peer if "peer" in dir() else "unknown"
        try:
            if stderr_path and not Path(stderr_path).exists():
                Path(stderr_path).write_text(f"{e}\n", encoding="utf-8")
            vcmd = pkt.get("verify_cmd") or extract_verify_cmd(str(pkt.get("goal") or ""))
            write_result_json(
                packet_dir,
                peer=err_peer,
                parsed={"done": [], "files": [], "open": [], "friction": [str(e)], "source": "error"},
                verify={
                    "cmd": vcmd,
                    "result": "fail" if vcmd else "skipped",
                    "exit_code": 1,
                    "note": str(e)[:200],
                },
                duration_sec=duration,
                exit_code=1,
            )
        except Exception:
            pass
        result = InvokeResult(
            peer=err_peer,
            ok=False,
            exit_code=1,
            cmd=cmd,
            stdout_path=str(stdout_path) if stdout_path else "",
            stderr_path=str(stderr_path) if stderr_path else "",
            duration_sec=duration,
            summary="",
            error=str(e),
        )
        try:
            append_invoke_history(packet_dir, result)
        except Exception:
            pass
        return result


def load_packet_dir(path: Path) -> tuple[dict[str, Any], Path]:
    if path.is_file() and path.name == "packet.json":
        return load_packet(path), path.parent
    if (path / "packet.json").exists():
        return load_packet(path / "packet.json"), path
    raise FileNotFoundError(f"no packet.json under {path}")
