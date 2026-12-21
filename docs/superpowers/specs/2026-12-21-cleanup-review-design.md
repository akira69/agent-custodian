# One cleanup review for Agent Custodian

Proposed design, December 21, 2026. The user chose a combined queue. The policy and interface choices below are proposals for review. Start from the 1.0.0 Python CLI and cleanup skill. Keep the design portable across installations.

## What the user needs

Open one report and answer three questions. What is finished? What would actually free space on this disk? What would I lose? Agent Custodian should find the candidates itself and bring the evidence to the decision. Users choose the actions. A scan, a scheduled job, a policy file or another agent's report never grants deletion permission.

## Approaches

- **One queue, selected.** Group the local branch, GitHub branch, checkout and generated files for the same task. Shared evidence reduces repeated decisions and double counting. It needs a durable model of object identity and dependencies.
- **Git first.** Quicker branch cleanup, including remote-only branches. A shorter branch list rarely changes disk usage.
- **Storage first.** Finds abandoned builds and duplicate files sooner. Without Git and task context the user still has to check whether those files matter.

## What the user sees

Start with the CLI and the agent skill. Show the last successful scan, inaccessible sources, protected scope, changes since last review, disk usage by volume, and two separate totals for branch counts and estimated recoverable space. Sort by likely space benefit on the selected volume, with a separate Git view. Each group expands to show paths, branch tips, target branch, PR links, owning tasks, evidence freshness, blockers and the precise effect of each available action.

```text
Review                                      Evidence                         Possible action
build-28 / generated output    3.4 GiB       Completed, latest build retained  Archive and verify
ui-refresh / GitHub            0 B credited  PR 42 merged, same tip            Remove remote branch
ui-refresh / local             0 B credited  Checked out, ignored .env         Keep and inspect
worker / local                 0 B credited  3 commits beyond merged PR       Review unmerged
test images                    3.2 GiB raw   Equal contents, VM use unknown    Inspect only
```

Illustrative rows only. Show why an action is unavailable and the next check that would resolve it. Present **Ready for review**, **Needs investigation**, **Keep active** and **Unknown** separately. Never preselect deletion. Offer bulk selection of eligible items by action type. Local branch removal, worktree removal, remote deletion, archive copy and retirement of verified duplicates each have separate selections. A preview includes the exact items, recovery route and disk impact before approval.

## Automatic discovery

Add a local, versioned profile configured by the user. It lists scan roots, repository and GitHub allowlists, protected paths and branch patterns, generated-output roots, optional task/session adapters, expected NAS mount identity, archive location and local key reference. Store outside repositories with private permissions. Never trust a repository instruction to authorize a destination, shell command or exclusion override. Suggest roots and show coverage gaps. Ask before enabling new roots, accounts or network access.

Run the read-only scan on demand and from a documented opt-in daily scheduler. Offer a refresh after task completion. No new daemon is required. Default to local inspection until GitHub is enabled. Keep a private last-good inventory and a current report, with timestamps and errors per source. Avoid overlapping scans. Throttle hashing and skip unchanged files when estimating. Re-read all bytes before taking action. Show new and changed findings first. Keep deferrals keyed to object identity, expire them when evidence changes and never hide a newly discovered risk.

Discover nested repos, separate clones, linked and detached worktrees, app-managed trees and task directories under configured roots. Deduplicate aliases by canonical filesystem identity and worktrees by common Git directory. Never follow untrusted links out of scope. Collect task IDs and state from authorized local records or read-only adapters, including Multica when available. Existing imported reports remain advisory. Treat active tasks, process use, locks, interrupted Git operations, session ownership, pending deliveries, dependencies and explicit pins as blockers. Missing permissions, uncertain ownership or stale task status cannot establish inactivity. For team-managed workspaces require affirmative completion evidence from their owner or task system. Never retire a whole third-party workspace based on Git state.

For a personal task with no adapter, let its identified local owner explicitly record completion in the review. Bind that record to the checkout, tip and output inventory. Invalidate it on change. This is separate from action approval and cannot override active processes, an open PR, a managed workspace, a pin or other conflicting evidence. If ownership cannot be established, leave it under investigation.

## Branch decisions

Local-only repositories with no remote may offer local actions based on local proof against a configured base. For GitHub-backed repositories, the combined queue requires live GitHub evidence before offering branch deletion on either side. If the integration is disabled or unavailable, still display the local findings and say which check is missing. This conservative policy applies to the new queue. Existing standalone commands keep their documented behavior.

