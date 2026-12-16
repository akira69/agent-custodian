# Agent Custodian 0.6.0 preview

Install **agent-custodian-0.6.0.vsix** from **Extensions → … → Install from VSIX** in desktop VS Code 1.85 or later. Run **Developer: Reload Window** after upgrading. This single package runs the compiled TypeScript scanner inside VS Code on Windows, macOS and Linux. No bundled executables, external processes, native add-ons or runtime downloads are needed.

## Explorer → Agent Custodian

Choose **Scan Folder** for a local project, or **Scan Agent Storage** to pick a single Codex, Claude Code, Copilot, Cursor, VS Code, Gemini CLI, OpenCode, Conductor or Multica location. These are suggested paths and may not exist on your computer. For a custom location use Scan Folder. Selection starts a read-only scan immediately. No background discovery runs.

- **Report** shows measured totals and expandable categories. Open **Other** to browse its folder sizes, file types and 20 largest files. File types are inferred from extensions. The largest-file list also appears in the other totals, so do not add these numbers together.
- **Report → Largest Folders** ranks folders by total logical size within their parent. Expand a folder to drill down, with 50 entries per page. Use the folder action to reveal it in VS Code or the system file manager. A file row reveals its containing folder.
- **Agents & Worktrees** shows known folder conventions, possible worktrees and session storage inside your selection. Names are hints. The extension does not verify ownership, Git registrations, merge state or active sessions.
- **Cleanup** groups dependency, build and cache folders unchanged for at least 14 days. It excludes recent, incomplete and marked trees, detected agent and session locations and certain sensitive or hard-linked files. Expand exclusions to see the reason. The size is the logical total to review. It is neither guaranteed savings nor a deletion recommendation. Git tracking, process usage, holds and recovery have not been checked. No operation is applied.

- **Report → Overview** opens the editor dashboard. Use Name and Size to sort. Report also ranks the largest 20 files and file types across all categories.
- **Recovery & History** and **Runs & Inventory** show current limitations, scan diagnostics and access to a saved report. No recovery state or live Multica task data is inferred.
- **Storage Trends** compares completed scans of the same location, directory identity and scan mode. It shows changes in logical size by category and detected agent. Agent totals overlap categories and count only the outermost recognized location. Skips can affect comparisons. VS Code workspace state keeps up to 30 samples per location and 120 overall, including a hashed location identifier, timestamps, skipped counts and aggregates. No file names or raw paths are stored in trends. Clear Workspace Trends removes the stored history for this workspace. The current scan remains visible.

Folder paths and up to 20 large file names per list are kept in the local view until another scan, a workspace change or a reload. **Show Report** displays a saved Agent Custodian JSON report from the active editor under Report. Saved summaries do not contain a live folder index.

## What gets counted

The scan reads directory metadata only. Each file name counts once, including hard links. The outermost matching directory determines the group. Dependencies include node_modules, vendor and virtual environments. Build output includes build, dist, target, out and .next. Caches include .cache, __pycache__, .pytest_cache and .turbo. Totals do not indicate reclaimable space. No cleanup, recovery actions, uploads or scheduled scans are included.

## Scope and limits

Use trusted, stable local folders. Avoid network or mapped drives, cloud placeholders and folders that other processes are changing. The scanner rejects drive roots and UNC paths. It skips .git, detected symbolic links and junctions, device changes below the selection and subfolders beyond depth 64. It rechecks paths and directory identity and discards results on detected changes. VS Code's filesystem APIs cannot identify every Windows reparse point, mapped drive or mount, or make path checks atomic with directory access. Do not use this preview on untrusted trees.

There is no total time or entry limit. The scanner stops after 30 seconds without filesystem progress. The average counts files, folders and skipped entries. Size counts measured file bytes only. Cancellation discards the scan. An in-flight filesystem call can take longer to return.

## Scan diagnostics

Choose **Show Diagnostics** to review the local report or **Copy Diagnostics** to copy it. Both actions are also available under Agent Custodian in the Command Palette. The last completed or failed measurement is available until another result or window reload. The report includes versions, platform, timing, scan stage, counts and available error codes. It excludes names, paths, file contents and raw error text. Review it before sharing. Nothing is emailed automatically.
