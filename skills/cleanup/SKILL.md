---
name: cleanup
description: Organize generated development runs, archive completed runs to a NAS, reclaim disk space and prune branches left behind by AI coding agents - merged or abandoned git worktrees, merged branches, stale build artifacts (node_modules, .venv, target), old archives and backups, package caches, and agent logs and review-only session history. Use when the user runs /cleanup, says the disk is full, or asks to clean up worktrees, branches, or storage.
license: MIT
metadata:
  version: "1.11.0"
  repository: https://github.com/akira69/agent-custodian
---

# Agent Custodian

Python 3.9+ and git on macOS, Linux or WSL. gh (GitHub CLI) is optional and lets squash-merged branches be recognised by PR state.

Use trusted repositories and absolute tool directories on PATH. Cleanup excludes relative and working-directory entries. The built-in Linux Vibe Kanban location requires user-owned directories without group or public write permission.

Native Windows (experimental) uses CPython 3.13 and Git for Windows. Use `python`, semicolon-separated protection paths and a private mapped SMB or UNC folder. Confirm share identity and inherited permissions. Windows probes exclusive file and directory access at apply and move time instead of using lsof. Close editors and stop writers first. Keep files that require Windows metadata, ACLs or alternate streams.

Free disk space and prune branches with one scan, one confirmation, and one apply. Every deletion goes through `scripts/agent_cleanup.py` in this skill's directory. Right before acting, it re-checks each git item, artifact folder, archive and the trash, and skips anything that changed since the scan.

## Read-only requests

For a manual aggregate summary use `report --json`. Add `--root DIR` for storage totals and `--share DIR` only for an explicitly requested mounted volume check. For a requested file use `report --output NEW_FILE` in a private local folder. Flag incomplete results, offline shares, holds, expired candidates and unresolved restores. Reminders authorize no cleanup. Never enroll a job. The README has optional manual enrollment and removal examples.

For storage questions, use `diagnose --root DIR --json`. Repeat `--root` for project and client directories and `--agent` to narrow the report. Report logical bytes, incomplete measurements, protected paths and shared Codex checkpoint refs separately. Never estimate reclaimable bytes from shared refs or treat a diagnostic row as approval to clean.

For previous actions, use `history --json` with optional `--query`, `--kind`, `--agent`, `--id`, `--since` and `--until`. Dates are inclusive. Keep local paths private. History provides evidence of attempts. It cannot undo a deletion. Use `history --claims` to inspect concurrent or interrupted actions. Never clear another client's claim automatically.

Generate a fresh plan after upgrades and when switching computers. A plan belongs to its local state directory, product, version and platform. Keep state local. Never copy an installation ID to share plans across machines.

## Combined review

When asked to recover disk space, start with `python3 -B scripts/agent_cleanup.py queue space` on each requested machine. Resolve the script relative to this skill. Add `--include-defaults --root DIR` for other authorized folders. Use `--html NEW_FILE` for a private report or `--json` for VS Code. Report free space, cache candidates and duplicate estimates separately. Explain any incomplete scans. Keep VM images, Git packs, archives and managed workspaces protected. Verify ownership, active use, installed versions and recovery before offering any cleanup. A space report grants no approval.

For low disk space, point out the separate `--system-caches` check. Use it when local system cache discovery is in scope. Supply the worker's configured `--multica-min-free` and desired `--target-free` for the affected volume. An online heartbeat does not prove the worker can accept new claims. Compare private reports with `--previous`. Report measured free-space changes separately from provider estimates. If a folder is too large or times out, identify the coverage gap and review smaller authorized subfolders.

For selective Linux Orbit cleanup, use `python3 -B scripts/agent_cleanup.py queue orbit --root CHECKOUT_PARENT --exclude PROTECTED_PROJECT --json`. Verify the parent volume is mounted. Show exact missing checkout and graph paths, allocated bytes and holds. Narrow the preview with repeatable `--only ID` flags. Require explicit approval before repeating the same arguments with `--apply APPROVAL` within 15 minutes. Keep revision databases, locks and manifests. Never run a global reset for selective cleanup.

Use `python3 -B scripts/agent_cleanup.py queue scan --profile PRIVATE_JSON --html NEW_FILE` for a combined offline review. Resolve the script relative to this skill and run outside inspected folders. Use `--json` for machine-readable evidence. The installer includes the dashboard assets. Keep profiles, reports and state private, local and outside repositories. A minimal profile is `{"version":1,"roots":["/absolute/projects"]}`. Confirm scope before adding roots, explicit `repositories`, `bases`, `github_repositories`, `generated_roots`, `protected_paths`, `protected_branches`, `task_roots`, `managed_roots` or NAS configuration. See the README combined review for profile and optional daily scan examples. Never install schedules yourself.

