# Agent Relay — Cross-Agent Delegation & Handoff

When the user asks to delegate a task to another CLI agent (`dim`, `doubao`, `claude`, `codex`, `grok`, `kimi_code`, `mimo`), cross-review with a different model family, or hand off / resume work across agent environments:

1. Prefer `agent-relay` MCP tools (`relay_peers`, `relay_plan`, `relay_delegate`, `relay_pack`, `relay_resume`, `relay_job_status`) or `scripts/relay_cli.py` instead of ad-hoc shell invocations.
2. For `dim` delegations, specify `model` as `provider/model_id` (default: `openrouter/meta/muse-ember-1.1:free`); SQLite lock retries are handled automatically.
3. Always attach a machine-verifiable `VERIFY:` command for non-trivial code delegations, and never embed secrets in handoff packets.

## Elite Model Routing (Free + Primary)

- **Free / Limited-Free Elite**:
  - `1.1` / `Muse 1.1` (default coding/execution): `dim` -> `openrouter/meta/muse-ember-1.1:free` (reasoning `high`)
  - `hy4-free` (fast Chinese / light reasoning): `dim` -> `magpie/auto/hy4flash-free`
  - `nemotron-550b` (free large reasoning fallback): `dim` -> `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`
  - `flint-free` (Command Code free backup): `dim` -> `commandcode/recursive/flint-v1.1:free`
- **Primary Subscriptions**:
  - `Step 5` (natural Chinese writing/docs, paired with Gemini): `doubao` -> `person-step-5` (`effort: high`)
  - `Qwen 4 Max` / `M4` / `GLM 5.4` (heavy refactor & complex coding): `doubao` -> `person-qwen4-max` / `person-minimax-m4` / `person-glm-5-4` (`effort: high`), or `dim` -> `commandcode/minimax/minimax-m4`
  - `V4.1 Fast` / `Kimi 3.1 Fast` / `MiMo 2.6 Pro` (fast execution): `dim` -> `commandcode/deepseek/deepseek-v4.1-flash-fast`, `doubao` -> `person-kimi-k3-1-pro-highspeed-261111`, or `mimo` CLI
  - `Grok 4.7` (cross-family code review, adversarial critique & root-cause debugging): native `grok` CLI -> `grok-4.7` (`effort: medium`, default; `--effort high` for deep hunts); `dim` -> `grok-build/grok-4.7` fallback only

## Plan-then-Delegate Workflow

Main agent analyzes, defines scope + `VERIFY` command, delegates coding/test loops to `dim` (Muse 1.1) or writing/docs to `doubao` (Step 5), then reviews `result.json` and `git diff`.
