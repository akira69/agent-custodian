# Visual guide to Agent Custodian

[All guides](README.md) · [Agent Custodian](../README.md)

Use **VS Code** to scan a project and preview local cleanup. If you already have an HTML report, [open it in your browser](#read-an-offline-html-report). These examples use separate sample folders so you can see how to read each view.

## Scan a folder in VS Code

1. Install [Agent Custodian](https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian) and open a trusted local workspace on Linux, macOS or Windows.
2. Open the Command Palette with **Ctrl+Shift+P** or **Cmd+Shift+P** on macOS. Run **Agent Custodian · Scan Folder** and choose a project.
3. In **Explorer**, expand **Agent Custodian → Report** and select **Overview**.

![VS Code Explorer and the Atlas storage dashboard showing dependencies, build output, caches and other files](../assets/screenshots/vscode-overview.png)

In the sample project, **Dependencies** accounts for 15.97 MiB of the 33.41 MiB measured. Expand **Largest Folders** to find the directories behind that number. A folder's size alone cannot tell you how much space you can safely recover.

Scan the same folder again in the same workspace to compare results under **Storage Trends**.

## Preview a cleanup

Expand **Cleanup** and choose **Select items for preview**. Select only folders you know how to rebuild. You can cancel with **Esc**.

![VS Code preview picker with web/node_modules and api/build checked and a reminder that the preview changes no files](../assets/screenshots/vscode-preview.png)

In this example, **OK** puts two folders under **Selected for review**. It leaves both on disk. Check for local edits and unique build outputs before continuing.

Moving folders to **Trash** or the **Recycle Bin** requires separate confirmation. Review the full paths in that dialog. **Removing a merged Git worktree is permanent** and uses a separate Git check. See [local cleanup requirements](../vscode/README.md#local-cleanup) for protected paths and other reasons an action may be unavailable.

## Read an offline HTML report

Open a trusted report in a browser with JavaScript enabled. It works offline. You can explore the findings without installing VS Code or running commands. Keep the file private because it can contain full paths and branch names.

![Offline report showing disk allocation, cache sizes, six sets of duplicate files and filters for 14 findings](../assets/screenshots/html-review.png)

**Disk allocation** shows how the measured space is distributed. **Space to review** highlights caches and possible extra copies. The categories can overlap, so adding the figures can overstate potential savings.

### Narrow the findings

1. Under **Findings**, change **Show** to **Caches to review**. The sample narrows from 14 findings to four.
2. Expand a row to inspect its path and the reason for review. For example, check that you can download a package again before clearing a cache.
3. Use **Reset filters** to return to the full list.

![The browser report filtered to four caches, each marked Needs investigation with a reason and allocated size](../assets/screenshots/html-filter.png)

The browser never performs cleanup. To create a report, follow the [disk space guide](space.md#find-disk-space-on-macos-and-linux) for macOS or Linux, or the [combined review guide](queue.md) for a profile that includes Git and project data. To view a saved JSON snapshot instead, use [Show Cleanup Review in VS Code](../vscode/README.md#open-a-cleanup-review).
