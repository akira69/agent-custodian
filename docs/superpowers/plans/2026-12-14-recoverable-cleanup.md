# Agent Custodian implementation plan

### Goal
Make cleanup recoverable, show what actually occupies space and protect active work across agents and machines.

### Architecture
Extend the current scanner and apply-time checks. Use one recovery record for local quarantine, Git worktree recovery and portable NAS archives. Make the terminal picker and optional shared inventory clients of that same code.

### Stack
Python standard library, Git, unittest, local Ruff and existing platform tools. Keep the built-in installer and `/cleanup`.

### Specification
[Recoverable cleanup and verified storage](../specs/2026-12-14-recoverable-cleanup.md). Check the README for available commands. The inherited agent-cleanup 2.1.1 baseline performs permanent operations.

### Execution
Work one reviewable change at a time. Agents using Superpowers can follow `superpowers:executing-plans` or `superpowers:subagent-driven-development`. Each checkbox belongs to one change. Verify the current base before starting.

## Delivery order

| Milestone | Changes | Ready when |
|---|---|---|
| M1 · Recover files | 1–3 | A user can preview, quarantine, find, restore and expire an item. A failed transfer leaves a usable copy. |
| M2 · Recover worktrees | 4 | A clean linked checkout returns at its recorded commit and Git recognizes it. |
| M3 · Decide what to clean | 5–6 | Storage and checkpoint reports feed an interactive review without authorizing extra work. |
| M4 · Recover generated runs | 7 | A marked run moves to a verified private volume and restores byte-for-byte into a fresh directory. |
| M5 · Coordinate machines | 8–9 | Two hosts exchange inventory without sharing execution rights. Scheduled scans are optional and read-only with respect to project data. |

**First stable release.** Agent Custodian starts at `1.0.0` after the planned work and release checks pass. Use `1.0.0.dev0` during development. Keep M1 opt-in and label permanent actions clearly. After M2 recovery drills, review default quarantine for supported targets and a separate explicit choice for irreversible operations. Never change existing automation silently.

**Parallel work.** Start 1 and 5 independently. After 2, work on 3, 4 and 7 in separate branches. Start 6 after 2 and 5, then add worktree previews when 4 lands. Start 8 after 7. Start 9 after 3 and 5. Assign one integrator for the shared CLI parser and installer.

## Global constraints

- Python 3.9+ on macOS, Linux and WSL. Native Windows is optional, tested with CPython 3.13 and Git for Windows. No required third-party runtime packages.
- Keep the 24-hour cleanup plan limit. Require a matching product, schema, host, platform and reviewed selection. Legacy plans require a rescan. Keep legacy logs readable.
- Reject a changed plan, stale fingerprint, protected path, active session, busy file, unsupported metadata or incomplete inventory. Recheck before the final mutation. A failure must never cause a fallback to permanent deletion.
- Client selection affects results only. Always check all known protections. Leave conversations, credentials and unknown databases untouched.
- Quarantine expiry defaults to 30 days before eligibility. No automatic purge. Keep two newest eligible runs and at least seven days for NAS moves. These policies are independent.
- Use disposable fixtures and local test runners. Do not enable GitHub Actions, publish private inventories or change anyone's installed skill as part of these tasks.

## Review focus

1. Two simultaneous clients choose the same entry. Exactly one operation may own it. Check 1 and 2.
2. A crash or disk-full error happens after writing bytes but before recording a removal. Recovery must distinguish both copies from a missing copy. Check 2.
3. A branch advances or a Copilot session reactivates between review and removal. Preserve newer work. Check 4.
4. A mount changes or a package tries to overwrite an existing file. Stop before writing outside the approved root. Check 7.
5. A laptop reconnects with stale state. A remote record cannot release a hold or authorize a local action. Check 8.

## File map and contracts

