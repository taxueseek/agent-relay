"""Wave-2 protocol: verify_cmd, one-screen result.json, fingerprints, delta, routing."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


RESULT_SCHEMA = "agent-relay/result/v1"

# goal 里可写：VERIFY: <shell>  或  验收：...
_VERIFY_RE = re.compile(
    r"(?:VERIFY|验收命令|验收)\s*[:：]\s*(.+?)(?:\n|$)",
    re.I | re.M,
)


def extract_verify_cmd(goal: str, explicit: str = "") -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    m = _VERIFY_RE.search(goal or "")
    if m:
        return m.group(1).strip()
    # heuristic: file path + TOKEN in goal → portable Python check (mac/linux/win)
    token_m = re.search(r"(TOKEN[=:：]\s*|token[=:：]\s*)([A-Za-z0-9_.-]+)", goal or "", re.I)
    path_m = re.search(
        r"("
        r"(?:/Users|/home|/tmp|~|[A-Za-z]:[\\/])[^\s]+?\.(?:md|py|txt|json)|"
        r"docs/[^\s]+?\.(?:md|py|txt|json)|"
        r"\.relay/[^\s]+?\.(?:md|py|txt|json)"
        r")",
        goal or "",
    )
    if token_m and path_m:
        tok = token_m.group(2)
        path = path_m.group(1)
        try:
            from core.paths import portable_file_token_verify

            return portable_file_token_verify(path, tok)
        except Exception:
            return f"test -f {path} && rg -q {json.dumps(tok)} {path}"
    if path_m and re.search(r"(存在|写|Write|创建)", goal or "", re.I):
        path = path_m.group(1)
        # pathlib exists check via python — no Unix test binary required
        import sys as _sys

        code = (
            "from pathlib import Path; "
            f"raise SystemExit(0 if Path({json.dumps(path)}).is_file() else 1)"
        )
        return f"{_sys.executable} -c {json.dumps(code)}"
    return ""


def run_verify(cmd: str, *, cwd: Path, timeout: int = 30) -> dict[str, Any]:
    if not cmd:
        return {"cmd": "", "result": "skipped", "note": "no verify_cmd", "exit_code": None}
    try:
        p = subprocess.run(
            cmd,
            shell=True,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "cmd": cmd,
            "result": "pass" if p.returncode == 0 else "fail",
            "exit_code": p.returncode,
            "stdout": (p.stdout or "")[:500],
            "stderr": (p.stderr or "")[:500],
            "note": "",
        }
    except subprocess.TimeoutExpired:
        return {"cmd": cmd, "result": "fail", "exit_code": 124, "note": "verify timeout"}
    except Exception as e:
        return {"cmd": cmd, "result": "fail", "exit_code": 1, "note": str(e)}


def file_fingerprint(path: str | Path) -> dict[str, Any]:
    p = Path(path).expanduser()
    if not p.is_file():
        return {"path": str(path), "exists": False, "sha256": "", "size": 0, "mtime": None}
    h = hashlib.sha256()
    try:
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        st = p.stat()
        return {
            "path": str(p.resolve()),
            "exists": True,
            "sha256": h.hexdigest()[:16],
            "size": st.st_size,
            "mtime": int(st.st_mtime),
        }
    except Exception as e:
        return {"path": str(path), "exists": False, "sha256": "", "size": 0, "error": str(e)}


def fingerprint_paths(paths: list[str], *, limit: int = 12) -> list[dict[str, Any]]:
    out = []
    for p in paths[:limit]:
        out.append(file_fingerprint(p))
    return out


def parse_one_screen_result(stdout: str) -> dict[str, Any]:
    """Extract one-screen result from callee stdout (JSON block or 三行报告)."""
    text = stdout or ""
    # fenced json
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            if isinstance(data, dict):
                return _normalize_result(data, source="json_fence")
        except json.JSONDecodeError:
            pass
    # bare json line
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{") and "done" in line:
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    return _normalize_result(data, source="json_line")
            except json.JSONDecodeError:
                continue
    # 三行报告 heuristic
    done, files, open_items, friction = [], [], [], []
    for line in text.splitlines():
        s = line.strip()
        if re.match(r"^(做了什么|done)\s*[:：]", s, re.I):
            done.append(re.sub(r"^(做了什么|done)\s*[:：]\s*", "", s, flags=re.I)[:200])
        if re.match(r"^(改了哪些路径|files|路径)\s*[:：]", s, re.I):
            rest = re.sub(r"^(改了哪些路径|files|路径)\s*[:：]\s*", "", s, flags=re.I)
            files.extend([x.strip() for x in re.split(r"[,，;；]", rest) if x.strip()][:8])
        if re.match(r"^(未决|open)\s*[:：]", s, re.I):
            open_items.append(re.sub(r"^(未决|open)\s*[:：]\s*", "", s, flags=re.I)[:200])
        if re.match(r"^(环境问题|friction|blocker)\s*[:：]", s, re.I):
            friction.append(re.sub(r"^(环境问题|friction|blocker)\s*[:：]\s*", "", s, flags=re.I)[:200])
    if done or files or friction:
        return _normalize_result(
            {"done": done, "files": files, "open": open_items, "friction": friction, "verify": "unknown"},
            source="three_line",
        )
    # fallback: first 400 chars as summary
    return _normalize_result(
        {
            "done": [text.strip()[:300]] if text.strip() else [],
            "files": [],
            "open": [],
            "verify": "unknown",
        },
        source="raw_summary",
    )


def _normalize_result(data: dict[str, Any], source: str) -> dict[str, Any]:
    return {
        "schema": RESULT_SCHEMA,
        "done": list(data.get("done") or [])[:12],
        "files": list(data.get("files") or data.get("files_changed") or [])[:20],
        "open": list(data.get("open") or data.get("open_items") or [])[:12],
        "friction": list(data.get("friction") or data.get("blockers") or [])[:12],
        "verify": data.get("verify") or data.get("verification") or "unknown",
        "source": source,
    }


def write_result_json(
    packet_dir: Path,
    *,
    peer: str,
    parsed: dict[str, Any],
    verify: dict[str, Any],
    duration_sec: float,
    session_id: str = "",
    exit_code: int = 0,
) -> Path:
    out = {
        "schema": RESULT_SCHEMA,
        "packet_id": packet_dir.name,
        "peer": peer,
        "exit_code": exit_code,
        "duration_sec": round(duration_sec, 3),
        "session_id": session_id,
        "done": parsed.get("done") or [],
        "files": parsed.get("files") or [],
        "open": parsed.get("open") or [],
        "friction": parsed.get("friction") or [],
        "verify": verify,
        "parse_source": parsed.get("source") or "",
        "created_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    # final verify status: local script wins
    if verify.get("result") in ("pass", "fail"):
        out["status"] = "verified_pass" if verify["result"] == "pass" else "verified_fail"
    elif exit_code == 0:
        out["status"] = "completed_unverified"
    else:
        out["status"] = "failed"
    path = packet_dir / "invoke" / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # also root for easy find
    (packet_dir / "result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def apply_delta_from_previous(
    pkt: dict[str, Any],
    prev: dict[str, Any] | None,
) -> dict[str, Any]:
    """Incremental pack: carry done/rejected, shrink open, mark parent."""
    if not prev:
        pkt["delta"] = {"parent_id": None, "mode": "full"}
        return pkt
    parent_id = prev.get("id")
    prev_done = list(prev.get("done") or [])
    prev_rej = list(prev.get("rejected") or [])
    # merge without dup
    done = list(dict.fromkeys(prev_done + list(pkt.get("done") or [])))[-20:]
    rej = list(dict.fromkeys(prev_rej + list(pkt.get("rejected") or [])))[-20:]
    pkt["done"] = done
    pkt["rejected"] = rej
    # open: prefer new open, drop items already done
    done_set = set(done)
    new_open = [x for x in (pkt.get("open") or []) if x not in done_set][:8]
    pkt["open"] = new_open
    pkt["delta"] = {
        "parent_id": parent_id,
        "mode": "delta",
        "carried_done": len(prev_done),
        "carried_rejected": len(prev_rej),
    }
    # inherit fingerprints for unchanged note
    if prev.get("fingerprints") and not pkt.get("fingerprints"):
        pkt["fingerprints"] = prev.get("fingerprints")
    return pkt


def complexity_route(task: str, present: dict[str, Any]) -> dict[str, str]:
    """Route by intent & complexity: review/debug→grok; trivial→kimi/mimo; hard→claude."""
    t = (task or "").lower()
    review_debug_kw = (
        "review",
        "审查",
        "挑刺",
        "排障",
        "debug",
        "bug",
        "报错",
        "根因",
        "反例",
        "审计",
        "复核",
        "核验",
    )
    trivial_kw = (
        "写文件",
        "两行",
        "一行",
        "token",
        "proof",
        "验收",
        "可见印证",
        "创建文件",
        "rename",
        "typo",
        "改文案",
        "只写",
    )
    hard_kw = (
        "架构",
        "重构",
        "设计",
        "多文件",
        "迁移",
        "并发",
        "安全",
        "性能",
        "全量",
        "协议",
        "插件",
    )
    score = 0
    for k in trivial_kw:
        if k in t:
            score -= 2
    for k in hard_kw:
        if k in t:
            score += 3
    if len(t) < 40:
        score -= 1
    if len(t) > 200:
        score += 1

    # present may be PeerStatus, dict, or bool
    def on(p: str) -> bool:
        v = present.get(p)
        if v is None:
            return False
        if hasattr(v, "present"):
            return bool(v.present)
        if isinstance(v, dict) and "present" in v:
            return bool(v["present"])
        return bool(v)

    if any(k in t for k in review_debug_kw):
        for cand in ("grok", "claude", "kimi_code", "mimo"):
            if on(cand):
                return {
                    "recommended_peer": cand,
                    "reason": "跨家族审查/排障任务，优先原生 Grok Build 防同源盲区",
                    "complexity": "review_debug",
                }

    if score <= -2:
        for cand in ("kimi_code", "mimo", "grok", "claude"):
            if on(cand):
                return {
                    "recommended_peer": cand,
                    "reason": f"trivial 任务 score={score}，优先小成本 peer",
                    "complexity": "trivial",
                }
    if score >= 3:
        for cand in ("claude", "grok", "kimi_code", "mimo"):
            if on(cand):
                return {
                    "recommended_peer": cand,
                    "reason": f"hard 任务 score={score}，优先旗舰/强推理",
                    "complexity": "hard",
                }
    for cand in ("claude", "grok", "kimi_code", "mimo"):
        if on(cand):
            return {
                "recommended_peer": cand,
                "reason": f"medium 任务 score={score}",
                "complexity": "medium",
            }
    return {"recommended_peer": "any", "reason": "无可用 peer", "complexity": "unknown"}


def mode_instruction(mode: str, lean: bool = True) -> str:
    """Goal-oriented mode scope (JSON output contract lives once in build_handoff_prompt)."""
    mode = (mode or "continue").lower()
    if mode == "implement":
        base = "实现模式：保持 diff 聚焦 goal；以 primary 为起点按需读取相关文件，完成并运行 verify_cmd。"
    elif mode == "review":
        base = "审查模式：只读审查，聚焦高信号问题（1-3 条），不改业务代码。"
    elif mode == "fix":
        base = "修复模式：定位根因并做聚焦修复，运行 verify_cmd 验证。"
    else:
        base = "继续模式：按 goal 与 next 推进至完成标准。"
    if lean:
        base += " 回答保持精简。"
    return base
