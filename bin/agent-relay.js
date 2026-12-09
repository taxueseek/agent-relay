#!/usr/bin/env node
/**
 * npx / npm CLI & MCP entry for agent-relay.
 * Requires Python 3.8+ (stdlib only, zero pip dependencies).
 */
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const os = require('os');

function exitCodeOf(code, signal) {
  if (code !== null && code !== undefined) return code;
  const num = (os.constants.signals || {})[signal];
  return typeof num === 'number' ? 128 + num : 128;
}

function resolvePython() {
  if (process.env.AGENT_RELAY_PYTHON) return process.env.AGENT_RELAY_PYTHON;
  if (process.env.PYTHON) return process.env.PYTHON;
  return process.platform === 'win32' ? 'python' : 'python3';
}

const ROOT = path.join(__dirname, '..');
const SCRIPTS = path.join(ROOT, 'scripts');
const PYTHON = resolvePython();
const env = { ...process.env, PYTHONUTF8: process.env.PYTHONUTF8 || '1' };
const argv = process.argv.slice(2);

function runPython(scriptRel, args, stdio = 'inherit') {
  const target = path.join(SCRIPTS, scriptRel);
  if (!fs.existsSync(target)) {
    console.error(`agent-relay: script not found: ${target}`);
    process.exit(1);
  }
  const proc = spawn(PYTHON, [target, ...args], { stdio, env });
  if (stdio !== 'inherit') {
    process.stdin.pipe(proc.stdin);
    proc.stdout.pipe(process.stdout);
  }
  proc.on('error', (err) => {
    console.error(`agent-relay: failed to start Python (${PYTHON}): ${err.message}`);
    console.error('Python 3.8+ is required (stdlib only, no pip install needed).');
    process.exit(1);
  });
  proc.on('exit', (code, signal) => {
    process.exit(exitCodeOf(code, signal));
  });
}

if (argv[0] === '-v' || argv[0] === '--version') {
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'));
    console.log(pkg.version);
  } catch (_) {
    console.log('unknown');
  }
  process.exit(0);
}

if (argv[0] === '-h' || argv[0] === '--help') {
  console.log(`agent-relay — Cross-product AI agent task handoff & delegation

Usage:
  agent-relay                         Start MCP stdio server (default)
  agent-relay mcp                     Start MCP stdio server explicitly
  agent-relay call <tool> [json]      Single-shot MCP tool invocation
  agent-relay envs|peers|workspace|doctor|init ...
  agent-relay goal-lint|plan|pack|resume|bridge|suggest ...
  agent-relay invoke|handoff|delegate|job-status ...
  agent-relay -v, --version           Print version
  agent-relay -h, --help              Show this help

Requirements: Python 3.8+ (stdlib only, zero pip dependencies).`);
  process.exit(0);
}

const CLI_SUBCOMMANDS = new Set([
  'peers', 'models', 'doctor', 'envs', 'workspace', 'pack', 'resume', 'bridge',
  'suggest', 'invoke', 'job-status', 'goal-lint', 'plan', 'handoff',
  'delegate', 'init',
]);

const sub = argv[0];
if (sub === 'call') {
  const tool = argv[1];
  if (!tool) {
    console.error('usage: agent-relay call <tool> [json-args]');
    process.exit(2);
  }
  runPython('mcp_server.py', ['--call', tool, argv[2] ?? '{}']);
} else if (sub && CLI_SUBCOMMANDS.has(sub)) {
  runPython('relay_cli.py', argv);
} else {
  const forwarded = sub === 'mcp' ? argv.slice(1) : argv;
  runPython('mcp_server.py', forwarded, ['pipe', 'pipe', 'inherit']);
}