Paths beginning with `scripts/` below are repository-relative. `S` abbreviates `skills/cleanup/scripts` in file lists. Keep argument parsing, review IDs and final authorization in `S/agent_cleanup.py`. Use existing `run_archive.digest`, `volume`, `windows_idle`, `protected_paths`, `recheck`, `execute_measured`, `worktrees` and `unique_bytes` where applicable. Reuse the existing tool launcher for Git. Pass path and protection information explicitly to helpers so imports stay one-way.

**Local state.** Keep `history.jsonl` as an audit log. Store new recovery records under a private `STATE_DIR/recovery/<random-id>/`. Use a versioned JSON manifest with product, schema, random host ID, record and plan IDs, time, client, project, kind, recovery state, expiry, hold, payload location and integrity evidence. Record individual relative paths, sizes, modes and SHA-256 digests for recoverable files. Git records also store repository identity, original registration, branch, exact HEAD and recovery ref. A receipt never authorizes an arbitrary filesystem path.

**Lifecycle.** Write `preparing` before copying, `verified` after readback and `quarantined` only after removing the approved original. Record `restored` or `purged` only after verification. Mark interrupted or inconsistent records `needs-review`. Preserve the last usable copy. Use exclusive per-target claims, atomic manifest replacement and durable writes where supported. Refuse concurrent changes. Provide explicit inspection for abandoned claims.

**Space accounting.** Keep logical size, bytes copied, retained quarantine bytes and measured free-space change separate. Show unknown when disk measurements are unavailable or shared. Exclude state and quarantine roots from every scan. Never promise space from moving a folder on the same volume.

**Integration rule.** Each new module must enter `scripts/install_shared.py`'s `FILES` and the installed-file assertions in `tests/test_install.py` in the same change. Update `README.md` and `skills/cleanup/SKILL.md` alongside each new command. Keep plans and manifests out of the repository. The examples use `python`. Substitute `python3` where required.

## Implementation checklist

### 1. Bind plans and index recovery records

**Files**  `S/agent_cleanup.py`, `new S/recovery.py`, `tests/test_plan_safety.py` and `tests/test_recovery.py`.

- [x] Write `test_plan_host_and_claim`. Generate plans on two simulated hosts. Change a plan byte, use an old schema and race two clients for the same target. Confirm all losing paths leave sources intact. Pin the result with `self.assertEqual((foreign_plan.returncode, concurrent_winners), (2, 1))`.
- [x] Run `python -m unittest discover -s tests -p "test_recovery.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Add `load_plan(token: str) -> dict` to the CLI and `write_record(root: Path, record: dict) -> None`, `find_records(root: Path, filters: dict) -> list` to recovery.py. Use a persistent random installation ID, separate format version and explicit product ID. Validate plan limits and digests once through the shared loader.
- [x] Add `history --query TEXT --kind KIND --agent NAME --since DATE --until DATE --json` with optional filters and exact record IDs. Search local metadata only. List corrupt records as unavailable and render control characters safely. Ensure the same claim covers overlapping ancestor and descendant targets.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Bind plans and index recovery records” with its documentation and regression tests.


### 2. Quarantine and restore ordinary files

**Files**  `S/recovery.py`, `S/agent_cleanup.py`, `tests/test_plan_safety.py` and `tests/test_quarantine.py`.

- [x] Write `test_copy_failure_and_verified_restore`. Create a regular file and a tree. Simulate a failed copy, a full disk, a crash at each state transition, equal-length edits and a preexisting restore path. Include links, ACL-sensitive files and alternate streams. Pin the result with `self.assertEqual((source_survived_failure, restored_digest, overwrites), (True, original_digest, 0))`.
- [x] Run `python -m unittest discover -s tests -p "test_quarantine.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Implement `quarantine(entry: dict, root: Path, plan: str) -> str` and `restore(record: dict, destination: Path, *, apply: bool, root: Path) -> dict`. Start with reviewed archives, backups, build outputs and regenerable folders. Reject nested repositories, links, special files, unsupported metadata and incomplete walks. Bind selected contents at review time. Hash staged bytes and recheck the original before removal.
- [x] Add `apply --plan ID --quarantine ITEM_IDS` and `restore RECORD [--to NEW_PATH] [--apply]`. Reuse existing plan IDs and explicit selections. Preview restores by default. Never overwrite or merge. Reject mixed unsupported batches before their first mutation. Handle partial failure per target and reconcile interrupted copies without auto-deleting either side.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Quarantine and restore ordinary files” with its documentation and regression tests.

