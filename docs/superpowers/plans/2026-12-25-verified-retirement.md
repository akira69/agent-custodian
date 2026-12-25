# Agent Custodian Verified Retirement Implementation Plan

> **For agentic workers** — REQUIRED SUB-SKILL — Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** — Give the owner a short, ranked list of exact files and checkouts, the evidence for keeping or retiring each, and a way to verify the result.

**Architecture** — Keep `queue space` an advisory discovery tool. Add opt-in live evidence to the existing profile-based `queue scan`, then use its findings in the CLI, offline HTML and VS Code. Extend the existing preview, apply and receipt path only after read-only review works.

**Tech stack** — Python standard library, Git, the existing GitHub and encrypted archive providers, a read-only Multica CLI adapter, shared HTML/CSS/JavaScript and Node tests.

**Spec** — [Retirement review requirements](../../retirement-review.md) and [offline inventory contract](../../multica-inventory.md). Baseline is 1.2.0 at `532fb70`. The specification and regression fixtures are local changes. Preserve them with this plan when preparing the implementation checkout.

## Global constraints

- Preserve the version 1 profile and queue snapshots. Keep the existing `multica` boolean, offline fixture schema, generic managed-root protections and 900-second approval lifetime.
- No action follows from a scan, issue status, archived copy, digest match or dispatch. One approval covers one action and exact ordered membership. Never infer permission for a second action.
- Retain a verified independent recovery source outside the entire selection. Preserve stricter archive policies and hold app-owned paths without an explicit, current release of ownership.
- Use synthetic fixtures, disposable Git repositories, fake runners and isolated destinations. Keep private paths, project data, credentials, signing material and machine identifiers out of examples and logs.
- Default to read-only. No application launch during scans. No automatic pruning, remote writes, publishing or real retirement in this plan's validation.

## Review focus

| Failure a reviewer should challenge | Required result | Task |
| --- | --- | --- |
| A path survives a mount replacement | Hold before opening descendants | 1 |
| A retry starts between task pages | Discard inconsistent coverage and hold the affected jobs | 2 |
| A retained clone borrows objects through a second clone | Protect every provider along the chain | 3 |
| Two selected copies each supply the other's recovery proof | Reject the whole selection before writing | 5 |
| A process exits after changing a file but before the receipt is complete | Mark the outcome uncertain and prevent blind replay | 9 |

---

## Delivery sequence

| Increment | Owner-visible result | Exit condition |
| --- | --- | --- |
| A · Tasks 1–4 | Read-only shortlist across worker volumes | Every ranked row explains ownership, dependencies, recovery gaps and incremental bytes. No new write action. |
| B · Tasks 5–9 | Verified archives and exact approved retirement | Each supported type passes restore and failure tests. Unsupported types remain held. |
| C · Task 10 | Capacity check before dispatch | Concurrent jobs expose peak space needs and safe reuse opportunities. |

Start with A. It answers which repeated checkout deserves attention without waiting for a deletion engine. Tasks 6–8 can proceed independently after task 5. Review each task before integration and the whole change before enabling new actions.

**File map** — Script paths below are relative to `skills/cleanup/scripts/`. Tests, docs and VS Code paths are repository-relative. New modules own evidence collection, checkout comparison, accounting, batch validation and type-specific verification. Existing `queue_core.py` owns orchestration and approval. `queue_cli.py` owns flags. Shared queue assets own rendering. Keep the existing dashboard and logo.

**Test convention** — From the repository root use `python3 -B -m unittest discover -s tests -p 'test_NAME.py' -v` for the named suite. Use a disposable local fixture directory outside Git on the root volume for existing inventory tests. Model second volumes with injected mount observations. Exercise real mounts only on an explicitly authorized test host. Each task's last step is a proposed local commit during implementation.

## A · Read-only review

### Task 1 — Enroll worker volumes explicitly

**Files** — Create `worker_roots.py` and `tests/test_worker_roots.py`. Modify `queue_core.py`, `queue_cli.py` and `docs/multica-inventory.md`.

