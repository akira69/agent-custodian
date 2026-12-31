<p align="center">
  <img src="skills/cleanup/scripts/icon.png" alt="Agent Custodian logo" width="112" height="112">
</p>

<h1 align="center">Agent Custodian</h1>

<p align="center">
  Find what takes up space in your projects and review what you can safely clean up.<br>
  Inspect Git worktrees, build output, dependencies and caches while protecting active work.
</p>

<p align="center">
  <a href="https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian">Install for VS Code</a> ·
  <a href="https://github.com/akira69/agent-custodian/releases/latest">Latest release</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

| [VS Code dashboard](docs/visual-guide.md#scan-a-folder-in-vs-code) | [Offline HTML report](docs/visual-guide.md#read-an-offline-html-report) |
| :---: | :---: |
| [![VS Code showing project folders and storage by category](assets/screenshots/vscode-overview.png)](assets/screenshots/vscode-overview.png) | [![Browser report showing disk allocation, caches and duplicate files](assets/screenshots/html-review.png)](assets/screenshots/html-review.png) |

See the [host maintenance guide](docs/host-maintenance.md) for Codex checks, Mac package retention, verified NAS copies and coordinated review.

## Install

**VS Code on Linux, macOS or Windows** — [Install the extension](https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian). In a trusted local window, run **Agent Custodian · Scan Folder** from the Command Palette. Open **Explorer → Agent Custodian → Report → Overview** to see the results. [Follow the visual guide](docs/visual-guide.md).

**Browser** — Open a [saved HTML report](docs/visual-guide.md#read-an-offline-html-report) locally to filter findings and inspect paths. The report works offline and never runs cleanup commands. [Create a report](docs/space.md).

<a name="use"></a>

**CLI or coding agent** — [Install the Python CLI or the `/cleanup` skill](docs/install.md) for Claude Code, Codex, Cursor, Gemini CLI, OpenCode or GitHub Copilot. [Preview your first cleanup](docs/cleanup.md).

## Safety

Scanning a folder in VS Code is read-only. The extension asks you to confirm the paths before moving eligible files to Trash or the Recycle Bin. **Removing a merged worktree in VS Code is permanent** and keeps its branch. Ordinary CLI `apply` can permanently delete files. Use <a name="quarantine-and-restore"></a>[quarantine and restore](docs/recovery.md) for supported items.

## Guides

| Task | Guide |
| --- | --- |
| Find disk space | [Caches and duplicates](docs/space.md) · <a name="selective-orbit-cache-cleanup-on-linux"></a>[Orbit on Linux](docs/space.md#selective-orbit-cache-cleanup-on-linux) · [Diagnostics](docs/reports.md) |
| Review projects and workers | <a name="combined-review"></a>[Git and storage](docs/queue.md) · [Multica](docs/multica-inventory.md) · <a name="check-capacity-before-dispatch"></a>[Capacity checks](docs/queue.md#check-capacity-before-dispatch) |
| Archive or restore work | <a name="archive-generated-agent-runs"></a>[Agent runs on a NAS](docs/archives.md) · [Large files and development caches](docs/storage-maintenance.md) · <a name="search-cleanup-history"></a>[Cleanup history](docs/recovery.md#search-cleanup-history) |
| Get help | [Safety checks](docs/reference.md#safety) · <a name="faq"></a>[FAQ](docs/reference.md#faq) · [All guides](docs/README.md) · [Issues](https://github.com/akira69/agent-custodian/issues) |

[MIT license](LICENSE) · Built on [agent-cleanup](https://github.com/luchasarie/agent-cleanup) and [its development fork](https://github.com/akira69/agent-cleanup/tree/main). [Contribute](docs/development.md).