**Local verification.** Windows on Python 3.13 passed 139 tests with 6 skips. Ubuntu under WSL on Python 3.12 passed 136 with 9 skips. A disposable installed skill restored a 1 MiB archive to another directory and retained a matching SHA-256 copy. Two grouped artifact directories with nested Unicode paths also round-tripped. Native macOS, standalone Linux and a mounted NAS remain unverified.

### 3. Configure retention and preview purges

**Files**  `S/recovery.py`, `S/agent_cleanup.py` and `tests/test_retention.py`.

- [x] Write `test_expiry_hold_and_changed_preview`. Freeze time at the 30-day boundary. Include per-kind overrides, a held record, a missing payload, an interrupted transfer and a hold added after preview. Expect zero purges after a late change. Pin the result with `self.assertEqual(eligible_ids, [expired_unheld_id])`.
- [x] Run `python -m unittest discover -s tests -p "test_retention.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Implement `purge_candidates(records: list, policy: dict, now: int) -> list`. Read optional `STATE_DIR/retention.json` with integer `days` and `by_kind` overrides. Reject invalid, zero and negative durations. Store the effective expiry when creating a record. A later policy may extend existing protection, never shorten it silently.
- [x] Offer `hold RECORD`, `unhold RECORD` and `purge --expired` to prepare a plan. Only `purge --plan ID ITEM_IDS --apply` removes explicitly reviewed, complete and unheld copies. Revalidate record identity and contents. Never purge recovery refs, NAS receipts or unknown payloads through this command.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Configure retention and preview purges” with its documentation and regression tests.


### 4. Restore registered Git worktrees

**Files**  `S/agent_cleanup.py`, `S/recovery.py`, `tests/test_git_safety.py`, `tests/test_vscode.py` and `tests/test_worktree_recovery.py`.

- [x] Write `test_registered_and_detached_round_trip`. Exercise merged, detached and ignored-output fixtures. Change a branch tip, occupy its name, reactivate a Copilot session, lock the tree and simulate a lost repo. Verify no other checkout or newer ref changes. Pin the result with `self.assertEqual((registered, recovered_head, ignored_digest), (True, saved_head, saved_digest))`.
- [x] Run `python -m unittest discover -s tests -p "test_worktree_recovery.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Extend `--quarantine` to eligible clean linked worktrees only. Implement `save_worktree(entry: dict, root: Path, plan: str) -> str`. Verify the repository and branch, pin the exact commit under `refs/agent-cleanup/recovery/<id>`, and capture the checkout with safe ignored files. Exclude the administrative `.git` pointer. Skip submodules, unsupported Git layouts, dirty files, uncertain ownership and active sessions. Recheck after packaging before a non-forced Git removal. Leave branch deletion separate.
- [x] Implement `restore_worktree(record: dict, destination: Path, *, apply: bool) -> dict`. Validate the repository and pinned object. Re-register via Git at the saved commit. Offer explicit detached recovery at a new path for a moved or occupied branch. Verify registration, HEAD and restored file digests. Keep partial checkouts and refs visible for recovery if any step fails.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Restore registered Git worktrees” with its documentation and regression tests.