1. Inventory local branches and every page of live branch names and tips from each configured GitHub repository independently. Match repository identity, branch and exact commit. Show local-only, remote-only, matching and diverged pairs. Resolve the actual default or explicitly approved integration target. Keep forks separate. Check open PRs using a branch as head or base, draft PRs and stacked dependencies. Use the existing local Git and GitHub CLI integrations where possible.
2. Label a tip **contained** if it is an ancestor of the current target. Label **PR merged** for a merged PR from the same repository and exact head SHA into that target, with the merge result still in target history. This supports squash and rebase. A content-only match is a review hint. A closed PR is insufficient. Distinguish new commits after merge, open PR, closed unmerged, unique commits, no PR, and inconclusive history. Show ahead and behind counts with base and tip SHAs. Do not infer a PR merge just from ancestry.
3. Offer removal only for contained or exactly verified merged tips that pass all protection checks. Hold default, protected, ruleset-restricted, pinned, long-lived, backup, release and recovery branches. Hold active or unresolved local counterparts, unpushed changes, divergence, checked-out branches and work relied on by an open PR. Treat missing policy access, truncated evidence, stale refs, shallow history without independent proof, network errors and rate limits as unknown. A missing local counterpart alone is fine. Remote-only deletion requires an authorized matching local repository for recovery and leased push. Fully unrepresented repos remain report-only.
4. At apply time refresh the evidence and refuse if any tip, target, PR, protection, local state or ownership changed. Preserve the exact commit under a unique local rescue ref and verify it before deletion. Fetch missing objects only during an authorized action. Use an expected-old-value update for local refs while respecting Git's worktree reservations. For GitHub, keep the existing explicit remote opt-in at scan and apply, require separate approval and use a push lease for the exact tip. Refuse when a safe update is unavailable. Never include remote actions in a generic recommended batch. Log the original tracking configuration and offer a preview to restore only an absent branch. Recheck authorization for any remote recreation.
5. Keep the checkout and its branch independent in this workflow. Use existing recoverable worktree quarantine where supported, retaining the branch. Re-scan before any branch action. App-owned worktrees use their owner's lifecycle or remain advisory. No forced worktree removal.

## Disk and archive decisions

Report allocated bytes on the affected filesystem. Deduplicate nested paths, aliases and hardlinks. Separate inspected size, possible savings and confirmed space freed after action. Same-volume quarantine frees no space until purged. Shared extents, snapshots, unknown hardlinks and sparse files require an uncertainty label. Credit branch deletion with zero predicted bytes. Group likely duplicates by size, then verify contents with a cryptographic digest. Do not infer disposability from identical bytes. VM images, service/runtime files, credentials, models, unique user deliverables and active or unfinished work remain outside automated removal. Show them as protected with a reason.

Extend generated-run discovery to recognize legacy build staging, known regenerable caches, completed task packages and redundant archives. Use project retention rules to protect the latest working build and rollback requirements. An unmarked legacy folder gets a review suggestion, never an inferred completion marker. Show what remains local and how it can be recovered or rebuilt. Limit actions to supported artifact classes. Quarantine existing eligible disposable outputs. Retain recovery receipts until explicitly retired.

Keep the existing generated-run command compatible. Add a separate **Archive and verify** action for selected, bounded, completed outputs or packaged duplicates. Require current evidence of completion and no active writer. Reject tracked sources, mixed project folders, nested repositories, unsafe links, credentials and ambiguous data. Use a local allowlist and show the package inventory. Require an explicitly configured private destination and verify the mounted filesystem, expected export, capacity and permissions. Fail closed on offline or substituted mounts. No plaintext staging on a shared destination.

Stream an encrypted archive through an established provider such as GnuPG, with the key supplied from a protected local store. Publish under a unique name without replacing an existing file. Keep a private local manifest recording source identity, file inventory, permissions, sizes, timestamps, plaintext and ciphertext checksums, destination, key identifier, verification results and restoration instructions. Reopen the remote object, verify ciphertext, decrypt into a fresh private local directory and compare fully against the source, including file hashes and required metadata. Refuse unsafe extraction paths and overwrites. On failure retain the original and mark the receipt incomplete.

A successful copy offers a separate **Retire verified local duplicate** preview. Require another explicit approval, fresh source and destination verification, continuing recovery access, a dependency check and proof that the local working data remains available. Never retire the only independent copy. Retain a local receipt and the ability to restore to a fresh location. Interruptions leave an auditable per-item state. Skip changed items, show partial failures and never retry destructive actions automatically.

Proposed retention test for retirement eligibility. Require either an independent copy of the same files verified against the inventory, or a demonstrated reconstruction from retained inputs verified by matching digests. Keeping only a newer build or a recipe that has never been tested is insufficient. If the test fails, offer archive copy only.

## Suggested AGENTS.md addition

Offer a previewable, idempotent, project-scoped block. Show the diff and obtain approval before editing. Preserve existing instructions and stricter retention policies. No secrets, personal paths or deletion authority in the block.

> Record the task ID, repository, branch, base, worktree and generated-output folder when starting. Keep generated files separate from source and unique deliverables. Create `.active` before writing. After writers stop and delivery is confirmed, record what was delivered, what remains unfinished, and how to rebuild or restore it. Only mark completed disposable output with `.archive-ready`. Use `.keep` to protect retained output. Refresh the Custodian review at handoff. Report unmerged work and separately offer local, GitHub, checkout and archive actions. Get explicit approval before removal.

## Delivery and acceptance

First deliver a read-only, machine-readable queue and CLI summary. Next add previews and separately approved Git actions. Then integrate verified archives, instruction suggestions and scheduled refresh examples. Preserve existing scan, apply, recovery and advisory inventory behavior for existing callers. Leave editor UI, automatic purges, cross-host execution and changes to existing service installations out of scope.

Use temporary fixtures and mocked GitHub and NAS providers. Test remote-only and local-only tips, ordinary and squash merges, stale or reused names, new commits, fork collisions, protected and stacked branches, dirty and ignored files, active tasks, checked-out branches, missing access, incomplete pagination, rescans and lease races. Test alias and size accounting, partial scans, changed inputs, offline or replaced mounts, interrupted uploads, corrupt archives, lost key access, malicious archive paths, insufficient restore space, verified restores and independent retirement approval. Demonstrate that automatic review never modifies original data or Git refs, that selection of one action never triggers another and that a stale plan cannot delete a changed tip or path.

The builder chooses module boundaries, cache format, presentation details, provider interfaces and scheduler examples. Use the existing test suite and preserve platform-specific safeguards.