**Interfaces** — Consume `load_profile(path)`. Produce `worker_roots.resolve(spec: dict, probe) -> dict` with host, canonical root, volume identity, boundary, role and hold reason. Add optional `worker_roots` entries using `host`, `path`, `mount`, `filesystem_id` and `role`. Bind host identity to the local installation and reject unsupported filesystems.

- [ ] Write `test_enrolled_volume` with `assert enrolled["volume"] == "build"` and `assert replaced["hold"] == "mount_changed"`. Cover absent mounts, redirected ancestors and nested same-device bind mounts.
- [ ] Run `test_worker_roots.py` and confirm the resolver is missing.
- [ ] Validate each enrolled boundary before walking. Pin the opened root and recheck identity on every refresh. Preserve `multica_inventory.local_root` for offline fixtures. Reject unknown identities, overlapping enrollment and unconfigured volume crossings.
- [ ] Run the new suite, `test_multica_inventory.py` and `test_multica.py`. Expect the approved synthetic volume to work and existing protections to pass.
- [ ] Commit locally as `Validate explicit worker volume enrollment`.

### Task 2 — Map live Multica runs to all their folders

**Files** — Create `multica_live.py`, `queue_worker.py` and `tests/test_multica_live.py`. Modify `queue_core.py`, `queue_cli.py` and `docs/multica-inventory.md`.

**Interfaces** — Consume task 1 roots. Produce `multica_live.collect(roots: list, client, clock) -> dict` with jobs, evidence revision, capture times, cursors and coverage errors. Expose `queue_worker.scan(profile: dict) -> list` through an opt-in `worker` provider with an empty action set.

- [ ] Write `test_cross_volume_run` with `assert job["roots"] == ["build", "system"]`. In `test_retry_between_pages`, assert `row["action"] == ""` and `"changed_roster" in row["reasons"]`. Include missing pages, ambiguous IDs and a completed run on an open issue.
- [ ] Run `test_multica_live.py` and confirm the collector is missing.
- [ ] Add `--multica-live` to scan, preview and apply, bind it into the preview scope and keep the provider dormant without it. Probe supported fields, page the roster, issues and every agent's runs, and verify consistent lifecycle evidence. Join project, issue, runtime, full run ID, attempt and verified path bindings. Capture retries, queued writers, handoffs, delivery and review state. Never synthesize missing flags from CLI version or infer ownership from a folder prefix. Hold incomplete results.
- [ ] Run the suite and `test_queue_core.py`. Verify old profiles make zero Multica calls and stale evidence cannot enable actions. Keep observation timestamps outside stable approval fingerprints.
- [ ] Commit locally as `Join Multica activity to worker roots`.

### Task 3 — Compare checkouts and their dependencies

**Files** — Create `checkout_evidence.py` and `tests/test_checkout_evidence.py`. Modify `queue_worker.py`, `queue_git.py` and `queue_github.py`.

**Interfaces** — Consume task 2 jobs and existing Git providers. Produce `checkout_evidence.inspect(jobs: list, git, activity) -> dict` keyed by checkout identity, with file and object inventories, directed dependencies, local and remote tips, reasons and proof IDs.

- [ ] Write `test_transitive_alternate` with `assert providers("C") == {"A", "B"}`. In `test_equal_head`, assert separate reasons for a custom ref, local edit, ignored file and unique dangling object. In `test_checkpoint_only`, assert `checkpoint_contains and not main_contains`.
- [ ] Run `test_checkout_evidence.py` and confirm comparison is missing.
- [ ] Discover nested repositories, common directories, attached worktrees, local remotes, alternate chains and incoming references across all roots. Check active processes, handles, locks, holds, shared output and sibling evidence. Compare index, tracked bytes and Git modes, staged, unstaged, untracked and ignored files, submodules, stashes, reflogs, all refs and object IDs. Treat missing HEAD and unreadable dependencies as holds. Keep Git read-only and forbid implicit fetching. Query allowlisted remote tips only with existing GitHub permission.
- [ ] Run the suite and `test_queue_git.py`. Require path-specific hold reasons and separate columns for local, archive, remote default branch and checkpoints.
- [ ] Commit locally as `Explain checkout dependencies and recovery gaps`.

