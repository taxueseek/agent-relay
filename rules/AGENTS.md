# Agent Relay — Cross-Agent Delegation & Handoff

When the user asks to delegate a task to another CLI agent (`dim`, `claude`, `codex`, `grok`, `kimi_code`, `mimo`), cross-review with a different model family, or hand off / resume work across agent environments:

1. Prefer `agent-relay` MCP tools (`relay_peers`, `relay_plan`, `relay_delegate`, `relay_pack`, `relay_resume`, `relay_job_status`) or `scripts/relay_cli.py` instead of ad-hoc shell invocations.
2. For `dim` delegations, specify `model` as `provider/model_id` (default: `openrouter/meta/muse-ember-1.1:free`); SQLite lock retries are handled automatically.
3. Always attach a machine-verifiable `VERIFY:` command for non-trivial code delegations, and never embed secrets in handoff packets.

## Dim Model Aliases

- `1.1` / `Muse 1.1` -> `openrouter/meta/muse-ember-1.1:free` (default)
- `V4.1` / `V4.1 Flash` -> `openrouter/deepseek/deepseek-v4.1-flash`

## Plan-then-Delegate Workflow

Main agent analyzes, defines scope + `VERIFY` command, delegates implementation/test loops to `dim` (Muse 1.1), then reviews `result.json` and `git diff`.
