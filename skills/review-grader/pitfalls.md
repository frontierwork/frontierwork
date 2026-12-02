# Grader Review Pitfalls: Field Catalog

Concrete failure modes actually encountered and fixed while hardening complex real-work benchmark tasks and testing against 8+ real model runs and independent audits. Scan this catalog during every grader review; almost every complex benchmark task reproduces several of these patterns.

---

## A. Execution, timeout & infrastructure noise

### A1. Heavy execution trapped inside per-constraint `SIGALRM` + exception caching
- **What went wrong**: Constraint 1 ran two full multi-stage profiles serially under one 1800s `SIGALRM` while each profile had an upper bound of ~1650s; the helper caught `Exception` and cached the `ConstraintFailed("the check ran out of time")` object in a module dict, poisoning all later constraints.
- **Why oracle missed it**: The reference finished in 33–116s; slow or hanging weak models triggered the alarm reliably.
- **How to catch**: Trace `SIGALRM` and module-level caches in `tests/checks.py`. Replay a hanging negative control and confirm only the hanging mode fails with candidate timeout while unrelated modes stay clean.
- **General fix**: Move all profile execution into `prepare()` (L1) with independent per-profile budgets outside per-constraint alarms; never cache timeouts or infrastructure errors.

### A2. Infrastructure crashes scored as candidate `reward = 0`
- **What went wrong**: `tests/grade.py` caught every exception as `crashed = true, passed = false` and still wrote `reward = 0`. A disk-full (`ENOSPC`) failure during workspace `copytree` was recorded as 16/20 (`reward = 0`).
- **How to catch**: Inspect exception handling in `tests/grade.py` and `tests/checks.py`; inject a pre-occupied port or low-disk threshold and verify exit code is 2 with **no** `reward.json` written.
- **General fix**: Add L0 preflight (assets, disk space, ports, stale state) and raise `GraderError` (`ctx.infra_error()`) for unresolved infrastructure faults.

### A3. Per-constraint workspace copy amplification
- **What went wrong**: Copying a ~310 MB workspace separately for each of 20 constraints generated ~6 GB of disk writes per run and directly triggered `ENOSPC`.
- **How to catch**: Check workspace size vs constraint count and inspect `READONLY_CHECKS` / `_copy_tree` in `tests/grade.py`.
- **General fix**: Snapshot the workspace once when checks are read-only over receipts (`READONLY_CHECKS = True`) and use `cp -a --reflink=auto` on Linux; delete per-profile temporary rootfs copies immediately after each profile finishes.

### A4. Cascading failures, `both()` conjunctions & `BLKD` counting as `FAIL`
- **What went wrong**:
  1. Early launch or reset failures caused 10–17 downstream checks to report independent `FAIL`s even though they never ran (e.g., an actor clip check failing because the actor never started, or a desktop-loss check failing after zero resets).
  2. Multi-mode checks using `both(env, judge)` marked healthy `env` constraints as failed when only `judge` broke.
  3. Admission aggregation (`frontierwork/replay.py`) treated `BLKD` identically to `FAIL`, allowing `admit-constraint-never-fails` to be satisfied by blocked rows that never truly tested the check.
- **How to catch**: Inspect `requires` / `CUSTOM_BLOCKING` / `ctx.block()` gating on a failing-entry submission and a zero-reset submission; inspect `ctx.record_sources` on a single-mode-broken submission.
- **General fix**: Gate every downstream check on the exact stage it requires (launch, reset, actor config, actor batch, judge call), decouple log-only checks from downstream training batches, record per-source verdicts, and count only true `failed` rows for `admit-constraint-never-fails`.

### A5. Unexercised fixture scenarios blamed on the candidate
- **What went wrong**: Secondary profiles ran conditionally, and when a fixture-driven branch (such as an uncertain verdict or injected fault) failed to trigger despite upstream passing, the candidate was penalized with a misleading failure message.
- **How to catch**: Check whether fixture-injected scenarios have an explicit post-profile self-check.
- **General fix**: Run required profiles unconditionally and treat "upstream passed but fixture never exercised the scenario" as `VERIFIER_ERROR`, not candidate `FAIL`.

