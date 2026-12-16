# Agent Custodian 0.5.3 preview

Install **agent-custodian-0.5.3.vsix** from **Extensions → … → Install from VSIX** in desktop VS Code 1.85 or later. Run **Developer: Reload Window** after upgrading. This single package runs the compiled TypeScript scanner inside VS Code on Windows, macOS and Linux. No bundled executables, external processes, native add-ons or runtime downloads are needed.

1. In a trusted local window, open the Command Palette and run **Agent Custodian · Scan Folder**.
2. Choose a stable local project and select **Scan Folder**. Measurement starts immediately.
3. Follow the entry count, average entries per second, accumulated logical size and elapsed time. Review **Explorer → Agent Custodian Report** for logical bytes, files, folders and skipped entries. Refresh lets you select and measure again. **Show Report** still accepts saved Agent Custodian JSON.

## What gets counted

The scan reads directory metadata only. Each file name counts once, including hard links. The outermost matching directory determines the group. Dependencies include node_modules, vendor and virtual environments. Build output includes build, dist, target, out and .next. Caches include .cache, __pycache__, .pytest_cache and .turbo. Totals do not indicate reclaimable space. No cleanup, recovery actions, uploads or scheduled scans are included.

## Scope and limits

Use trusted, stable local folders. Avoid network or mapped drives, cloud placeholders and folders that other processes are changing. The scanner rejects drive roots and UNC paths. It skips .git, detected symbolic links and junctions, device changes below the selection and subfolders beyond depth 64. It rechecks paths and directory identity and discards results on detected changes. VS Code's filesystem APIs cannot identify every Windows reparse point, mapped drive or mount, or make path checks atomic with directory access. Do not use this preview on untrusted trees.

There is no total time or entry limit. The scanner stops after 30 seconds without filesystem progress. The average counts files, folders and skipped entries. Size counts measured file bytes only. Cancellation discards the scan. An in-flight filesystem call can take longer to return.

## Scan diagnostics

Choose **Show Diagnostics** to review the local report or **Copy Diagnostics** to copy it. Both actions are also available under Agent Custodian in the Command Palette. The last completed or failed measurement is available until another result or window reload. The report includes versions, platform, timing, scan stage, counts and available error codes. It excludes names, paths, file contents and raw error text. Review it before sharing. Nothing is emailed automatically.
