# Agent Custodian 0.4.3 preview

Upgrading from a previous preview? Install this VSIX in the same VS Code profile, then run **Developer: Reload Window**. The scan confirmation shows **Agent Custodian 0.4.3**. The old 250,000-entry warning came from 0.3.0.
Download the VSIX matching your desktop and install it from **Extensions → … → Install from VSIX** in VS Code 1.85 or later. The TypeScript scanner runs in VS Code. A small bundled native helper lists directory metadata. No Python, external Node installation, Git, repository, report file or network connection is required.

1. In a trusted local window run **Agent Custodian · Scan Folder** from the Command Palette.
2. Pick a small, stable local project and confirm **Scan**.
3. Open **Explorer → Agent Custodian Report**. Use the refresh icon to choose and measure again. **Show Report** still accepts saved Agent Custodian JSON from the active editor.

The scan is read-only. It reports logical bytes per file name, including repeated hard links. The outermost matching folder determines the group. Dependencies include node_modules, vendor and virtual environments. Build output includes build, dist, target, out and .next. Caches include .cache, __pycache__, .pytest_cache and .turbo. Totals do not indicate reclaimable space.

Use local folders only. Drive roots, shares and remote windows are unsupported. The scanner skips .git, links and subfolders beyond depth 64. Windows also excludes reparse points and offline files. A changed or inaccessible folder can stop a scan. The notification counts files, subfolders and skipped entries as they arrive. Elapsed time starts after confirmation. Scans have a five-minute time limit. There is no fixed entry-count cutoff. Confirmation expires after two minutes. A scan with no progress for 30 seconds stops. Retry on a smaller, stable folder. No file contents are read during measurement. No cleanup, recovery actions, uploads or scheduled scans are included.

## Scan diagnostics

After a scan fails, choose **Show Diagnostics** to review the report or **Copy Diagnostics** to put it on your clipboard. Both actions are also available under Agent Custodian in the Command Palette. The most recent completed or failed measurement is available until another result or window reload. The report includes version, platform, time, scan stage, entry count and available error codes. It excludes names, paths, file contents and raw error text. Review it before sharing. Nothing is emailed automatically.
