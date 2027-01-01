<p align="center">
  <img src="https://raw.githubusercontent.com/akira69/agent-custodian/main/vscode/icon.png" alt="Agent Custodian logo" width="96" height="96">
</p>

# Agent Custodian

Find out which folders take up the most space in your projects. Compare scans, inspect build output and preview cleanup in **VS Code on Linux, macOS and Windows**.

[Visual walkthrough](https://github.com/akira69/agent-custodian/blob/main/docs/visual-guide.md) · [Extension manual](https://github.com/akira69/agent-custodian/blob/main/docs/vscode.md) · [All guides](https://github.com/akira69/agent-custodian/blob/main/docs/README.md)

## Scan a folder

1. Open a trusted local workspace in VS Code 1.85 or later.
2. Press **Ctrl+Shift+P** (**Cmd+Shift+P** on macOS) and run **Agent Custodian · Scan Folder**.
3. Choose a project, then open **Explorer → Agent Custodian → Report → Overview**.

![VS Code showing the largest folders and storage used by dependencies, build output and caches](https://raw.githubusercontent.com/akira69/agent-custodian/main/assets/screenshots/vscode-overview.png)

Scans are read-only and run locally without Python. Scan the same folder again to see what changed under **Storage Trends**.

**If a scan stops**, check the notification. The selection limit is 1,000,000 entries across all folders, including excluded entries. Scan smaller subfolders separately. A timeout means 30 seconds without filesystem progress. Check the disk or synced files and retry on a local subfolder. Run **Agent Custodian · Show Diagnostics** for counts, elapsed time and the system error code when available. An interrupted scan cannot supply a new cleanup inventory.

## Local cleanup

Choose **Cleanup → Select items for preview**. Check each folder and its size. Selecting **OK** saves your choices for review and leaves the files in place.

![Previewing two folders in VS Code before deciding whether to move them to Trash](https://raw.githubusercontent.com/akira69/agent-custodian/main/assets/screenshots/vscode-preview.png)

Moving eligible folders and ignored artifacts to **Trash** or the **Recycle Bin** requires confirmation of the full paths. **Removing a merged Git worktree is permanent.** It requires separate confirmation and keeps the branch. [Read the safety checks](https://github.com/akira69/agent-custodian/blob/main/docs/vscode.md#local-cleanup).

## Open a cleanup review

Open a saved JSON report and run **Agent Custodian · Show Cleanup Review** to filter findings in VS Code. You can also open an [offline HTML report](https://github.com/akira69/agent-custodian/blob/main/docs/visual-guide.md#read-an-offline-html-report) in a browser. Imported reports cannot authorize cleanup.

![Offline HTML dashboard showing disk allocation, package caches, duplicate files and review filters](https://raw.githubusercontent.com/akira69/agent-custodian/main/assets/screenshots/html-review.png)

For Multica workers that give each issue its own scratch directory, use the [CLI to verify checkout ownership](https://github.com/akira69/agent-custodian/blob/main/docs/multica-inventory.md#confirming-a-batch-on-a-busy-worker) while unrelated jobs run.

[Scan settings](https://github.com/akira69/agent-custodian/blob/main/docs/vscode.md#multiple-folders-and-scan-settings) · [Create a report](https://github.com/akira69/agent-custodian/blob/main/docs/space.md) · [Release notes](https://github.com/akira69/agent-custodian/blob/main/CHANGELOG.md) · [Report an issue](https://github.com/akira69/agent-custodian/issues)
