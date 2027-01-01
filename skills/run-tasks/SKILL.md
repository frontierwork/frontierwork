---
name: run-tasks
description: Run FrontierWork tasks with an agent and read the results. Use when asked to run, evaluate or reproduce one task or all tasks with Claude Code, Codex or another Harbor agent, or when a run stops before the agent starts.
---

# Run FrontierWork tasks

One command checks the machine, builds the image, runs the tasks and prints each verdict.
The key and the gateway address come from the environment; nothing is written to a file.

```bash
# claude-code
export ANTHROPIC_API_KEY=...  ANTHROPIC_BASE_URL=...
bash skills/run-tasks/run.sh claude-code -m <model> -p examples/vibclean-hum

# codex (Core tasks/ or Lite lite/)
export OPENAI_API_KEY=...  OPENAI_BASE_URL=...
bash skills/run-tasks/run.sh codex -m <model> -p tasks
bash skills/run-tasks/run.sh codex -m <model> -p lite

# antigravity-cli (agy)
export GEMINI_API_KEY=...
bash skills/run-tasks/run.sh antigravity-cli -m gemini/<model> -p tasks
```

| Argument | Meaning | Default |
|---|---|---|
| `<agent>` | Harbor agent name; `claude-code`, `codex` and `antigravity-cli` (`agy`) are mounted from `cache/` | required |
| `-m`, `FW_MODEL` | Model name, as the gateway names it | required |
| `-p` | A task directory, or a directory of tasks | `tasks` |
| `-o`, `FW_JOBS` | Where Harbor writes the jobs; keep it outside the repository | `~/frontierwork-jobs/<timestamp>` |
| `-- ...` | Every further argument goes to `harbor run` unchanged | none |

## What the command does

1. Checks Docker (running), Python 3.11+ and Harbor; installs Harbor 0.26.0 with `uv` when it is missing.
2. Checks that the key for the agent is exported.
3. Builds the shared Linux image (Docker caches it after the first build).
4. Probes the gateway from inside a container. A host that reaches the gateway says nothing about a container that does not.
5. Runs `python3 -m frontierwork run <agent> ... -y`, which auto-restores missing runtime payloads (`environment/workspace/` and `tests/data/`) from `cache/data/` or Auto Gated `frontierwork/frontierwork-data` (set `HF_TOKEN`; Manual Gated `frontierwork/frontierwork-reference` holding `solution/files/` and `controls/*/files/` is never accessed for non-oracle agents) and mounts the agent from `cache/`.
6. Prints every `verifier/reward.json` under the jobs directory and exits with the run's exit code.

## Reading the result

Per trial, `<jobs>/<job>/<trial>/` holds `result.json` (the reward and the agent version), `verifier/reward.json` (the verdict and the share of constraints satisfied per group) and `verifier/constraints.json` (one record per constraint with what was measured). Read `constraints.json` to see which constraint failed. Report the agent, its version, the model and the tools with every result.

## Desktop tasks

A task with `interface = "desktop"` can run with Harbor's `computer-1` agent or with an MCP-capable CLI agent (`codex`, `claude-code`, `antigravity-cli`):

```bash
bash skills/run-tasks/run.sh codex -m <model> -p tasks/<task-id>
bash skills/run-tasks/run.sh computer-1 -m <model> -p tasks/<task-id> -- --ak 'extra_tools=["bash"]'
```

When running a local Docker desktop task with an agent from `images/agents.toml`, `python3 -m frontierwork run` automatically mounts `images/desktop/fw-desktop-mcp` read-only, passes `--mcp-config images/desktop/mcp.json` (or `images/desktop/mcp-normalized.json` automatically for Gemini models, which natively ground in `[0, 1000]`), and sets `DISPLAY=:1` so the agent can capture screenshots, batch multi-step GUI sequences, drag/drop, read/write the X11 clipboard, input Unicode/CJK reliably, and focus/tile X11 windows over stdio MCP without modifying the task image. Pass `--mcp-config` yourself to override, set `FW_DESKTOP_COORDS=pixel|normalized` to force a coordinate space, or set `FW_NO_DESKTOP_MCP=1` to disable.

## When it stops early

| Message | Cause and fix |
|---|---|
| `export <KEY> first` | The agent's key is not in the environment |
| `the Docker daemon is not running` | Start Docker Desktop or OrbStack |
| `... times out from a container` | The container cannot complete a TLS handshake with the gateway although the host can, as with a gateway behind a VPN or a proxy. Export `HTTPS_PROXY` (an address on the host is rewritten to `host.docker.internal`) and rerun. The container's `NO_PROXY` lists only local addresses; the `NO_PROXY` of your environment is not inherited. |
| Reconnecting, `stream closed before response.completed` (codex) | The gateway does not serve that model on the Responses protocol. Pick a model it serves there. |
| Retries with no HTTP status (claude-code) | The same network cause as above, or a model the gateway does not serve on the Messages protocol |

The gateway serves some models on one protocol only: `claude-code` speaks Messages, `codex` speaks Responses.

## Do not

- Put a key, a gateway address or a proxy address in a file, in the skill or on a command line.
- Edit `tasks/`, `lite/`, or the image to make a run pass.