### Task 4 — Rank exact batches in all three views

**Files** — Create `queue_accounting.py` and `tests/test_queue_accounting.py`. Modify `queue_space.py`, `queue_worker.py`, `queue_core.py`, `queue_cli.py`, `queue.html`, `queue.css`, `queue.js`, `vscode/dashboard.js` and `vscode/test/queue.test.js`.

**Interfaces** — Consume tasks 2–3 and existing disk findings. Produce `queue_accounting.rank(rows: list, volume: str) -> list` and `queue_accounting.summarize(rows: list) -> dict`. Extend version 1 with optional review details, evidence time, holds and per-volume measurements.

- [ ] Write `test_nested_overlap` with `assert eligible == 512 * 2**20` when a 512 MiB checkout includes a 48 MiB duplicate. Test hard links, unknown shared extents and an exhausted hash budget. Add `assert.equal(view.reclaimed, 0)` for archive-only history.
- [ ] Run `test_queue_accounting.py` and `node --test vscode/test/queue.test.js`. Expect missing review fields.
- [ ] Recollect disk findings from the configured roots in the profile scan. Never promote an imported `queue space` report to a plan. Rank conservative incremental bytes on the selected volume, then proof strength and stable ID. Count each file identity once. Suppress tracked files as individual offers. Separate held and partial results with exclusions, missing proof and next checks. Expand exact membership, retained copy, recovery path and receipts on demand. Expose logical, allocated, shared and eligible bytes. Keep unknown sharing explicit. Preserve read-only HTML, VS Code validation, the 8 MiB viewer limit and older snapshots.
- [ ] Run the new suite, `test_queue_space.py`, `test_queue_html.py` and `node --test vscode/test/queue*.test.js`. Verify matching IDs, totals and holds across views and no action from an imported snapshot.
- [ ] Commit locally as `Rank exact storage reviews across CLI and VS Code`.

## B · Verified recovery and owner-approved actions

### Task 5 — Validate the complete batch before the first write

**Files** — Create `queue_batch.py` and `tests/test_queue_batch.py`. Modify `queue_core.py` and `tests/test_queue_core.py`.

**Interfaces** — Consume fresh findings from `_select(profile, expected, ids, action)`. Produce `queue_batch.validate(rows: list, evidence: dict, action: str) -> dict` returning a stable proof or raising `ValueError`.

- [ ] Write `test_mutual_backup` and `test_changed_last_member` with `assert writes == []`. In `test_repeat_refresh`, require the same fingerprint when only collection time changes and a different one when ownership or a retained copy changes.
- [ ] Run both suites. Demonstrate the current per-item loop can start the first item before detecting a stale later member.
- [ ] Refresh and preflight all ordered IDs together at preview and apply. Exclude every selected member and dependent copy from recovery candidates. Bind host, volume, profile, lifecycle revision, members, evidence, action and expiry to the local digest. Preserve the queue lock, one-use receipt and immediate per-item checks. Reject mixed actions, duplicate IDs, scope drift and incomplete evidence. Keep every new write action disabled.
- [ ] Run both suites. Verify failure before the first write and a stop on a race after the first write.
- [ ] Commit locally as `Preflight complete selections and retained copies`.

### Task 6 — Verify independent checkout recovery

**Files** — Create `checkout_archive.py` and `tests/test_checkout_archive.py`. Modify `queue_archive.py`, `queue_archive_io.py` and `queue_worker.py`.

**Interfaces** — Consume task 3 inventories and existing encrypted transport. Produce `checkout_archive.verify(manifest: dict, parts: list, destination: Path) -> dict` with archive identity, file and Git proof, retained-copy IDs and blockers.