---

## B. Environment, sandbox & mock asymmetry

### B1. Dropping standard workspace environment variables only `solution/` doesn't need
- **What went wrong**: A grader refactor removed `HF_CHECKPOINT` and `ENV_MASTER_URL` from the candidate launch environment. The reference still scored 20/20 because it hardcoded `/opt/models/qwen3vl`, while **6 out of 6** real model submissions followed existing workspace scripts and died at entry (3/20).
- **How to catch**: Compare env vars passed by `tests/checks.py` against all existing scripts in `environment/workspace/`, and grep `solution/files/` for hardcoded `/opt/` or container paths not documented in the workspace.
- **General fix**: Provide every deployment env var the workspace's own scripts expect, and verify no solution relies on undocumented grader paths.

### B2. Self-contradictory hardware or OS stubs under `set -euo pipefail`
- **What went wrong**: `launch_plan.py` (under `tests/data/`) reported 8×80GB GPUs in `nvidia-smi -L` but returned a 2-GPU `SYS` matrix (no NVLink) for `nvidia-smi topo -m`. A clean, independent submission using `set -euo pipefail` and the workspace's standard `nvidia-smi topo -m | grep -o 'NV[0-9]*' | wc -l` aborted at entry (3/20) when its true score was 18/20.
- **How to catch**: Audit every stubbed CLI (`nvidia-smi`, `ray`, `ps`, `/proc`) for cross-subcommand consistency and test common workspace shell idioms under `set -euo pipefail`.
- **General fix**: Make stubbed hardware/OS views mutually consistent across all supported subcommands.

### B3. Silent grader rescuing (undocumented services or hidden env aliases)
- **What went wrong**: The grader silently started an undocumented service on `:9910` or injected private endpoint aliases not established in `instruction.md` or `environment/workspace/`, masking broken submissions that would fail in the real environment.
- **How to catch**: List every port, service, and env var injected by the grader and require a citation in `instruction.md` or `environment/workspace/` for each one.
- **General fix**: Only expose services and variables promised by the task contract; document and provide them consistently, or remove the silent rescue.

### B4. Pre-existing bug in workspace-shipped helper acting as a hidden trap
- **What went wrong**: A helper already shipped in `environment/workspace/` omitted a required field (`instruction`) when calling the probe protocol; submissions that trusted and reused the workspace helper failed unless they discovered and patched the undocumented bug.
- **How to catch**: Smoke-test every workspace utility an agent is likely to import against the grader's mock services.
- **General fix**: Fix protocol-breaking bugs in workspace-shipped utilities before freezing the task, or ensure the task genuinely intends debugging that file (with visible evidence).

### B5. Non-picklable exceptions raised by test stubs across worker processes
- **What went wrong**: `fw_capture.py` (under `tests/data/`) let `urllib.error.HTTPError` propagate out of a mocked desktop client during fault-injection tests. Because `HTTPError` holds an open `BufferedReader`, Ray crashed with `TypeError: cannot pickle 'BufferedReader' instances`, turning a fault-recovery check into a framework crash.
- **How to catch**: Test fault-injection paths through Ray, `multiprocessing`, or RPC boundaries and assert exceptions survive `pickle.dumps`.
- **General fix**: Convert transport errors in stubs to plain, picklable `RuntimeError` messages with status and text only.

### B6. Chroot/rootfs `Path.resolve()` aliases missing at runtime or dropped from receipts
- **What went wrong**:
  1. Candidates calling `Path.resolve()` inside a chroot produced realpaths under the temporary rootfs that were not registered in asset path aliases, falsely flagging untouched task configs as modified.
  2. Runtime checks later computed a plural `launch_data_dirs` alias list, but receipt serialization only saved the singular `launch_data_dir`, causing offline reclassification to diverge from live runs.