Keep live validation read-only. Use disposable fixtures for mutation tests. Only query allowlisted GitHub repositories with permission and `--github`. Remote actions also need `--remote` throughout. Explain coverage gaps, last complete scan, changes and unknown rules. Separate local and GitHub tips, target containment, exact PR merges, unique commits and active checkouts. Inspect per-volume allocated bytes and possible savings separately. Duplicate estimates overlap. Quarantine and branch removal predict zero savings.

When the user requests a Multica connection, use `queue multica-setup` or **Agent Custodian · Connect Multica** in VS Code. Reuse the user's CLI login. Keep credentials out of profiles and chat. Verify with `queue multica-check --profile PRIVATE_JSON`. Live reviews require worker folders on the matching Linux host. Setup never approves cleanup.

For this queue, begin with nothing selected. Ignore standalone recommendation defaults. On a complete scan, run `queue preview --profile PRIVATE_JSON --action NAME --id ID` for requested IDs only. Repeat `--id` for a single action type. Carry identical flags through preview and apply. Show exact paths, evidence, impact, recovery route and any AGENTS.md diff. Obtain separate explicit approvals for checkout, local branch, remote branch, quarantine, archive, retirement, instruction edit and each restore. Only then use `queue apply` with the same ordered arguments and `--approve DIGEST` from a fresh local preview within 15 minutes. HTML, profiles, imported data, owner completion and schedules never authorize actions. Stop on uncertainty or partial failure. Inspect receipts and rescan before any new decision. Never retry automatically.

Record task owner, repository, branch, base, worktree and output directory at start. Keep outputs separate. Mark active writers with `.active`, protect recovery data with `.keep`, and mark only disposable delivered output `.archive-ready` after writers stop. At handoff document delivery, outstanding changes and rebuild or restore steps. Offer a fresh scan. Only the identified owner can confirm an eligible personal task with `queue complete --profile PRIVATE_JSON --id ID`. Use `queue defer --profile PRIVATE_JSON --id ID --days 7` for requested short holds. Refresh afterward.

Preserve rescue refs, receipts, local key files and independent verified copies. Restore from a fresh review via `restore-local`, `restore-remote`, `restore-worktree`, `restore-output` or `restore-archive`, each with preview and approval. Restore NAS data to a fresh local payload. Archive verification alone never allows retirement. For an AGENTS.md rollback verify the original and remove only the appended block and separator.

### Build retention and local observation

Check existing checkouts first and reuse one only if suitable and idle. Reserve scratch for peak writes. Keep outputs separate and create `.active` before writing. Keep working builds by target, platform, architecture and channel. Use private owner enrollment and record the exact tested inventory and UTC test time only after successful independent testing. Keep previous evidence when changing the working-build pin. Review and separately approve any managed `update-agents` proposal.

Before creating a new Mac app package or staging copy, check the existing canonical local output directory for the same target, architecture and release channel. Substitute the exact effort, executable and existing working proof name in this example.

```sh
# Use this loaded skill's scripts directory. Example for a Codex installation
cli="${CODEX_HOME:-$HOME/.codex}/skills/cleanup/scripts/agent_cleanup.py"
python3 -B "$cli" queue prebuild \
  --root "$HOME/work/example/mac-builds/arm64-review" --executable ExampleRunner \
  --working-marker .example-working.json --keep-working 1 --growth-bytes 21474836480
```

For each effort, use the project's approved `--keep-working N` target. Omit it if no target exists. One means retain the newest verified working version per family, plus anything newer awaiting review, protected, incomplete or ambiguous. Keep intermediate apps discovered under `tmp` for separate review. A `review_proof` result requires the project's proof-preservation process. Never remove a marker to satisfy the count. For Hellcats use the local Mac retention tool for retirement and restoration. Generic run retention still has a two-run, seven-day floor.

Omit `--working-marker` when the project has no established proof. Exit 2 asks you to review exact paths and decide whether a copy already meets the need. Exit 1 means incomplete coverage and keeps uncertain copies in review. Report run and copy counts, allocation and any measured change separately. Keep proof-bearing, active, pinned and untested builds, source, editable assets, logs and saves. Treat superseded builds as review findings that require independent authorization for any action.

Use `queue monitor --profile PRIVATE_LOCAL_JSON --json` only for an explicitly enrolled local scope. Its growth, free-space and hold output is advisory. Report partial coverage, an unknown baseline and local alert transitions. Keep schedules off unless explicitly requested by the operator. At handoff, record delivery and recovery details and offer a fresh read-only review.

