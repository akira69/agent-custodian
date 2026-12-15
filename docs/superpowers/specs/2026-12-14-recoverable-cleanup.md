# Recoverable cleanup and verified storage

Product decisions proposed on December 14, 2026. The baseline is [agent-cleanup 2.1.1](https://github.com/akira69/agent-cleanup/commit/deed56951a5834c66d64e5409ffd11f5946498ed). Commands below describe future releases.

## Purpose

Help developers make three decisions. What occupies space? What can move safely? How do I recover it? Begin with reversible cleanup. Keep the existing Python scanner, CLI, installer and `/cleanup` skill. A new project can keep its Git ancestry and credit upstream while owning a different release schedule.

## Repository boundaries

- Keep the original fork as a contribution workspace. Build one topic at a time directly from the upstream tip. Start with VS Code Copilot protection and its tests. Keep executable lookup hardening, independent client selection and optional native Windows support separate. Adapt each change to upstream's file layout. Avoid pulling in new archive imports, unrelated CI edits or product branding.
- Keep the complete product, including mounted storage, receipts, multi-client installation and recovery, in the standalone repository. Preserve authorship, the original MIT notice and source links. Check asset and code permissions separately before importing anything new. Do not copy competing implementations or promise their compatibility.
- Preserve the existing command name, `skills/cleanup`, `agent_cleanup.py`, environment overrides and managed-install record. Keep the previous installation usable. No automatic replacement of a customized skill.
- A change in repository or release must never let one installation apply another installation's plan. Version recovery data explicitly. Keep prior readers or document a read-only export path before changing formats.

## User journeys and boundaries

| Capability | Observable outcome |
|---|---|
| Quarantine | A reviewed item leaves its working location only after a durable record and verified recovery copy exist. Report net free space separately from bytes staged. Local quarantine on the same disk can free zero bytes. |
| Retention | Private local defaults, per-kind overrides and per-record holds. Proposed default is 30 days before purge eligibility. Expiry alone never deletes a copy. |
| Restore and search | Locate a record by project, client, kind, date, path or ID. Preview a restore. Verify content and restore to an unused destination. A missing volume or conflict leaves the recovery copy intact. |
| Git worktrees | Restore a clean linked checkout at the recorded commit with Git registration, including a detached checkout. Preserve ignored bytes. Preserve another checkout's branch and any later commits. Dirty, locked, active and ambiguous cases remain blocked in reversible mode. |
| Diagnostics | Show large agent stores, stale dependencies, databases and Codex checkpoint refs without changing them. Distinguish measured bytes, estimates and shared or unknown storage. |
| Review | An optional terminal picker lets users filter, inspect, select and preview exact plan IDs. The CLI, skill and JSON output share the same rules. |
| NAS | Make completed runs searchable and recoverable. Verify both transport integrity and restored contents. Keep two newest eligible runs and at least seven days. Never auto-mark a mixed directory. |
| Multiple computers | Share a minimal opt-in inventory through an existing private mounted folder. Only the owning machine may authorize a local change. Active or unresolved work elsewhere prevents automatic selection of a shared resource. |
| Automation | Offer opt-in scheduled inventory and retention reminders. No background deletion, hook installation, uploads or service by default. |

## Safety contract

Python 3.9+ on macOS, Linux and WSL. Native Windows is optional, tested with CPython 3.13 and Git for Windows. Stay within the standard library plus existing external tools. Support a standalone CLI and one, several or all configured clients. A scope filter never turns off another client's protections.

Keep the 24-hour cleanup plan limit. Revalidate fingerprints, scope, repository and session state immediately before acting. Never let `--force` override an active session or uncertain ownership. Keep conversation history, credentials and unknown databases outside cleanup actions. Leave checkpoint and database diagnostics read-only. A diagnostic observation cannot become deletion approval.

Reversible mode must never fall back to deletion. External cache purges, remote branch deletion, emptying trash and destructive database work cannot promise full recovery. Keep these clearly separate, with explicit confirmation for irreversible operations. Reject unsupported metadata and files whose contents or privacy cannot be preserved. Never log file contents, tokens or conversation text.

## Agent Custodian 1.0.0 release test

Agent Custodian has its own release sequence. The first stable release is `1.0.0` once the implementation and release checks are complete. Keep the development version distinct from the stable release. Retain product and schema checks across the migration.

Demonstrate a round trip using a disposable Git repository and a separate private test volume. Compare restored bytes to the original inventory, verify the branch and registration, and measure real free space before and after. Pilot one reproducible build workflow only after these checks. Measure time, bytes, skips and failed recoveries. Stop rollout on any lost byte, wrong target, unexpected overwrite or cross-machine action. Leave mixed historical data under manual review.

## Design references

Study [quarantine and retention](https://github.com/mlangTse/agent-janitor), [manifest search and worktree restoration](https://github.com/auliamnaufal/agent-janitor), [checkpoint diagnostics](https://github.com/Yybe/Agent-Janitor) and [interactive review](https://github.com/williamjeong2/agent-gc). The [upstream project](https://github.com/luchasarie/agent-cleanup) remains the source of the original cleanup engine.
