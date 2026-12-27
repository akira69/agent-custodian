# Agent Custodian changelog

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
