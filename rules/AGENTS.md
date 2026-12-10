# Agent Relay — Cross-Agent Delegation & Handoff

When the user asks to delegate a task to another CLI agent (`dim`, `doubao`, `claude`, `codex`, `grok`, `kimi_code`, `mimo`, `gemlatch`), cross-review with a different model family, or hand off / resume work across agent environments:

1. Prefer `agent-relay` MCP tools (`relay_peers`, `relay_plan`, `relay_delegate`, `relay_pack`, `relay_resume`, `relay_job_status`) or `scripts/relay_cli.py` instead of ad-hoc shell invocations.
2. For `dim` delegations, specify `model` as `provider/model_id` (default: `openrouter/meta/muse-ember-1.1:free`); SQLite lock retries are handled automatically.
3. Attach a machine-verifiable `VERIFY:` command for non-trivial code delegations (optionally `--verify-retries 1` to feed specific verify failures back), check `result.json` (including `friction` for env blockers), and keep secrets out of handoff packets.

## Elite Model Routing (Free + Primary)

- **Free / Limited-Free Elite**:
  - `1.1` / `Muse 1.1` (default coding/execution): `dim` -> `openrouter/meta/muse-ember-1.1:free` (reasoning `high`)
  - `hy4-free` (fast Chinese / light reasoning): `dim` -> `magpie/auto/hy4flash-free`
  - `nemotron-550b` (free large reasoning fallback): `dim` -> `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`
  - `flint-free` (Command Code free backup): `dim` -> `commandcode/recursive/flint-v1.1:free`
  - `gemini-web` (Gemini Web quota, 0-token-wait coding subagent): `gemlatch` -> `Pro,Thinking` (requires external `gemlatch` CLI + Developer Mode HTTPS tunnel + Chrome CDP; env `AGENT_RELAY_GEMLATCH_MENTION`, `AGENT_RELAY_GEMLATCH_MODEL`, `AGENT_RELAY_GEMLATCH_UI_MODE`)
- **Primary Subscriptions**:
  - `Step 5` (natural Chinese writing/docs, paired with Gemini): `doubao` -> `person-step-5` (`effort: high`)
  - `Qwen 4 Max` / `M4` / `GLM 5.4` (heavy refactor & complex coding): `doubao` -> `person-qwen4-max` / `person-minimax-m4` / `person-glm-5-4` (`effort: high`), or `dim` -> `commandcode/minimax/minimax-m4`
  - `V4.1 Fast` / `Kimi 3.1 Fast` / `MiMo 2.6 Pro` (fast execution): `dim` -> `commandcode/deepseek/deepseek-v4.1-flash-fast`, `doubao` -> `person-kimi-k3-1-pro-highspeed-261111`, or `mimo` CLI
  - `Grok 4.7` (cross-family code review, adversarial critique & root-cause debugging): native `grok` CLI -> `grok-4.7` (`effort: medium`, default; `--effort high` for deep hunts). Delegate keeps the stock prompt and tool list so a warm Grok process can reuse its prefix cache, and reads `sessionId` from `--output-format json`. `AGENT_RELAY_GROK_LEAN=1` is the cold-start profile. `dim` -> `grok-build/grok-4.7` fallback only

## Plan-then-Delegate Workflow

Main agent analyzes, defines scope + `VERIFY` command, delegates coding/test loops to `dim` (Muse 1.1) or writing/docs to `doubao` (Step 5), then reviews `result.json` and `git diff`.