**Combined verification for steps 3 and 4.** Windows on Python 3.13 passed 165 tests with 6 skips. Ubuntu under WSL on Python 3.12 passed 162 with 9 skips. Both runs used disposable fixtures. Temporary Codex and Copilot installs shared a mixed recovery plan. At simulated day 31 a hold blocked purge. Releasing the hold and reviewing a new plan allowed removal of the selected archive copy. The worktree then restored with the correct Git registration, original HEAD and ignored output. An upgrade from `5969a5f` preserved earlier file recovery IDs and allowed a hold and restore. Native macOS, standalone Linux and a mounted NAS remain unverified.

### 5. Diagnose storage and identify checkpoints

**Files**  `S/agent_cleanup.py`, `new S/diagnostics.py` and `tests/test_diagnostics.py`.

- [x] Write `test_shared_checkpoints_are_report_only`. Build two Codex checkpoint refs pointing to shared objects, a busy SQLite fixture with sidecars and overlapping roots. Assert no writes, no conversation contents, no double-counted bytes and no actionable IDs. Pin the result with `self.assertEqual((row['action'], row['reclaimable_bytes'], refs_after), ('report-only', None, refs_before))`.
- [x] Run `python -m unittest discover -s tests -p "test_diagnostics.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Add `diagnose --root DIR [--agent NAME] [--json]`. Implement `diagnose(opts: Namespace) -> list` using existing discovery, scope and size helpers. Report worktrees, large generated outputs, stale dependencies, client storage, database files, WAL and sidecars. Label protected, incomplete and unclassified data separately. Never infer archive eligibility by age.
- [x] Use the approved Git launcher with `for-each-ref` under `refs/codex/turn-diffs/checkpoints/`. Report count, repository, target IDs and available commit dates. Shared Git objects make exact savings uncertain. No ref deletion, garbage collection, database mutation or automatic run marking.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Diagnose storage and identify checkpoints” with its documentation and regression tests.


### 6. Review a plan interactively

**Files**  `S/agent_cleanup.py`, `new S/review.py`, `tests/test_plan_safety.py` and `tests/test_review.py`.

- [x] Write `test_filter_preserves_ids_and_cancel_is_inert`. Simulate a narrow terminal, Unicode, control characters, sort changes, duplicate choices, EOF, cancel, redirected input and concurrent plan replacement. Select rows 12 and 3 after sorting. Verify original IDs and zero execution on cancellation. Pin the result with `self.assertEqual((selected_ids, cancel_writes), ([12, 3], 0))`.
- [x] Run `python -m unittest discover -s tests -p "test_review.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Implement `pick(plan: dict, read: Callable, write: Callable) -> list` as a portable line-oriented picker. Add `review --plan ID`. Group by project, agent and kind. Sort by size, reveal why each item is protected, and show recovery limits and estimated net savings. Display diagnostics separately from selectable rows.
- [x] Start with nothing selected. Show the exact dry run for the chosen IDs. Use the same loader and execution path as `apply` after explicit confirmation. Reject noninteractive input. Preserve existing JSON and scripting modes. Recheck before execution even if the picker has been open for hours.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Review a plan interactively” with its documentation and regression tests.


### 7. Restore NAS packages and pilot a generated run

**Files**  `S/run_archive.py`, `S/recovery.py`, `S/agent_cleanup.py`, `tests/test_run_archive.py` and `tests/test_archive_restore.py`.

