"""Peer registry — product-agnostic, aligned with session-digger ENV_REGISTRY."""

from __future__ import annotations

import shutil
import os
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from .paths import discover_sd_root

# Primary first-class peers for this skill
# ZCode 无 CLI invoke，保留在 KNOWN_PEERS 中但降级为非 primary
PRIMARY_PEERS = ("claude", "grok", "kimi_code")

# Mirrors digger ENV_REGISTRY keys (soft sync; doctor warns on drift)
KNOWN_PEERS = (
    "claude",
    "grok",
    "zcode",
    "kimi_code",
    "mimo",
    "codex",
    "workbuddy",
    "trae_cn",
    "dim",
    "doubao",
    "gemlatch",
    "reasonix",
)

PEER_MARKERS: dict[str, list[Path]] = {
    "claude": [Path.home() / ".claude" / "projects"],
    "grok": [Path.home() / ".grok" / "sessions"],
    "zcode": [
        Path.home() / ".zcode" / "cli" / "agents",
        Path.home() / ".zcode" / "cli" / "db" / "db.sqlite",
        Path.home() / ".zcode",
    ],
    "kimi_code": [Path.home() / ".kimi-code" / "sessions"],
    "mimo": [
        Path.home() / ".mimocode" / "bin" / "mimo",
        Path.home() / ".local" / "share" / "mimocode",
        Path.home() / ".mimo" / "projects",
        Path.home() / ".config" / "mimocode",
    ],
    "codex": [Path.home() / ".codex" / "sessions", Path.home() / ".codex"],
    "workbuddy": [Path.home() / ".workbuddy"],
    "trae_cn": [Path.home() / ".trae-cn"],
    "dim": [Path.home() / ".dim" / "memory", Path.home() / ".dim"],
    "doubao": [
        Path.home() / "Library" / "Application Support" / "doubao_cli",
        Path.home() / ".local" / "bin" / "doubao",
    ],
    "gemlatch": [
        Path.home() / ".gemlatch-chrome-profile",
        Path.home() / ".local" / "bin" / "gemlatch",
    ],
    "reasonix": [Path.home() / ".reasonix" / "sessions"],
}

