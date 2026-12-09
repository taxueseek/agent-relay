<p align="center">
  <img src="assets/readme/hero.svg" alt="agent-relay — Cross-product AI coding agent task handoff and delegation" width="100%" />
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.zh.md">简体中文</a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#why-agent-relay">Why Agent Relay</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#supported-peers">Supported Peers</a> ·
  <a href="#mcp-tools">MCP Tools</a> ·
  <a href="#cli-reference">CLI</a>
</p>

<p align="center">
  <a href="https://github.com/taxueseek/agent-relay/stargazers"><img src="https://img.shields.io/github/stars/taxueseek/agent-relay?style=social" alt="stars" /></a>
  <a href="https://github.com/taxueseek/agent-relay/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/taxueseek/agent-relay/ci.yml?branch=main&style=flat-square&label=CI" alt="CI" /></a>
  <a href="https://github.com/taxueseek/agent-relay/releases"><img src="https://img.shields.io/badge/version-0.2.0-38bdf8?style=flat-square" alt="version 0.2.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-ISC-6f675e?style=flat-square" alt="ISC license" /></a>
  <a href="#mcp-tools"><img src="https://img.shields.io/badge/MCP-8%20tools-purple?style=flat-square" alt="MCP 8 tools" /></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/python-3.8%2B%20stdlib-34d399?style=flat-square" alt="Python 3.8+ stdlib" /></a>
</p>