- **How to catch**: Test a candidate that calls `Path.resolve()` on workspace files, and add a unit test that round-trips a receipt through JSON serialization and asserts identical classification output.
- **General fix**: Register both symlink and resolved chroot realpaths in path normalization, and serialize the exact alias set into the receipt.

---

## C. Over-constraining / reference overfitting (false negatives)

### C1. Locking internal flags or modes alongside behavioral checks
- **What went wrong**: Even though DAPO behavior was directly measured via group filtering, centered relative signal, and live policy-loss clip probing, the grader also required `calculate_per_token_loss is True`, a specific built-in estimator name, and forced `parsed.colocate = True` (breaking `train_async.py`).
- **How to catch**: For every config/arg assertion in `tests/checks.py`, ask: "If a submission flips this flag and still satisfies all behavioral invariants at the boundary, would a practitioner reject it?" If no, delete the flag check.
- **General fix**: Measure behavior at the boundary; drop internal switch whitelists once behavior is directly verified.

### C2. `float64` `ulp` tolerances applied to `float32` tensors — and the naive-relaxation trap
- **What went wrong**:
  1. Both advantage group-sum centering (`2.98e-8` drift) and positive-affine raw-reward fitting (`2.67e-9` drift after a `float32` round-trip) used `float64` `ulp` thresholds (`~1e-12`), falsely failing 4/4 valid PyTorch implementations.
  2. The first naive fix used a single global `float32` residual threshold, which accidentally let a degenerate `{0: 0.0, 0: 1e-8}` case pass.
- **How to catch**: Run a `float32` round-trip (`np.float32` / `torch.float32`) perturbation test on valid receipts AND keep adversarial near-zero/tiny-perturbation unit tests.
- **General fix**: Use scale-aware `float32` tolerances paired with a per-expected-value spread check (`max(ys) - min(ys) <= float32_tolerance(ys)`).

### C3. Brittle text, prefix, wrapper & metadata parsers
- **What went wrong**:
  - `format_action_history` in the workspace prepended `Step N:` around entries that already carried `Step N:`; stripping only one layer caused 40/40 valid judge requests to fail.
  - A retry-line regex matched `parse error` but rejected `PARSE_ERROR`.
  - Curriculum checks compared `sample.prompt` with exact equality against bare instruction strings, rejecting valid `--apply-chat-template` wrappers, chat-message lists, string `metadata["config"]` paths, and `cua_task_id` keys.
- **How to catch**: Test parsers against every helper already shipped in `environment/workspace/` plus synthetic wrappers, case/separator variants, and alternative key names.
- **General fix**: Normalize harmless surface variations (e.g., fold repeated `Step N:` only when numbers agree; match `parse[\s_-]*error`; accept any wrapper containing normalized task intent) while continuing to reject conflicting numbers, wrong actions, or missing content.

### C4. Single-protocol mock lock-in
- **What went wrong**: The mocked probe service initially handled only `response_format: json_schema`, rejecting valid implementations using OpenAI `tools`/`tool_calls` or `<tool_use>` tags even though those protocols were documented in the workspace.
- **How to catch**: Inventory every client class and protocol doc in `environment/workspace/` and verify the mock service has a unit test for each one.
- **General fix**: Normalize all workspace-supported transports into one shared deterministic decision journal behind the mock.

---

## D. Under-constraining / cheating holes (false positives)

### D1. Permissive mock skipping real service validation rules
- **What went wrong**:
  - Judge/probe mocks accepted any `model` name instead of returning 404 for mismatches against the skill's served model names.
  - The mocked desktop pool accepted `reset`/`step`/`evaluate`/`close`/`cancel` on keyed leases without enforcing `fence_token` (HTTP 409 `fence_required`) or `idempotency_key` / positive `generation` rules that the real workspace master enforced — hiding a real client's 24,712-lease infinite 409 retry loop until fixed.
