---
name: sync-data
description: Upload external FrontierWork task payloads to Hugging Face (AGI4Next/FrontierWork-Data) as .tar.zst bundles via HF Pull Requests, and publish the HF dataset card. Every upload to AGI4Next/FrontierWork-Data MUST follow this skill.
---

# Upload FrontierWork task data to Hugging Face

Task definitions, constraints, grading scripts, `admission.json` and `data.json` live in GitHub (`AGI4Next/FrontierWork`). Heavy payloads listed in `data.json` live in Hugging Face (`AGI4Next/FrontierWork-Data`, override with `FW_HF_REPO`).

**Division of responsibility (single source of truth):**

- **Packing, local caching (`cache/data/`) and downloading/restoring** live in `frontierwork` (`python3 -m frontierwork save`, `restore`, `run`, `admit`, `export`), using the Python standard library only.
- **Uploading to Hugging Face (`push`) and publishing the HF dataset card (`publish-meta`)** live in `skills/sync-data/sync.py`.

**Mandatory policy**: Every upload to `AGI4Next/FrontierWork-Data` **must** go through `skills/sync-data/sync.py push`. Uploading loose unpacked directories, pushing directly to `main` during review, or uploading files absent from `data.json` is forbidden.

## Archive layout on Hugging Face

```text
AGI4Next/FrontierWork-Data/
├── README.md                     # Usage, policy, and task table
├── AGENTS.md                     # Mandatory rules for coding agents
├── CLAUDE.md                     # @AGENTS.md
├── skills/sync-data/             # Canonical copy of this skill and sync.py
└── <task-id>/
    ├── runtime.tar.zst           # environment/workspace/ + tests/data/  (all files needed to evaluate agents)
    ├── admit.tar.zst             # solution/files/ + controls/*/files/   (only needed for oracle and admit review)
    └── manifest.json             # mirror of data.json + archive sha256 and byte sizes
```

Why two archives:

- **Agent evaluation** only needs GitHub + `runtime.tar.zst`. `python3 -m frontierwork run` (and `skills/run-tasks/run.sh`) automatically downloads and verifies `runtime.tar.zst` into `cache/data/` and restores `environment/workspace/` and `tests/data/`. Reference solutions and controls are never downloaded for non-oracle runs.
- **Maintainers and reviewers** restore both `runtime.tar.zst` and `admit.tar.zst` (`python3 -m frontierwork restore tasks/<task-id> --rev refs/pr/<N>`) to replay `oracle`, `nop` and every admission control.
- Deterministic `.tar.zst` preserves Unix executable bits (`0o111`) checked by `frontierwork/data.py`, strips `.DS_Store` and `__pycache__`, and avoids committing thousands of loose files to Hugging Face.

## Authentication

Export an **`AGI4Next` organization access token** with access to `AGI4Next/FrontierWork-Data` (or log in once with `hf auth login`):

```bash
export HF_TOKEN=...
```

Never commit a token, write it into a repository file or pass it on a command line (`repo-no-secrets` refuses `hf_...` tokens).

## 5-stage contribution workflow (GitHub + HF PR)

1. **`1-Domain准备中` (Domain Contributor)**
   Prepare the raw workspace, natural request, finished result and rejection criteria under `raw_tasks/`. Do not upload raw files to Hugging Face.

2. **`2-Core审核实现中` (Core Contributor)**
   Package the task, pass `admit --docker`, run `save` and `check`, then open an **HF Pull Request** (`push` creates a PR by default, leaving HF `main` untouched):

   ```bash
   python3 -B -m frontierwork admit --docker tasks/<task-id>
   python3 -B -m frontierwork save tasks/<task-id>
   python3 -B -m frontierwork check
   HF_TOKEN=... python3 -B skills/sync-data/sync.py push tasks/<task-id>
   ```

   Open the GitHub PR with the lightweight task files (`data.json`, `admission.json`, `[metadata].release = "candidate"`) and fill the printed HF PR reference (`refs/pr/<N>`) into the PR template.

3. **`3-待Domain验收` (Domain Contributor)**
   Review `instruction.md`, `README.md`, `tests/constraints.toml` and `admission.json` on GitHub. If revisions are needed, return to stage 2 and push updates to the same GitHub PR and HF PR.

4. **`4-待Author终审` (Author / Maintainer)**
   Restore the candidate payload from the HF PR revision, verify full `sha256` parity against `data.json`, and replay `admit --docker` and `check`:

   ```bash
   HF_TOKEN=... python3 -B -m frontierwork restore tasks/<task-id> --rev refs/pr/<N>
   python3 -B -m frontierwork admit --docker tasks/<task-id>
   python3 -B -m frontierwork check
   ```

   Merge in strict order:
   1. Merge the **HF Pull Request** into `AGI4Next/FrontierWork-Data` `main` (and run `publish-meta --direct` to refresh the HF task table).
   2. Set `[metadata].release = "admitted"` in `tasks/<task-id>/task.toml` and merge the **GitHub Pull Request**.

5. **`5-已Merged`**
   GitHub `main` and HF `main` are locked together by the tree SHA-256 digests in `data.json`.

## Commands

```bash
# Pack locally into cache/data/ and write data.json + .gitignore
python3 -B -m frontierwork save tasks/<task-id>

# Restore runtime payloads only (evaluation) or full payloads from an HF PR (review)
HF_TOKEN=... python3 -B -m frontierwork restore tasks --runtime-only
HF_TOKEN=... python3 -B -m frontierwork restore tasks/<task-id> --rev refs/pr/<N>

# Upload a task as an HF Pull Request (mandatory contributor path)
HF_TOKEN=... python3 -B skills/sync-data/sync.py push tasks/<task-id>

# Maintainer-only: update README.md, AGENTS.md, CLAUDE.md and skills/sync-data on HF
HF_TOKEN=... python3 -B skills/sync-data/sync.py publish-meta --direct
```

## Strictly forbidden

- Uploading loose unpacked directories (`environment/`, `solution/`, `tests/`, `controls/`) directly to `AGI4Next/FrontierWork-Data`.
- Pushing directly to HF `main` without maintainer admission (`--direct` is maintainer-only).
- Packing directories absent from `data.json` or skipping `sha256` verification.
- Committing `HF_TOKEN`, credentials or absolute host paths anywhere in either repository.