- [ ] Write `test_split_restore` with `assert missing_part["verified"] is False`. In `test_missing_private_ref`, require `"missing_ref" in reasons` even when HEAD and tracked files match. In `test_independent_restore`, assert `proof["verified"] and remote_missing == 1`.
- [ ] Run `test_checkout_archive.py` and confirm the new verifier is missing.
- [ ] Use a dedicated checkout manifest and encrypted transport. Keep generated-output exclusions intact. Reject unsafe paths, secrets, unsupported links and live dependencies. Validate capacity and mount identity, reopen every encrypted part and restore into a fresh private directory. Compare every relative path, digest, mode, ownership, timestamp, safe link, ref and required object. Check Git integrity offline with no borrowed objects. Record missing remote commits separately. Recheck source stability and the independent retained copy before offering retirement.
- [ ] Run the new suite and `test_queue_archive.py`. Expect full recovery only for complete self-contained fixtures, with zero reclaimed on archive.
- [ ] Commit locally as `Verify checkout archive contents and object independence`.

### Task 7 — Preview individual cache files

**Files** — Create `cache_evidence.py` and `tests/test_cache_evidence.py`. Modify `queue_disk.py`, `queue_disk_policy.py` and `queue_space.py`.

**Interfaces** — Consume enrolled roots and verified recovery records. Produce `cache_evidence.inspect_file(path: Path, policy, recovery: dict) -> dict` with exact identity, selected version, safe restore path, digest and hold reasons.

- [ ] Write `test_installer_identity` with `assert eligible == [matched_file]` across multiple profiles and platforms. In `test_replaced_cache`, require `assert writes == []` for changed bytes with identical length and mtime, marker loss, an open handle, an alias, a symlink swap or a missing restore file.
- [ ] Run `test_cache_evidence.py` and confirm exact proof is missing.
- [ ] For NAS-backed files validate the marker, archive, confined relative path, size and freshly restored digest. For installers inspect bounded package metadata and match publisher, ID, platform and selected installed version in the correct profile. Verify an independent recovery source. Never include the enclosing cache, settings or installed extension. Reuse the check at apply.
- [ ] Run the new suite, `test_queue_disk.py` and `test_queue_space.py`. Verify all unmatched siblings remain unchanged.
- [ ] Commit locally as `Bind cache review to exact recoverable files`.

### Task 8 — Separate a complete archive from a runnable package

**Files** — Create `package_evidence.py` and `tests/test_package_evidence.py`. Modify `queue_archive.py`, `queue_cli.py` and `docs/retirement-review.md`.

**Interfaces** — Produce `package_evidence.verify(staged: dict, restored: Path, attestation: dict) -> dict` with inventory, signer, runner, readiness and exit results. Accept only an independently authenticated runner result bound to the restored manifest digest.

- [ ] Write `test_missing_asset` with `assert not runnable and launches == 0`. In `test_runner_proof`, assert `not runnable` for a wrong signer, stale digest, incompatible runner, readiness timeout or unclean exit. Require a positive complete case.
- [ ] Run `test_package_evidence.py` and confirm the missing verifier.
- [ ] Capture the authoritative staged file set before packaging. Compare restored paths, modes, link targets and hashes first. Let an independently authorized isolated platform runner verify the signature and expected signer, then launch, check readiness and exit. Scans consume evidence only. Start with a fake runner and keep unsupported real platforms held until trusted integration tests exist.
- [ ] Run the new suite and `test_queue_archive.py`. An archived package may remain unavailable for retirement.
- [ ] Commit locally as `Require complete package and platform evidence`.

### Task 9 — Connect verified types to receipts and measured results

**Files** — Create `queue_receipts.py` and `tests/test_retirement_flow.py`. Modify `queue_worker.py`, `queue_disk_actions.py`, `queue_archive.py`, `queue_core.py`, `queue_accounting.py`, `queue.js`, `vscode/dashboard.js` and `vscode/test/queue.test.js`.