## Codex installation review

Run `python3 -B "$cli" codex-check` in the intended trusted profile. It invokes the CLI version and marketplace listing with timeouts. Use `codex-check --offline` on Python 3.11+ to inspect explicit local configuration without the marketplace. Report unavailable or partial coverage. A configured plugin is not proof of runtime activation. Review overlapping skill names by source, enabled plugin IDs by marketplace and cached versions separately. An unavailable catalog, matching bare names, version hashes and disabled or cached copies cannot establish a duplicate. Preserve system-managed skills and profile overrides. Obtain explicit authorization before making changes.

## Independent and shared clients

The CLI works independently. For installation or updates from a trusted checkout use `python3 scripts/install_shared.py --agent NAME`. Repeat `--agent` for any combination of `codex`, `copilot`, `claude`, `gemini`, `cursor` and `opencode`. Use `--agent all` only when the user wants all six destinations created. With no argument it selects existing client homes. Use `--agent agents` for the shared ~/.agents folder. Preserve customizations. Verify `/cleanup` in a fresh chat.

Codex and Copilot share files. Keep each scan's plan ID with its numbered items. Use Git registration to find worktrees, including sibling `<repo>.worktrees` folders. Never infer ownership from a name. Check both agents for active work. Recent local single-folder VS Code chat activity can be detected, but remote, idle, multi-root and unsaved work can be missed. Use `.keep` or local `AGENT_CLEANUP_PROTECT` paths for uncertain cases. Skip anything of uncertain ownership. Session history is review-only. Use `scan --only agents --all --min-size 0` to inspect sizes. For preview-only requests omit `--fetch`, use a temporary XDG_STATE_HOME and stop after the scan. If session metadata is unreadable, resolve the error before rescanning.

On macOS, Windows and Linux, use `scan --only git --all` to review VS Code Copilot ownership. The scanner checks local `agentSessionData` metadata against Git registration. Keep active and uncertain sessions protected. An archived session alone never authorizes deletion. Rescan after upgrading or switching platforms.

## Generated builds, logs and traces

Use this workflow separately from the general cleanup scan. Observe project-specific storage and retention instructions first.

1. When an agent chooses a location for large generated outputs, group them by effort and run under an ignored directory such as `outputs/agent-runs/<effort>/<UTC-timestamp>-<unique-id>/`. Keep logs, traces and generated builds together. Keep credentials, source, editable assets, user documents and irreplaceable deliverables outside. Use `.active` during writes. Close writers, remove `.active`, then create an empty `.archive-ready` file when the run is disposable after archiving. A `.keep` file pins it. Never mark mixed legacy directories based on age.
2. For each effort, preview with `python3 scripts/agent_cleanup.py archive --runs RUNS --destination DEST` using this skill's script path. Check the expected NAS identity and project folder. Inspect links from outside RUNS and pin any dependencies. Always keep at least the two newest eligible runs and seven days. Keep destination paths and NAS identity local. Verify the actual mount source and project identity marker before moving. Defer if uncertain. For Hellcats follow the local hellcats-archive skill at setup and wrap-up, including its separate Mac app procedure and limited authorization.
3. Append `--move` only for an authorized archive. Use an existing dedicated folder on a separate mounted volume. The command checks for open files, verifies SHA-256 on readback and rechecks the source. Report retained items, incomplete transfers, receipt locations and measured space recovered. For macOS app bundles or files requiring resource forks, follow the project's metadata-preserving archive procedure.
4. Use `history --kind run` and `verify RECORD` to check a mounted package. Preview `restore RECORD --to NEW_ABSOLUTE_PATH` under a private local folder. Only append `--apply` with approval. Keep room for a compressed copy and the expanded files. Report any incomplete restore and preserve the archive.
5. Restore only unshared runs archived by this installation. Cross-host restore and receipt indexing are disabled. Use `history --import-receipt ABSOLUTE_PATH` only for an explicitly requested preview. Never use imported records, even with a verified digest or after a retry, to restore a run. Never follow embedded paths.


### NAS connection and handoff

Use `python3 -B "$cli" nas --help` to check a project library. Supply an explicit root, existing relative directory, marker filename, expected library ID and either the expected Mac SMB server/share or a trusted relay and NAS alias. Prefer verified local SMB when it is faster. Check the network route separately. Defer on an identity mismatch. Without `--copy` the check reads only. For an authorized archive upload, use the same arguments with `--copy /absolute/finished.zip`. Verify the returned digest against the source and save the receipt privately. On failure inspect the destination before retrying. Follow the project's independent restoration and metadata checks. Upload never grants retirement permission.

## Large files and project caches