> **Part of the AI Coding Agent Enhancement Suite**: [argo](https://github.com/taxueseek/argo) (multi-engine web &amp; evidence search) · [session-digger](https://github.com/taxueseek/session-digger) (cross-agent memory &amp; usage analytics) · **agent-relay** (cross-product task handoff) · [code-gate](https://github.com/taxueseek/code-gate) (deterministic code review gate).

**Agent Relay** lets you hand off or delegate an active coding task across **Antigravity, Claude Code, Codex, Dim, Grok Build, Kimi Code, MiMo, and ZCode** when you hit a rate limit, switch tools, or offload implementation loops to a cheaper/free model — without copy-pasting 50k tokens of raw chat logs.

It packs your **goal, touched files, git diff state, and next steps** into a compact **~1.2 KB `HANDOFF.md` + `packet.json`**, checks file staleness on resume, and enforces falsifiable **`VERIFY:`** acceptance gates.

Python 3.8+ standard library only. Zero pip dependencies.

---

## Quick Start

- **Antigravity Native Plugin (Skill + MCP + Rules)**:
  ```bash
  git clone https://github.com/taxueseek/agent-relay.git ~/.gemini/config/plugins/agent-relay
  ```
- **Claude Code (MCP)**:
  ```bash
  claude mcp add agent-relay -- npx -y agent-relay
  ```
- **Agent Skill (`skills.sh` — Claude Code, Codex, Cursor, Antigravity)**:
  ```bash
  npx -y skills add taxueseek/agent-relay -g --all
  ```
- **Cursor / Windsurf / Cline (`mcpServers` JSON)**:
  ```json
  {
    "mcpServers": {
      "agent-relay": { "command": "npx", "args": ["-y", "agent-relay"] }
    }
  }
  ```
- **CLI Quick Check &amp; Handoff (`npx`)**:
  ```bash
  # 1. Inspect detected agent installations & map current workspace
  npx -y agent-relay envs
  npx -y agent-relay workspace --project .
  npx -y agent-relay peers

  # 2. Harden a vague goal & dry-run routing (0 peer tokens spent)
  npx -y agent-relay goal-lint --goal "Fix login timeout VERIFY: pytest -q tests/test_auth.py"
  npx -y agent-relay plan --task "Fix login timeout" --to codex --action delegate

  # 3. Pack current session when hitting a rate limit
  npx -y agent-relay pack --from auto --goal "Continue fixing login timeout"

  # 4. Resume in another agent (or invoke directly)
  npx -y agent-relay resume latest
  npx -y agent-relay handoff --to kimi_code --visible --goal "Review src/auth.py"
  ```

Optional enhancement: install [session-digger](https://github.com/taxueseek/session-digger) to enrich packed evidence from deep session history (not required; built-in `env_map` + git fallback works standalone).

---

## Why Agent Relay

<p align="center">
  <img src="assets/readme/why-better.svg" alt="Why Agent Relay outperforms copy-pasting transcripts and starting fresh" width="100%" />
</p>

| Capability | Copy-Pasting Chat History | Starting a Fresh Session | Agent Relay |
| :--- | :--- | :--- | :--- |
| **Token Overhead** | 30k–80k noisy tokens | High re-discovery cost | **~1.2 KB `HANDOFF.md`** (`short` \| `medium` budget) |
| **Staleness Safety** | Blind to edits made since chat | Blind to prior decisions | **File fingerprints &amp; git delta check** on `resume` |
| **Goal Clarity** | Ambiguous freeform prompt | Re-explained from scratch | **`goal-lint` + `VERIFY:`** falsifiable shell contract |
| **Dry-Run Routing** | None | None | **`plan`** validates peer &amp; risk at **0 peer tokens** |
| **Execution Mode** | Manual copy-paste | Manual terminal launch | **Silent async** or **`--visible`** terminal resume + `result.json` |
| **Machine Portability** | Breaks on different paths | Manual setup | **Dynamic `env_map`** re-binds paths on any machine |

---

## How It Works

<p align="center">
  <img src="assets/readme/workflow.svg" alt="Agent Relay trust loop: envs and workspace, goal-lint and plan, pack, resume or invoke and VERIFY" width="100%" />
</p>

Recommended trust loop:

```text
workspace / peers → goal-lint → plan (0 tokens) → pack or handoff → job-status / VERIFY
```

1. **Discover (`envs`, `workspace`)**: Built-in `core/env_map.py` probes local agent data directories across macOS, Linux, and Windows without hardcoding user paths.
2. **Harden (`goal-lint`, `plan`)**: Turns ambiguous requests into testable contracts (`VERIFY: <shell cmd>`) and dry-runs peer selection before spending tokens.
3. **Pack (`pack`)**: Generates `~/.agents/relay/<project-slug>/<packet-id>/packet.json` and `HANDOFF.md` (`agent-relay/v1` schema).
4. **Resume or Delegate (`resume`, `handoff`, `delegate`, `job-status`)**: Either prints a clean inject block for any tool, or invokes peer CLIs asynchronously / visibly (`--visible` opens Ghostty or Terminal) and collects a structured `result.json` receipt.

---

## Supported Peers

| Peer | Evidence `pack` | CLI `invoke` / `delegate` | Notes |
| :--- | :---: | :---: | :--- |
| **Claude Code** | Yes | Yes | First-class peer |
| **Grok Build** | Yes | Yes | First-class peer |
| **Kimi Code** | Yes | Yes | Requires `kimi` CLI |
| **MiMo** | Yes | Yes | Uses `mimo run` (`AGENT_RELAY_MIMO_MODEL`) |
| **Codex** | Yes | Yes* | Enabled when Codex CLI is detected |
| **ZCode** | Yes | Off by default | `pack`/`resume` supported; experimental `AGENT_RELAY_ENABLE_ZCODE_INVOKE=1` |

\* For large multi-agent Codex fleet DAGs, use a dedicated fleet orchestrator; `agent-relay` stays focused on fast cross-product handoffs and single-peer delegation.

---

## MCP Tools

Start the stdio MCP server with `npx -y agent-relay` (or run single-shot via `npx -y agent-relay call <tool> '<json>'`):

| Tool | Purpose | Key Parameters |
| :--- | :--- | :--- |
| `relay_envs` | Scan local agent installs &amp; map workspace dirs | `cwd` |
| `relay_peers` | Probe peer readiness &amp; suggest target peer/pattern | `task` |
| `relay_goal_lint` | Harden rough prompt into a `VERIFY:` contract | `goal`, `verify_cmd`, `mode`, `to_peer` |
| `relay_plan` | Zero-token dry-run route &amp; risk check | `task`, `to_peer`, `action`, `mode`, `cwd` |
| `relay_pack` | Pack session, git state &amp; files into `HANDOFF.md` | `goal`, `from_peer`, `to_peer`, `budget`, `lint_goal`, `cwd` |
| `relay_resume` | Load `latest` or specific packet with staleness check | `packet_id`, `cwd` |
| `relay_job_status` | Poll async `handoff` / `delegate` job &amp; `VERIFY` state | `packet_id`, `cwd` |

---

## CLI Reference

```bash
# Environment & health checks
python3 scripts/relay_cli.py doctor
python3 scripts/relay_cli.py envs
python3 scripts/relay_cli.py workspace --project /path/to/repo --json

# Delegate with acceptance verification
python3 scripts/relay_cli.py delegate --to claude \
  --task "Add smoke test in tests/test_auth.py VERIFY: pytest -q tests/test_auth.py" \
  --mode implement

# Cross-peer alignment & status
python3 scripts/relay_cli.py bridge "auth timeout"
python3 scripts/relay_cli.py job-status --packet latest --json
```

See [README.zh.md](README.zh.md) for the complete Chinese guide, collaboration pattern cards (`trust_loop`, `fresh_context_review`, `hedged_race`, `quota_handoff`), and optional environment variables.

---

## Security &amp; Discipline

- **Never write secrets into packets**: Do not pass API keys or tokens inside `--goal` or `--extra`.
- **Files and git are the source of truth**: `packet.json` is navigation; `resume` always warns if touched files changed on disk.
- **Anti-overbuild**: For 2-line fixes, run a single short `pack` or single-peer `delegate` rather than spawning multi-peer fleets.

---

## License

[ISC](LICENSE)

---

<p align="center">
  <sub>agent-relay v0.2.0 · Skill + Native AGY Plugin · Zero Pip Dependencies · Verified Handoffs</sub>
</p>
