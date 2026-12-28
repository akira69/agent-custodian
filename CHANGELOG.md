# Agent Custodian changelog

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