Use `storage --help` for dedicated operations. Read the [storage guide](https://github.com/akira69/agent-custodian/blob/main/docs/storage-maintenance.md). Verify the private mounted destination first. `storage archive` retains the source. Reuse the receipt directory for verification and restore. Pause ahead of shutdown with `--stop-at` in Unix seconds. For approved offline disk or Unreal work, preview `storage qcow` or `storage unreal` with explicit paths and dependency roots. Report blockers, snapshot consequences and observed versus estimated savings. Obtain separate approval before applying each digest. Preserve recovery journals and use `--recover` after interrupted disk installation.

## 1. Scope

Choose what to scan:

- **Specific clients** Use `scan --agent claude` for one client, repeat the flag for a subset (`--agent codex --agent copilot`), or use `--agent all` for every known client. In addition to the six installation targets, scans support `conductor` and `vibe-kanban` worktree locations. Limit results to matching storage and registered worktrees with their artifacts where supported. Use only local `git,artifacts,agents` categories. Omit `--fetch` and `--remote`. Check all clients for protections. Keep unverified worktrees out of client-specific cleanup.

- **This repo** (default): run from inside it with no `--root`. The scan covers this repo, the agent worktree folders (Codex, Copilot via registered Git worktrees, Cursor, Conductor, Vibe Kanban), package caches, agent logs and the trash.
- **Whole machine**: the user says disk full, all projects, or everything. Add `--root <dir>` for each folder that holds their projects. Look for the usual ones (`~/code`, `~/dev`, `~/src`, `~/projects`, `~/repos`, `~/Developer`, `~/Documents/*`). If none of them exist, ask the user.

Narrow with `--only git,artifacts,archives,caches,agents,trash` when the user asks for one kind, e.g. "just branches" → `--only git`. Add `--remote` only when the user wants merged branches deleted on `origin` too.

Done when the scan command is chosen.

## 2. Scan

```
python3 <skill-dir>/scripts/agent_cleanup.py scan --fetch [--root DIR ...] [--only ...] [--remote]
```

If a fetch fails or times out, scan warns on stderr and marks that repository SKIP. Retry the incomplete scan before advising on it. Other successful repositories remain available.

The scan is read-only, apart from `--fetch` updating remote-tracking refs. It prints numbered items in four classes and saves the plan:

- `REMOVE`: merged into the base branch, regenerable, or a worktree whose directory is already gone (unregistering it keeps its branch).
- `NEEDS-DECISION`: holds something unique (uncommitted or ignored files, unmerged or unpushed commits, build output, archives, old logs).
- `KEEP-ACTIVE` and `SKIP`: open PRs, recent work (including merged worktrees with files edited in the last `--recent-hours`), long-lived branches, the main checkout, locked or rebasing worktrees, anything a running process is inside, unmounted drives. Never act on these.

`--help` lists the thresholds (`--stale-days`, `--keep-days`, `--min-size`).

Done when the plan is printed with its reclaimable total.

## 3. One confirmation

For users reviewing directly in a terminal, offer `review --plan PLAN_ID`. A quarantine scan requires `QUARANTINE` after the dry run. A normal scan requires `DELETE` for permanent removal. The picker starts empty and accepts visible IDs after filtering or sorting. Enter cancels. Keep diagnostic rows separate. Never pipe responses, confirm for the user or repeat an action they applied in the picker.

Ask once, using your multi-select question tool if you have one, otherwise a single message, then wait for the answer:

- **REMOVE**, pre-selected, one line per item: id, size, path and note. When there are many, group lines by kind (worktrees, branches, artifacts, caches) and keep each id visible. Say that caches re-download on demand and artifacts come back on the next install or build.
- **Each NEEDS-DECISION item** on its own line, unselected. Show path, size and what is unique in it. Explain that ordinary deletion is permanent. Offer verified quarantine for eligible files and clean linked worktrees.
- **Remote branches**, if `--remote` was used, as a separate question: deleting them affects everyone using the repo.

KEEP-ACTIVE and SKIP get one summary line so the user knows they were seen.

Done when the user has answered.

## 4. Apply

Use the plan ID from the reviewed scan (`plan_id` in JSON) and exactly the item IDs the user picked. A changed or expired plan requires a new scan and confirmation.

For reversible cleanup, run `scan --quarantine --only archives,artifacts` with the requested roots. Preview `apply --plan PLAN_ID --quarantine --dry-run IDS`. After approval remove only `--dry-run`. Use explicit IDs for eligible archives, backups, build outputs and regenerable folders. Never fall back to permanent deletion. Stop on unsupported content, links, busy files, insufficient space or changed permissions. Report each recovery ID and separate retained bytes from net disk change. Local quarantine may consume extra space.

Preview `restore RECORD_ID` or `restore RECORD_ID --to NEW_ABSOLUTE_PATH`. Add `--apply` only for a confirmed restore. The destination must be unused. Restoration keeps the recovery copy. Inspect interrupted operations with `history --json` and `history --claims`. Preserve both copies and any partial output. No automatic expiry or purge.

For clean linked worktrees, use `scan --repo PATH --only git --quarantine --all` and the same explicit preview and apply steps. Review the branch, HEAD, ignored outputs and session state. Skip dirty, locked, busy, ambiguous or active worktrees, submodules and unsupported layouts. Quarantine keeps the branch and a recovery ref in the original repository. Keep that repository and the verified local payload. Never use force for quarantine.

Find worktree records with `history --kind worktree`. Preview `restore RECORD_ID` to re-register the original checkout at the saved commit. If a branch moved, disappeared or is occupied, offer `restore RECORD_ID --detached --to NEW_ABSOLUTE_PATH`. Use a different unused destination and add `--apply` only after approval. Never move an existing branch. If restore stops, inspect `git worktree list` for a partial checkout and preserve it, the ref and the recovery copy.

For retained local files, use `history --json` to inspect each record's hold and eligibility date. Use `hold RECORD_ID` to preserve a copy indefinitely and `unhold RECORD_ID` only when asked to release it. The default is 30 days. Private `retention.json` beside `host-id` supports positive whole `days` and `by_kind` overrides for `archive`, `backup`, `artifacts` and `build-output`. Each copy retains its original minimum.

`purge --expired --json` previews eligible recovery copies. State clearly that purging can remove the last copy. Only after separate explicit approval use `purge --plan PURGE_PLAN_ID ITEM_IDS --apply` with the exact reviewed numbers. Use a fresh purge preview after any hold or policy change. Never include Git recovery refs, worktrees, NAS receipts or unverified records. Report partial failures and preserve records marked `needs-review`.

For explicitly approved permanent removal from a normal scan, use the following command.

```
python3 <skill-dir>/scripts/agent_cleanup.py apply --plan PLAN_ID 1 2 5 9-14
```

Add `--remote` only when the picked ids include remote branches the user approved in their own question. `apply --recommended` takes every REMOVE item; use it only when the user approved all of them and nothing else.

`apply` prints one line per item: done, skipped (changed since the scan, gone, or now in use), refused, or failed with git's reason. Report each one as printed. Leave skipped and refused items in place; the next scan classifies them again. If the plan is more than 24 hours old, `apply` refuses it: scan again and confirm again.

`git worktree remove` refuses a worktree with uncommitted changes. Add `--force` only for ids where the user explicitly accepted losing those changes. A detached worktree's unique commits, and any deleted branch's commits that no remote has, are saved under `refs/agent-cleanup/` before removal.

Done when every picked id has a result line.

## 5. Report

Tell the user:

- how much space was freed;
- what was removed;
- what was left and why;
- for each `agent-data` item, the agent's built-in retention setting named in its note, so the logs stop piling up.

Ordinary apply requires a private, single-link regular `history.jsonl` in local state and creates it if missing. If an audit write fails, stop and verify the reported changes before retrying. A conflicting rescue ref blocks removal. Preserve the pin and review both commits. Quarantine and restore update recovery manifests. Look up both through `history`.

## Optional cross-machine reports

Only with explicit permission, configure private project and run aliases in the local state
directory's `inventory.json` as documented in the README. Use only local paths.
`python3 scripts/agent_cleanup.py inventory export --project ALIAS` prints JSON on stdout.
The old `--to` option is disabled. Never publish automatically. Compare supplied local
`PROJECT-HOST.json` files with `python3 scripts/agent_cleanup.py inventory list --from DIR`.
Read the `reports` array and preserve the advisory warning even when it is empty.
Reports may be stale or incomplete. They cannot prove freshness, absence or ownership
and cannot authorize any action. Shared moves are disabled. Keep the empty `.shared`
marker and any existing shared policy. Never clear holds or claims based on a report.


For a project with explicit participants run `python3 -B "$cli" inventory coordinate --project ALIAS --from DIR` on each machine. It refreshes that host's local evidence and checks the other reports against enrolled IDs. Stop on missing, conflicting, held or stale evidence. Even when totals agree, rescan on the owning machine and use only its own separately approved local plan. Keep shared paths held.

Before creating another Mac package, run `queue prebuild --root DIR --executable NAME --json` on the existing effort. Check the family and working evidence for an existing suitable package. If another package is needed, record the reason and keep working, pinned and active output protected.
