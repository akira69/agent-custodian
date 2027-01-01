# Agent Custodian changelog

## 1.11.1 · 2027-01-01

- Warn when the requested worker disk minimum cannot be assigned to exactly one measured filesystem. Keep the scan available and list the measured IDs.
- Index ticket evidence once per review and consolidate repeated hints while preserving conflicting owners, source receipts and active-run holds.

## 1.11.0 · 2027-01-01

- Check build reuse and working proofs before packaging, preview completed-run retention and forecast disk pressure per filesystem.
- Review ticket ownership, shared allocations, external dependencies and independent restore evidence while preserving existing holds.
- Pause and resume local reviews in memory. Retry affected projects and keep incomplete measurements separate from cleanup and trends.
- Retry busy folders during review, retain stable measurements and explain scan failures without enabling cleanup from incomplete results.

## 1.8.1 · 2027-01-01

- Report oversized scans, timeouts and paths with incomplete coverage. Keep partial inventories out of approvals.
- Show optional package and local Docker estimates separately from scoped folder totals. Distinguish decimal and binary units, worker claim thresholds and measured free-space changes.
- Group ticket evidence without counting nested checkouts twice or treating a catalog match as a verified restore.

## 1.8.0 · 2026-12-31

- Count intermediate Mac apps under `tmp` and preview a project's working-version target without releasing pins or changing generic archive limits.
- Check Codex startup, plugin versions and skill name overlaps for one profile.
- Verify Mac SMB or SSH relay destinations and optionally copy an archive with SHA-256 verification and no replacement.
- Refresh local inventory evidence and flag missing or conflicting participant reports before host-by-host review.

## 1.7.0 · 2026-12-29

- Protect enrolled working builds by family in local reviews and apply-time checks. Standalone purge checks the original path and current holds before permanent removal.
- Run steady-state local storage monitoring with private, bounded history. Compare project growth and free-space changes independently and report local warning transitions without creating approvals.
- Check nested Mac app builds and staging copies before packaging. Review tested-build proof, repeated outputs and rising allocation without granting cleanup approval.
- Open monitor JSON in Show Cleanup Review. Review refreshed project instructions separately before changing a managed guidance block.

## 1.6.0 · 2026-12-29

- Archive each enrolled Linux release directory or standalone Git checkout as its own encrypted object. A verified receipt follows independent readback, extraction, offline checks and a final source comparison.
- Approve exact or portable directory restore to a new location, including when the original is absent. Portable restore relocates internal absolute links. Keep runnable releases and checkouts protected from retirement.
- Require separately confirmed key recovery for generated-run retirement. Restore retained archives with a historical key through the same private profile.
- Independently verify a nominated secondary npm install using a private offline cache. Approve quarantine separately and restore through the existing local recovery workflow. Rebuild and quarantine both report zero reclaimed bytes.

## 1.5.0 · 2026-12-29

- Rank storage findings by filesystem pressure and enrolled project in the terminal, private JSON, standalone HTML and VS Code. Count shared file identities once and leave unknown recoverable bytes visible.
- Compare explicitly enrolled npm installations against local independent references. Review versioned VS Code test runtimes, enrolled ZIP installers and Unreal intermediates while preserving project data and existing action requirements.
- Scoped Orbit previews explain why a matching worker history still requires trusted proof of exact checkout retirement.

## 1.4.4 · 2026-12-28

- Multica checkout reviews can verify unrelated running jobs on workers with [separate scratch directories per issue](https://github.com/akira69/agent-custodian/blob/v1.4.4/docs/multica-inventory.md#confirming-a-batch-on-a-busy-worker). The default still holds a batch when scratch paths are missing.

## 1.4.3 · 2026-12-28

- The VS Code Marketplace page now shows the project logo, folder dashboard, cleanup preview and offline HTML report. Follow the visual walkthrough or open the complete extension manual from the listing.
- The GitHub README now links to task-specific guides for installation, disk usage, Git cleanup, recovery and archiving.
- The CLI adds storage maintenance commands for resumable file archives, offline QCOW2 compaction and Unreal cache review. The CLI and skill now report 1.4.3. Run a fresh scan after upgrading.

## 1.4.2 · 2026-12-28

- VS Code protects hidden files and documents inside ignored artifact folders. Filtered plans and specs suppress finished-work and leftover suggestions. Scan progress and the dashboard use the same size formatter.
- The CLI deletes a local branch only at its reviewed commit. It reports partial removals in the terminal and history, exits with status 1 and counts only reported Docker savings.
- `history --claims` shows queue locks. Live Multica scans support matching `queue complete` and `queue defer` commands. Repeated scans keep current and last-good reports without adding a full historical copy each time. Existing snapshots and receipts stay intact.
- The installer verifies staged files before updating each client and rolls back replacements on write errors.
- Run a fresh scan before applying a plan from an earlier version.

## 1.4.1 · 2026-12-28

- VS Code on Linux and macOS now supports the same confirmed local cleanup as Windows. Eligible folders and ignored artifacts go to Trash. Merged worktree removal requires separate confirmation and keeps the branch.
- Cleanup checks ownership, permissions and filesystem boundaries under your Linux or macOS home directory. Close terminals using the selected folders before confirming.
- The CLI and skill now report 1.4.1. Run a fresh scan before applying a plan from an earlier version.

## 1.4.0 · 2026-12-27

### Linux CLI

- Find generated Orbit caches left behind when a checkout disappears. Run `queue orbit --root DIR` to see potential savings before removing anything.
- Protect a project with `--exclude NAME` or narrow the preview to specific graphs with repeated `--only ID` options.
- Custodian holds existing checkouts, queued refreshes, open graphs and uncertain paths. It checks the selection again before removal and stops if it cannot verify process access.
- Approval expires after 15 minutes. Cleanup preserves Orbit’s manifest, revision databases and lock files. The CLI reports the observed free-space change separately from the estimated size.

### VS Code

- Open a private `queue orbit --json` preview with **Agent Custodian · Show Cleanup Review**. Compare eligible graphs and inspect why other entries are held.
- The extension keeps this view read-only. Use the Linux CLI to approve a selection. The saved JSON can contain private paths and an approval code.

## 1.3.1 · 2026-12-26

- Published the extension as **Finch13.agent-custodian** with guided Multica setup and shared cleanup reviews for Git, workers and storage.