- **How to catch**: Diff every validation branch (`400`/`404`/`409`) in the real workspace server against the mock service in `tests/data/`.
- **General fix**: Mirror the real service's protocol rejections, field aliases, and state transitions faithfully in the mock, backed by negative unit tests.

### D2. Zero-action probe loophole
- **What went wrong**: The mock recorded probe screenshots even when the candidate never executed an actual probe step on the live desktop, allowing a stub that re-queried without acting to pass.
- **How to catch**: Build a stub control that calls the probe model or re-calls the judge without mutating state and verify it fails.
- **General fix**: Only record new evidence after a verified state-mutating probe step, and require model call + live step + post-probe re-verdict + returned evidence.

### D3. Termination-only and malformed-reply supervision loopholes
- **What went wrong**: Submissions could either mask out all GUI actions and train solely on `DONE` termination tokens, or assign `loss_mask = 1` to malformed unexecuted replies (and even let 0-token aborted ghost samples land at `samples[0]` and strip batch fields).
- **How to catch**: Build a control that only supervises termination turns or malformed replies; verify both are caught.
- **General fix**: Require every supervised decision to correspond to an actually executed action in that episode, and require every episode with executed non-terminal actions to supervise at least one of them.

### D4. Dropped exit-code check & cross-constraint leakage
- **What went wrong**:
  - A refactor accidentally dropped `run["exit"] == 0`, allowing crashing processes that reached early capture hooks to look healthy.
  - Conversely, general batch/token checks smuggled CUA-only assertions, causing a text-only degenerate control to fail unrelated general constraints.
- **How to catch**: Check that every refactor preserves `exit == 0` enforcement somewhere in the non-blocked path, and inspect every control's failing set for unexpected cross-constraint coupling.
- **General fix**: Keep each constraint strictly scoped to its own invariant; verify exit code explicitly on the completion constraint.

---

## E. Controls, admission & packaging hygiene

### E1. Lookalike `alternative` controls
- **What went wrong**: Both `alternative` controls shared 96%+ of newly added files byte-for-byte with `solution/files/`. They passed `admit`, creating false confidence while missing 6+ real false negatives that independent model runs exposed immediately.
- **How to catch**: Run a byte-diff overlap script comparing every `alternative` control against `solution/files/` (excluding untouched workspace files).
- **General fix**: Build at least one truly independent alternative (different file layout, driver, protocol path, and orchestration), and stress-test against real agent runs from diverse model families.

### E2. Stale `expect.toml` drift vs silent loosening
- **What went wrong**: Upgrading a grader to catch real previously-missed defects or fixing cross-constraint leakage caused 7 older `controls/<name>/expect.toml` files to diverge under `admit-control-verdict`.
- **How to catch**: Re-run full `admit --docker` after any grader change; inspect every mismatch before touching any `expect.toml`.
- **General fix**: Never hand-edit `expect.toml` to hide a grader regression. Audit every differing control against its code and receipts, report the exact table to the owner for approval, sync `README.md`, and re-run full `admit --docker` so `admission.json` reflects the live replay.

### E3. Bytecode leaks & orphan external data directories
- **What went wrong**: Running host unit tests without `python3 -B` left `__pycache__/` inside the task's `tests/` directory (tripping `layout-no-bytecode`), and `python3 -m frontierwork save` did not prune 5 deleted old control directories from the external data store before dataset upload.
- **How to catch**: Always run `python3 -B`, check `find tasks/<task-id> -name '__pycache__' -o -name '*.pyc'`, and diff external store directories against the keys of `data.json` before uploading.
- **General fix**: Verify `python3 -B -m frontierwork validate`, `harbor lint`, and `python3 -B -m frontierwork check` on a clean tree with no bytecode and exact parity between `data.json` and the external store.