**Interfaces** — Consume tasks 5–8 proofs. Produce `queue_receipts.record(batch: dict, outcomes: list, volumes: dict) -> dict`. Use existing action names where applicable. Register distinct worker actions `archive-checkout`, `restore-checkout`, `retire-checkout` and disk action `retire-cache-file` only after their own gates pass.

- [ ] Write `test_archive_only` and `test_same_volume_quarantine` with `assert confirmed_reclaimed == 0`. In `test_interrupted_batch`, assert `states == ["complete", "uncertain", "untouched"]` and `assert replay_writes == 0`. Reject a checkout approval presented for worktree or branch removal.
- [ ] Run `test_retirement_flow.py` and confirm missing actions or receipts.
- [ ] Revalidate all selection proofs, then recheck each file's identity, link count, markers, digest, writers, ownership and recovery immediately before mutation. Require a fresh owner release bound to the run and checkout identity. Where the service cannot supply one, show a hold. Preserve the generic managed-root veto. Keep worktree, branch, archive, restore and local retirement approvals distinct. Persist intent before each write. On failure stop, record uncertainty and require reconciliation before a fresh preview.
- [ ] Write private versioned receipts containing all fields in the [approval and accounting requirements](../../retirement-review.md#p1--approval-recovery-and-accounting). Include a redacted export mode with no private paths or machine identifiers. Record per-volume free space before and after, staging cost, signed change and attributable reclaimed bytes. Mark attribution unknown with competing writers. Never credit failed items. Render the receipt ID and restore steps in the shared review.
- [ ] Run the new suite, all `test_queue_*.py` suites and `node --test vscode/test/queue*.test.js`. Verify each gate with fake providers, including a successful restore from the receipt. No fixture may target real user files.
- [ ] Commit locally as `Record verified retirement and measured space changes`.

## C · Prevent repeat growth

### Task 10 — Estimate capacity before dispatch

**Files** — Create `queue_capacity.py` and `tests/test_queue_capacity.py`. Modify `queue_cli.py`, `queue.js`, `README.md` and `vscode/README.md`.

**Interfaces** — Consume task 4 volume accounting. Produce `queue_capacity.estimate(request: dict, volumes: dict, reservations: list) -> dict` through proposed read-only `queue capacity --profile PROFILE --request FILE --json`.

- [ ] Write `test_combined_peak` with `assert available == 800 and required == 900 and shortfall == 100` for 1,000 free bytes, 200 reserved for headroom, a 400-byte concurrent reservation and a 500-byte request. Cover missing telemetry, stale reservations and a verified reusable input.
- [ ] Run `test_queue_capacity.py` and confirm the estimator is missing.
- [ ] Estimate peak simultaneous writes per volume for input, checkout, build, scratch, staging and restore. Count reservations once. Flag redundant clones and uncertain capacity. Offer read-only inputs by revision, isolated writable checkouts by owner and milestone, incremental outputs outside source and archive review after delivery and writer exit. Leave dispatch and cleanup to their owners.
- [ ] Run the new suite and queue HTML tests. Verify the limiting volume, peak assumptions and reuse choices are visible, with zero filesystem or scheduler changes.
- [ ] Commit locally as `Estimate peak volume use before worker dispatch`.

## Integration and handoff

- [ ] Run `python3 -B -m unittest discover -s tests -v`, `ruff check --config skills/ruff.toml skills scripts` and `node --test vscode/test/*.test.js`. Record platform skips and hold affected capabilities until tested.
- [ ] Replay a synthetic project spanning two volumes with a queued retry, an alternate, one independent restore, a changed installer and an incomplete package. Verify the shortlist, exclusions and receipts agree across terminal, JSON, HTML and VS Code.
- [ ] Have an independent reviewer check the whole branch against the nine release cases in the specification, including recovery after interruption. Remove an action from availability if its guard fails. Keep read-only reporting available.
- [ ] Present the review and remaining holds to the owner. Any live pilot starts read-only with separately authorized access. Publication and operations on real data require separate decisions.
