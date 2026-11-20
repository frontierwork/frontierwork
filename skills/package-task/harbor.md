# Running in Harbor

A FrontierWork task directory is a Harbor multi-step task as it stands. No
conversion step exists: `harbor run -p tasks/<task-id>` runs it. The format
was checked against Harbor 0.26.0.

## How the pieces map

| FrontierWork | Harbor |
|---|---|
| Stage | One `[[steps]]` entry and its `steps/<name>/` directory |
| Message | `steps/<name>/instruction.md` |
| Files arriving with an event | `steps/<name>/workdir/`, uploaded into the agent's working directory before the step |
| Working directory | `/workspace`, declared in `artifacts` |
| Environment | `environment/Dockerfile`, which starts from a FrontierWork base image |
| Constraint checking | The step verifier: `steps/<name>/tests/test.sh` calls `/tests/grade.py --stage <name>` |
| Constraint definitions | Root `tests/`, uploaded to `/tests` in the verifier's container |
| Reference | `steps/<name>/solution/solve.sh`, run by the `oracle` agent |
| Controls | Not a Harbor concept; `frontierwork export` turns each into a task the `oracle` agent replays |
| Score | `reward` in `/logs/verifier/reward.json` at the last step |

## Before the first run

```bash
python3 -m frontierwork base
```

This builds the two base images, `localhost/frontierwork/linux-shell:24.04-r2`
and `localhost/frontierwork/linux-desktop:24.04-r2`, on the machine whose
Docker daemon will build the tasks. Harbor builds a task image from its
`environment/Dockerfile` and expects the base to be there; without it the
build stops at `FROM`. Harbor environments that build on a remote machine
need the bases in a registry that machine can pull from, which the repository
does not provide yet.

## What Harbor does with a task

For each step in order, Harbor uploads `workdir/` into `/workspace`, gives the
agent `instruction.md`, and waits for the agent to finish. It then collects
`/workspace` as an artifact, starts a clean container from the same image,
replaces that container's `/workspace` with the collected one, uploads
`tests/` to `/tests`, and runs the step's `test.sh`. The grading files never
enter the agent's container, and nothing the agent left running or installed
outside `/workspace` reaches the verifier.

All steps run whatever the earlier verdicts were. The trial's reward is the
last step's.

## Settings a task must keep

`validate` enforces these in `task.toml`:

```toml
multi_step_reward_strategy = "final"   # the score is the last stage's verdict
artifacts = ["/workspace"]             # how the working directory reaches the verifier

[task]
name = "frontierwork/<task-id>"

[verifier]
environment_mode = "separate"          # constraints are checked in a clean container
```

- No `min_reward` on a step: a failed stage does not stop the run, as it did
  not stop the person.
- No `tests/Dockerfile` and no `[verifier.environment]` image: the verifier
  uses the task's own image.
- No `workdir/setup.sh`: events release plain files.

Set `[agent].timeout_sec` and `[verifier].timeout_sec` per stage from what the
work needs; `[environment]` holds the CPU, memory and storage the toolchain
needs. `[metadata]` carries the FrontierWork fields (`field`, `origin`,
`expert_hours`, `toolchain`, `interface`, `release`), which Harbor stores and
ignores.

Harbor's optional `root-agent` lint rule asks for a non-root agent user.
FrontierWork tasks leave the agent as root, as on a person's own machine; the
separate verifier is what keeps grading out of its reach.

## Checks before a pull request

```bash
harbor lint tasks/<task-id>                                   # prints no finding
harbor run -p tasks/<task-id> -a oracle -o <jobs> --job-name oracle -y   # reward 1
harbor run -p tasks/<task-id> -a nop    -o <jobs> --job-name nop -y      # reward 0
```

To have Harbor replay every admission run, export them and judge the jobs:

```bash
python3 -m frontierwork export tasks/<task-id> --run all -o <export-dir>
harbor run -p <export-dir> -a oracle -o <jobs> --job-name controls -y
python3 -m frontierwork admit tasks/<task-id> --harbor <jobs>/nop <jobs>/controls
```

`export` writes one task per run, named `<task-id>-as-<run>`, with each
stage's `solution/` replaced by what that run submits. `admit --harbor` reads
`steps/<stage>/verifier/constraints.json` from each trial and applies the
admission rules to Harbor's own verdicts. Keep `<jobs>` and `<export-dir>`
outside the repository.

## Running an agent

```bash
harbor run -p tasks -a <agent> -m <model> -o <jobs>           # every task
harbor run -p tasks/<task-id> -a <agent> -m <model> -o <jobs> # one task
```

Per trial, Harbor writes `result.json` (final reward and one entry per step)
and, per step, `steps/<stage>/verifier/reward.json` and `constraints.json`.
Read `constraints.json` to see which constraint failed and what was measured.

A task with `interface = "desktop"` needs an agent that can operate a
desktop. Harbor's `computer-1` agent starts Xvfb, XFCE and Chromium inside the
task's container, sends the model screenshots and turns its actions into
`xdotool` input; the `extra_tools` option adds a shell in the same container, which a
FrontierWork run needs:

```bash
harbor run -p tasks/<task-id> -a computer-1 -m <model> --ak 'extra_tools=["bash"]' -o <jobs>
```

A custom agent is passed by import path (`-a module.path:ClassName`). An agent
with a shell only may run a desktop task as well; report which agent and which
tools were used with any result.

Checked on Harbor 0.26.0 with a scripted agent and no model: a two-step task
built on the `linux-desktop` base, whose first step was done in a desktop
editor through `xdotool` and whose second step was done through the shell
tool, passed both steps in the separate verifier. `computer-1` has not been run with a model on a FrontierWork task.

The working directory always carries over between stages. Whether the agent
also keeps its conversation is a run setting (`--resume-trajectory`, for
agents that support it); report which was used with any result.