- [x] Write `test_verified_run_round_trip_and_replaced_mount`. Construct a synthetic run with empty directories, nested files and Unicode names. Include an old receipt, corrupt payload, replaced mount, interrupted transfer, traversal member, duplicate or case-colliding names, links, device nodes and excessive expansion. Verify zero writes outside the approved target. Pin the result with `self.assertEqual((restored_inventory, removed_after_swap, escaped_files), (original_inventory, 0, []))`.
- [x] Run `python -m unittest discover -s tests -p "test_archive_restore.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Extend `store` with a versioned relative file inventory and a private local record of the package digest before source removal. Retain existing destination, receipt, retention and writer checks. Add `verify RECORD` and `restore_run(record: dict, destination: Path, *, apply: bool) -> dict` to the restore path. Enforce byte and member limits, stream only regular files and directories into a new private directory and compare every digest. Never trust the original absolute path from a remote receipt.
- [x] Add `history --import-receipt PATH` as a preview with explicit `--apply` for local indexing. For legacy receipts explain the weaker evidence. Require an independently trusted package digest for indexing. Leave older mixed folders untouched.
- [x] Exercise the installed CLI on a private WSL mount. A disposable Python bytecode build restored all six files byte-for-byte. The run contained 273,864 logical bytes and compressed to 140,159 bytes. Measured source free space rose by 253,952 bytes before restore. Moving took the longest at 0.253 seconds. The destination was a RAM-backed filesystem. NAS performance remains unknown.
- [x] Repeat the synthetic private mount test with Windows SMB, native Linux and macOS. See the integrated checks below.
- [ ] Pilot a project build with consent. Record file equality, logical size, free-space change and the longest step.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Restore NAS packages and pilot a generated run” with its documentation and regression tests.


### 8. Coordinate inventories across computers

**Files**  `S/agent_cleanup.py`, `new S/inventory.py`, `S/run_archive.py` and `tests/test_inventory.py`.

- [x] Write `test_stale_remote_snapshot_cannot_authorize_changes`. Simulate two hosts with the same project alias, stale clocks, an offline share, a concurrent writer and a renamed mount. Include an untrusted snapshot containing a path and command. Ensure it cannot direct local activity. Pin the result with `self.assertEqual((may_move_shared, local_deletions, exported_private_paths), (False, 0, []))`.
- [x] Run `python -m unittest discover -s tests -p "test_inventory.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Add `inventory export --to DIR --project ALIAS` and `inventory list --from DIR`. Implement `snapshot(rows: list, host_id: str, alias: str, now: int) -> dict`. Export opt-in aggregate sizes, counts, anonymous host ID, explicit project and run aliases, holds and timestamp only. Publish under per-host names through temporary files. Validate schema and age before display.
- [x] Only the owner can apply a local plan. For explicitly shared runs, require positive, current status from configured participants and an exclusive claim on an approved volume. Stale, unknown, conflicting or unreadable state blocks shared actions. Never break another host's lock on timeout. Where exclusivity cannot be verified, offer reporting only. Local-only cleanup remains independent.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Coordinate inventories across computers” with its documentation and regression tests.


### 9. Schedule optional reports and qualify the release

**Files**  `S/agent_cleanup.py`, `S/diagnostics.py`, `tests/test_install.py`, `README.md`, `skills/cleanup/SKILL.md` and `tests/test_report.py`.

- [x] Write `test_report_never_mutates_targets_or_enables_jobs`. Capture subprocess and filesystem side effects in a disposable profile. Exercise no client, one client, a mixed selection and all six. Include a read-only home and unavailable NAS. Confirm absent permissions produce an incomplete report and never trigger changes. Pin the result with `self.assertEqual((mutations, scheduled_jobs, published_reports), ([], [], []))`.
- [x] Run `python -m unittest discover -s tests -p "test_report.py" -v`. Confirm the new case fails for the missing behavior.
- [x] Add `report --json` and `report --output FILE` via `build_report(rows: list, records: list) -> dict`. Summarize diagnostic totals, holds, expired candidates, offline shares and failed restores. Write private reports atomically. Omit raw paths unless specifically requested. Exclude archived contents, conversation text and secrets.
- [x] Document an optional weekly report with user-level Task Scheduler, launchd and systemd timer examples, including removal instructions. Require manual enrollment. Ship no background service, remote access, auto-purge or repository hooks. Run the release checks below before changing defaults.
- [x] Repeat the focused command. Require all applicable cases to pass. Run the shared checks and inspect the staged diff.
- [x] Make a local commit for “Schedule optional reports and qualify the release” with its documentation and regression tests.

## Verification and rollout