# Optional CLI binaries for L2 (stub probe only in v0.1)
PEER_BINARIES: dict[str, list[str]] = {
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

# App-bundled zcode.cjs is experimental; invoke disabled unless env opt-in.
# Detection still lists presence of ~/.zcode for pack/resume evidence.


@dataclass
class PeerStatus:
    id: str
    present: bool
    evidence: bool
    resume: bool
    pack: bool
    delegate: bool
    primary: bool
    markers_found: list[str]
    binaries_found: list[str]
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _marker_exists(paths: list[Path]) -> list[str]:
    found = []
    for p in paths:
        if p.exists():
            found.append(str(p))
    return found


def digger_env_ids() -> list[str] | None:
    sd = discover_sd_root()
    if not sd:
        return None
    try:
        import sys

        scripts = str(sd / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import echolib  # type: ignore

        reg = getattr(echolib, "ENV_REGISTRY", None) or getattr(echolib, "ADAPTER_REGISTRY", None)
        if isinstance(reg, dict):
            return list(reg.keys())
    except Exception:
        return None
    return None


def probe_peer(peer_id: str) -> PeerStatus:
    markers = PEER_MARKERS.get(peer_id, [])
    found = _marker_exists(markers)
    bins = []
    for b in PEER_BINARIES.get(peer_id, []):
        if shutil.which(b):
            bins.append(b)
    if peer_id == "kimi_code":
        for c in (
            Path.home() / ".kimi-code" / "bin" / "kimi",
            Path.home() / ".local" / "bin" / "kimi-cli",
        ):
            if c.is_file() and os.access(c, os.X_OK):
                bins.append(str(c))
                break
    if peer_id == "mimo":
        for c in (
            Path.home() / ".mimocode" / "bin" / "mimo",
            Path.home() / ".local" / "bin" / "mimo",
        ):
            if c.is_file() and os.access(c, os.X_OK):
                bins.append(str(c))
                break
    if peer_id == "dim" and not bins:
        c = Path.home() / ".local" / "bin" / "dim"
        if c.is_file() and os.access(c, os.X_OK):
            bins.append(str(c))
    if peer_id == "doubao" and not bins:
        c = Path.home() / ".local" / "bin" / "doubao"
        if c.is_file() and os.access(c, os.X_OK):
            bins.append(str(c))
    if peer_id == "gemlatch" and not bins:
        c = Path.home() / ".local" / "bin" / "gemlatch"
        if c.is_file() and os.access(c, os.X_OK):
            bins.append(str(c))
    present = bool(found) or bool(bins)
    # evidence if digger knows it or local markers exist
    digger_ids = digger_env_ids()
    evidence = present and (
        digger_ids is None
        or peer_id in digger_ids
        or peer_id in PRIMARY_PEERS
        or peer_id == "mimo"  # digger 登记为 mimo 根目录；CLI 为 mimocode
    )
    if digger_ids and peer_id in digger_ids and found:
        evidence = True
    # ZCode: pack/resume yes when data dir present; invoke/delegate only if PATH CLI
    # (app-bundled headless is opt-in elsewhere, not advertised as delegate)
    notes = ""
    if not present:
        notes = "not detected on this machine"
    elif peer_id == "zcode" and not bins:
        notes = "sessions OK; invoke 默认关闭（无 PATH CLI）"
    elif peer_id == "mimo" and bins:
        notes = "mimocode CLI (mimo run)"
    elif peer_id == "dim" and bins:
        notes = "dim CLI (dim exec)"
    elif peer_id == "doubao" and bins:
        notes = "doubao CLI (doubao -p)"
    elif peer_id == "gemlatch" and bins:
        notes = "gemlatch CLI (gemlatch delegate -> Gemini Web)"
    return PeerStatus(
        id=peer_id,
        present=present,
        evidence=evidence,
        resume=True,  # any agent can read HANDOFF.md
        pack=present,
        delegate=bool(bins) if peer_id != "zcode" else bool(bins),  # only real PATH zcode
        primary=peer_id in PRIMARY_PEERS,
        markers_found=found,
        binaries_found=bins,
        notes=notes,
    )


def probe_all(include_optional: bool = True) -> list[PeerStatus]:
    ids = list(KNOWN_PEERS) if include_optional else list(PRIMARY_PEERS)
    # merge digger extras
    digger_ids = digger_env_ids() or []
    for d in digger_ids:
        if d not in ids and d != "universal":
            ids.append(d)
    return [probe_peer(i) for i in ids]


def detect_host_peer(cwd: Path | None = None) -> str:
    """Best-effort: which product is hosting the current process."""
    # env hints
    import os

    for key, peer in (
        ("CLAUDE_CODE", "claude"),
        ("CLAUDE_PROJECT_DIR", "claude"),
        ("GROK_SESSION", "grok"),
        ("ZCODE_SESSION", "zcode"),
    ):
        if os.environ.get(key):
            return peer
    # parent process name
    try:
        import psutil  # optional

        p = psutil.Process()
        names = []
        for _ in range(4):
            names.append((p.name() or "").lower())
            p = p.parent()
            if p is None:
                break
        joined = " ".join(names)
        if "claude" in joined:
            return "claude"
        if "grok" in joined:
            return "grok"
        if "zcode" in joined or "z-code" in joined:
            return "zcode"
    except Exception:
        pass
    # fallback: prefer primary present
    for pid in PRIMARY_PEERS:
        st = probe_peer(pid)
        if st.present:
            # grok often used in this workspace; still return first present primary
            return pid
    return "unknown"


def suggest_to_peer(task: str = "", from_peer: str = "") -> dict[str, str]:
    from .result_protocol import complexity_route

    from_norm = (from_peer or "").strip().lower()
    present = {p.id: p for p in probe_all() if p.present}
    other_present = {pid: st for pid, st in present.items() if pid != from_norm}

    # complexity-first routing on peers excluding from_peer
    cr = complexity_route(task, other_present if from_norm else present)
    rec = cr.get("recommended_peer") or "any"
    if rec != from_norm and rec in other_present:
        return {
            "recommended_peer": rec,
            "reason": cr.get("reason") or "",
            "complexity": cr.get("complexity") or "",
        }

    # fallback: prefer delegatable peers first, zcode (pack/resume only) last
    if other_present:
        delegatable_order = ("claude", "grok", "dim", "doubao", "kimi_code", "mimo", "codex")
        for cand in delegatable_order:
            st = other_present.get(cand)
            if st is not None and getattr(st, "delegate", True):
                return {
                    "recommended_peer": cand,
                    "reason": "换环境续跑",
                    "complexity": cr.get("complexity") or "",
                }
        for pid, st in other_present.items():
            if getattr(st, "delegate", False):
                return {
                    "recommended_peer": pid,
                    "reason": "换环境续跑",
                    "complexity": cr.get("complexity") or "",
                }
        cand = "zcode" if "zcode" in other_present else next(iter(other_present))
        reason = "换环境续跑（zcode 仅 pack/resume）" if cand == "zcode" else "换环境续跑（仅 pack/resume）"
        return {
            "recommended_peer": cand,
            "reason": reason,
            "complexity": cr.get("complexity") or "",
        }

    if present:
        return {
            "recommended_peer": next(iter(present)),
            "reason": "仅检测到该 peer",
            "complexity": cr.get("complexity") or "",
        }
    return {"recommended_peer": "any", "reason": "未探测到本地 peer", "complexity": "unknown"}


# Curated elite model presets: free / limited-free elite + primary subscriptions.
# Each entry maps human-friendly aliases to (peer, canonical_model_id, default_effort).
MODEL_PRESETS: tuple[dict[str, Any], ...] = (
    # ---- Free / Limited-Free Elite ----
    {
        "alias": "1.1",
        "aliases": ("1.1", "muse-1.1", "muse1.1", "muse-ember-1.1", "ember-1.1"),
        "tier": "free",
        "peer": "dim",
        "model": "openrouter/meta/muse-ember-1.1:free",
        "effort": "high",
        "role": "主力免费编码、指令遵循与测试循环（默认）",
    },
    {
        "alias": "hy4-free",
        "aliases": ("hy4-free", "hy4flash-free", "hy4"),
        "tier": "free",
        "peer": "dim",
        "model": "magpie/auto/hy4flash-free",
        "effort": "",
        "role": "限免中文快跑、轻量推理与并发分流（经 Magpie）",
    },
    {
        "alias": "nemotron-550b",
        "aliases": ("nemotron-550b", "nemotron-ultra", "nemotron-free"),
        "tier": "free",
        "peer": "dim",
        "model": "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
        "effort": "",
        "role": "限免 550B 开源深度推理兜底",
    },
    {
        "alias": "flint-free",
        "aliases": ("flint-free", "flint-1.1", "flint"),
        "tier": "free",
        "peer": "dim",
        "model": "commandcode/recursive/flint-v1.1:free",
        "effort": "",
        "role": "Command Code 独立免费执行备线",
    },
    # ---- Primary Subscriptions ----
    {
        "alias": "step-5",
        "aliases": ("step-5", "step5", "doubao-step-5"),
        "tier": "primary",
        "peer": "doubao",
        "model": "person-step-5",
        "effort": "high",
        "role": "中文自然写作、文章与文档创作（与 Gemini 搭配）",
    },
    {
        "alias": "qwen4-max",
        "aliases": ("qwen4-max", "qwen-4-max", "qwen4"),
        "tier": "primary",
        "peer": "doubao",
        "model": "person-qwen4-max",
        "effort": "high",
        "role": "高难度算法、复杂架构与硬核重构",
    },
    {
        "alias": "m4",
        "aliases": ("m4", "minimax-m4", "minimax4"),
        "tier": "primary",
        "peer": "dim",
        "model": "commandcode/minimax/minimax-m4",
        "effort": "high",
        "role": "长程多文件工程（1M 上下文 + 深度思考）",
    },
    {
        "alias": "glm-5.4",
        "aliases": ("glm-5.4", "glm54", "glm5.4"),
        "tier": "primary",
        "peer": "doubao",
        "model": "person-glm-5-4",
        "effort": "high",
        "role": "长上下文代码与复杂工程补位",
    },
    {
        "alias": "kimi-3.1-fast",
        "aliases": ("kimi-3.1-fast", "kimi31-fast", "kimi-k3.1-fast"),
        "tier": "primary",
        "peer": "doubao",
        "model": "person-kimi-k3-1-pro-highspeed-261111",
        "effort": "high",
        "role": "高速高质量编码与长文处理",
    },
    {
        "alias": "v4.1-fast",
        "aliases": ("v4.1-fast", "v41-fast", "deepseek-v4.1-fast"),
        "tier": "primary",
        "peer": "dim",
        "model": "commandcode/deepseek/deepseek-v4.1-flash-fast",
        "effort": "",
        "role": "极速代码执行与批量机械修改",
    },
    {
        "alias": "v4.1-flash",
        "aliases": ("v4.1-flash", "v4.1", "v41", "deepseek-v4.1-flash"),
        "tier": "primary",
        "peer": "dim",
        "model": "openrouter/deepseek/deepseek-v4.1-flash",
        "effort": "",
        "role": "中文工程方案细化与均衡推理",
    },
    {
        "alias": "mimo-2.6-pro",
        "aliases": ("mimo-2.6-pro", "mimo26", "mimo-pro"),
        "tier": "primary",
        "peer": "dim",
        "model": "commandcode/xiaomi/mimo-v2.6-pro",
        "effort": "",
        "role": "大输出代码生成与重构",
    },
    {
        "alias": "grok-4.7",
        "aliases": ("grok-4.7", "grok47", "grok-47"),
        "tier": "primary",
        "peer": "grok",
        "model": "grok-4.7",
        "effort": "medium",
        "role": "跨家族代码审查、挑刺与疑难排障（原生 Grok Build，防同源盲区）",
    },
    {
        "alias": "gemini-web",
        "aliases": ("gemini-web", "gemlatch", "gemini-web-pro"),
        "tier": "free",
        "peer": "gemlatch",
        "model": "Pro,Thinking",
        "effort": "",
        "role": "Gemini Web 网页端额度 0-token-wait 编码子代理（需外部 gemlatch CLI + Developer Mode + Chrome CDP）",
    },
)


def _normalize_alias_key(raw: str) -> str:
    return (raw or "").strip().lower().replace("_", "-").replace(" ", "-")


def list_model_presets(tier: str = "") -> list[dict[str, Any]]:
    """Return curated model presets, optionally filtered by tier ('free' or 'primary')."""
    t = (tier or "").strip().lower()
    out: list[dict[str, Any]] = []
    for item in MODEL_PRESETS:
        if t and item["tier"] != t:
            continue
        out.append({
            "alias": item["alias"],
            "tier": item["tier"],
            "peer": item["peer"],
            "model": item["model"],
            "effort": item["effort"],
            "role": item["role"],
        })
    return out


def resolve_model_alias(spec: str, peer: str = "") -> tuple[str, str, str]:
    """Resolve a preset alias into (peer, canonical_model_id, default_effort).

    Matches a preset only when `peer` is empty, 'auto' (case-insensitive), or matches
    the preset's own peer. Otherwise returns (normalized_peer, raw_spec, "") so model
    ids and effort settings never bleed across incompatible peers.
    """
    norm_peer = (peer or "").strip().lower()
    raw = (spec or "").strip()
    if not raw:
        return norm_peer, "", ""
    key = _normalize_alias_key(raw)
    for item in MODEL_PRESETS:
        if key == item["alias"] or key in item["aliases"]:
            if not norm_peer or norm_peer == "auto" or norm_peer == item["peer"]:
                return item["peer"], item["model"], item["effort"]
            return norm_peer, raw, ""
    return norm_peer, raw, ""
