# Agent Custodian guides

[Project home](../README.md) · [Visual guide](visual-guide.md) · [Release notes](../CHANGELOG.md)

## Get started

| I want to… | Start here |
| --- | --- |
| Explore a project without using a terminal | [Scan a folder in VS Code](visual-guide.md#scan-a-folder-in-vs-code) · [Extension manual](vscode.md) |
| Read a report someone sent me | [Explore an offline HTML report](visual-guide.md#read-an-offline-html-report) · [Open JSON in VS Code](vscode.md#open-a-cleanup-review) |
| Install the CLI or the `/cleanup` skill | [Installation](install.md) · [Choose a client](install.md#choose-a-client) · [Windows setup](install.md#native-windows-experimental) |
| Scan and preview before changing files | [First scan](cleanup.md) · [Terminal review](cleanup.md#review-in-a-terminal) · [Limit the scan to specific agents](cleanup.md#limit-a-scan-to-selected-clients) |

## Investigate disk usage

- [Find large caches and duplicate files](space.md) and generate a private HTML report.
- [Review Orbit graph caches on Linux](space.md#selective-orbit-cache-cleanup-on-linux) after a checkout disappears.
- [Inspect storage and create diagnostic reports](reports.md), including [scheduled examples](reports.md#optional-weekly-examples) and [inventory across computers](reports.md#opt-in-inventory-reports).
- [Review Git, GitHub and storage together](queue.md). Set up a private profile, compare scans and inspect [receipts after an interruption](queue.md#receipts-and-interruptions).
- [Connect Multica](multica-inventory.md#check-the-connection), [review worker checkouts](multica-inventory.md) or [check capacity before dispatch](queue.md#check-capacity-before-dispatch).

- [Check existing Mac application builds before packaging](queue.md#warn-before-packaging-another-mac-app).
- [Track local storage growth and alert transitions](reports.md#local-storage-monitor).

## Protect and recover work

- [Quarantine and restore](recovery.md) eligible files or [recover a linked worktree](recovery.md#recover-a-git-worktree).
- [Manage retention and holds](recovery.md#retention-and-holds) and [inspect history or interrupted claims](recovery.md#search-cleanup-history).
- [Archive completed agent runs](archives.md) to a mounted volume and [restore a run](archives.md#restore-a-run).
- [Maintain large files and development caches](storage-maintenance.md) with resumable copies, NAS verification, offline QCOW2 compaction and Unreal cache checks. Check that your installed CLI offers `storage --help` before using these commands.

## Reference and support

[What the scanner finds](reference.md#what-it-finds) · [Agent folders](reference.md#agent-folders-it-knows) · [Safety checks](reference.md#safety) · [FAQ](reference.md#faq) · [Development](development.md) · [VS Code testing](../vscode/TESTING.md) · [Report an issue](https://github.com/akira69/agent-custodian/issues)