**Integrated checks for steps 8 and 9.** Product revision `4b0c3ef` added the last runtime change. Revision `eb04802` narrowed a Windows-only test to the simulated share. Each full run covered 204 cases with zero failures or errors in the final results. The separate mount runs below exercised the skipped mounted test with synthetic files.

| Platform | Python | Passed | Skipped | Separate mounted recovery |
| --- | --- | ---: | ---: | --- |
| Windows | 3.13.12 | 198 | 6 | SMB passed via mapped drive and UNC |
| macOS | 3.9.6 and 3.15.2 | 194 each | 10 each | APFS passed on both |
| Linux (Debian) | 3.13.5 | 194 | 10 | tmpfs passed |
| WSL (Ubuntu) | 3.12.3 | 194 | 10 | tmpfs passed |

On Windows, both SMB runs exercised the same skipped test, bringing distinct passes to 199 of 204. Each moved a five-byte synthetic run and verified its archive digest and restored content. The mapped-drive run took 0.609 seconds and UNC took 0.552 seconds. The test directory inherited the share's access rules after an explicit private ACL prevented access. Cleanup left both volumes with zero measured net change in free space. These timings do not predict project build performance.

On WSL, clock corrections moved the wall clock back by up to 1.88 seconds. Two attempts rejected newly created plans as future-dated. One shared-claim failure did not recur in 300 repetitions. Four disjoint groups ran between clock corrections without changing the clock or relaxing timestamp checks. On macOS, test fixtures needed a parent owned by the account's primary group.

The installed CLI passed inventory and report checks outside the checkout. A disposable upgrade from 2.1.1 preserved a customized client, rejected a stale plan and restored a legacy receipt. Shared-host behavior used fixtures. Keep the development version until the remaining release checks pass.

Run from the project root in an isolated home with disposable Git fixtures. For a routine run, leave `AGENT_CLEANUP_TEST_SHARE` unset. Set it only for a dedicated, approved test mount. A skipped mount test is not evidence of a successful transfer.

```sh
python -m unittest discover -s tests -v
ruff check .
ruff check --config skills/ruff.toml skills scripts
pylint --disable=all --enable=unreachable,duplicate-key,using-constant-test,dangerous-default-value,unused-import,unnecessary-pass,pointless-statement,subprocess-run-check --score=n skills/cleanup/scripts/*.py scripts/install_shared.py
jscpd --min-lines 10 --min-tokens 80 --max-lines 4000 --max-size 500kb --threshold 0 skills/cleanup/scripts scripts tests
git diff --check
```

- [ ] Record pass, fail and skip counts separately for native Windows, Linux, WSL and macOS. Use Python 3.9 and 3.13 on Unix where available. Exercise Windows locks, junctions, streams and UNC paths, macOS resource forks and volume changes, and Linux ownership and symlinks.
- [ ] Require clean lint, security and duplication checks. Review all new external commands and every path that can remove a source or overwrite recovery data. Run the full suite before each merge. Confirm the installed skill runs from outside the checkout.
- [ ] Validate migration from agent-cleanup 2.1.1 with existing customizations. Confirm old plans prompt a rescan. Test standalone use, each client, an arbitrary subset, all six, shared locations and uninstall guidance.
- [ ] After the release checks pass, set the CLI and skill version to `1.0.0` together, refresh release documentation, verify a clean install and rerun the checks before tagging.
- [ ] Interrupt a transfer before and after receipt publication. Confirm the original or a verified recoverable copy survives. Run restore from an independent directory. Record content equality, blocked changes and actual volume free-space deltas.
- [ ] Stop rollout on a recovery mismatch. Disable the affected write path, preserve manifests and payloads, and keep the matching recovery reader available. Never downgrade over newer data or immediately purge old backups.

## Later choices

Review direct database compaction, checkpoint disposal, transcript secret scanning and process termination separately. Each changes the privacy or data-loss model. Diagnostics, review and recovery can ship independently of those decisions. The first pilot should measure whether verified archiving makes a material difference before adding other maintenance features.
