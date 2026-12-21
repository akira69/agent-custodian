# Agent Custodian unified review implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** — Automatically find and explain completed branches, idle worktrees, large generated folders and verified NAS copies through one local queue, with separate explicit actions.

**Architecture** — A Python CLI coordinates private profiles, reports and fresh previews. Independent Git, disk and encrypted archive providers return JSON-compatible findings. An offline HTML report shares VS Code presentation assets and offers no privileged execution.

**Tech stack** — Python 3.9+ standard library, Git, opt-in GitHub CLI and GnuPG. VS Code's existing JS dashboard and local assets. Tests use unittest and Node.

**Spec** — [Approved design](../specs/2026-12-21-cleanup-review-design.md) plus the request to merge VS Code first and reuse its HTML.

## Global constraints

- Keep 1.0.1 commands and install paths compatible. No new required third-party Python dependencies.
- Scans write only private report state. No live fetch into inspected checkouts. Never allow a schedule, profile, imported file or HTML page to authorize mutation.
- Live testing is read-only. Test changes only against disposable fixtures. Preserve all existing local and remote branches and worktrees.
- Recheck identities, freshness and dependencies immediately before execution. Fail closed on incomplete evidence. No force removal, bulk remote defaults or automatic retries.

## Review focus

- A stale or partial provider response must not look like evidence of absence (tasks 1, 2).
- Same branch name in a fork, a second clone, a held release, or an updated target must block selection (task 2).
- Mount aliases, hardlinks, snapshots, missing process visibility and active tasks must not inflate possible savings (task 3).
- Unavailable keys, archive path substitution and loss of the independent source must block retirement (task 4).
- Hostile filenames and forged report data must stay inert in either renderer (task 5).

## Shared contract

Modules under `skills/cleanup/scripts/`. Each provider returns a list of dictionaries. Required fields are `kind, name, status, reason, action, path, group, bytes, savings, volume`. Status values are `ready, investigate, keep, unknown`. Action is a single string, empty for non-actionable findings. Retain JSON evidence in each row. The coordinator adds a stable id and evidence fingerprint, enforces protections and compares the preview with a rescan. No report supplies commands. Use `python3 -B -m unittest discover -s tests -p 'test_queue_NAME.py'` per suite, run it once before implementation for the expected missing behavior, then after implementation for pass. Commit each task's paths separately.

### Task 1 — Coordinator, private state and CLI
- [ ] Write tests/test_queue_core.py covering profile trust, strict schemas, default local mode, overlap locks, partial runs, report deltas, expiring deferrals, owner completion, preview binding and approval mismatches.
- [ ] Add queue_cli.py and queue_core.py. Register `queue` in agent_cleanup.py. Use `queue scan --profile PATH [--github] [--json] [--html PATH]`, preview/action subcommands by explicit IDs and local preview digest. Add immutable report snapshots and last-good state. Revalidate on every action.
- [ ] Run the core suite, check CLI help and commit.

### Task 2 — Branch and worktree review
- [ ] Add tests/test_queue_git.py for the Git matrix in the specification, paginated mocks, held branches, checked-out aliases, mismatches, rescue and lease races.
- [ ] Implement queue_git.py with `scan(profile, github=False)`, `apply(row, profile)` and restore previews. Query local and live branches independently, verify target and PR ancestry, bind protections and open dependencies. Apply one action only with rescue, use existing quarantine for eligible worktrees and retain branches.
- [ ] Test in disposable repositories and commit. Never push to real repositories during tests.

### Task 3 — Disk inventory and handoff
- [ ] Add tests/test_queue_disk.py for nested tasks, generated markers, retention, active checks, sparse duplicates, aliases and fresh owner evidence.
- [ ] Implement queue_disk.py with `scan(profile)`. Honor existing process, session and Multica evidence. Measure allocated bytes once, detect large legacy outputs and duplicates, protect sensitive and ambiguous data, and integrate recovery previews. Add idempotent AGENTS.md diff and separately approved application.
- [ ] Verify fixtures and commit.

### Task 4 — NAS archive, restore and retirement
- [ ] Add tests/test_queue_archive.py for verified encryption and round trips, substitution, unsafe paths, missing evidence, source changes and independent retirement approval.
- [ ] Use queue_archive.py to stage encrypted packages with private receipts, verify the expected mount, exclusive publish and full restore comparison. Expose independent archive, restore and retire actions. Require reverified exact independent data or demonstrated reproduction. Keep failures inspectable.
- [ ] Test using disposable fixtures only and commit.

### Task 5 — Offline HTML, installation and operating guide
- [ ] Add tests/test_queue_html.py and Node coverage for escaping, offline rendering, grouped filtering, totals, independent selection and accessibility.
- [ ] Share VS Code dashboard markup/styles or rendering assets with queue_html.py. Package the same assets with the CLI and VSIX, update scripts/install_shared.py, README.md and skills/cleanup/SKILL.md. Include profile examples, optional daily scheduling, task handoff, recovery instructions and explicit live safety constraints.
- [ ] Run Python, Node, Ruff, install and packaging tests. Commit and inspect a real report in a browser.

### Task 6 — Live validation and final review
- [ ] Exercise read-only discovery on Devbox and the authorized GitHub repositories. Record inventory, limitations and timings privately. Check trustworthy examples against independent GitHub queries. Do not run any live action.
- [ ] Compare source and installed execution, check the final diff and run an independent review. Fix and retest any gaps. Report status and local paths.
