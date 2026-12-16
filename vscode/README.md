# Agent Custodian 0.3.0 for Windows x64

Install the single VSIX with **Extensions → … → Install from VSIX** in desktop VS Code 1.85 or later. No Python, Git, Node installation, repository or network connection is required for scanning.

1. In a trusted local window press **Ctrl+Shift+P** and run **Agent Custodian · Scan Folder**.
2. Pick a local project folder and confirm **Scan**. Start with a small, stable folder on NTFS.
3. Inspect **Explorer → Agent Custodian Report**. Use the refresh icon to choose and measure again. **Show Report** still opens a saved Agent Custodian JSON report from the active editor.

This preview only measures metadata on demand. Totals are logical bytes per file name, including repeated hard links. They do not indicate reclaimable space. The outermost matching folder determines the group. Dependencies include node_modules, vendor and virtual environments. Build output includes build, dist, out, target and .next. Cache folders include .cache, __pycache__, .pytest_cache and .turbo.

The scanner skips .git, reparse points (including junctions), offline entries and subfolders beyond depth 64. Drive roots, shares, mapped drives and remote windows are unsupported. Inaccessible or changing folders, a 30-second timeout including confirmation, or more than 250,000 entries can stop a scan. Retry with a smaller folder. No file contents are read during scanning. No cleanup, recovery actions, uploads or scheduled scans are included.

The bundled Python 3.13.12 Windows embeddable distribution includes its license in runtime/LICENSE.txt. For source builds only, set CUSTODIAN_RUNTIME to the absolute path of the [official archive](https://www.python.org/ftp/python/3.13.12/python-3.13.12-embed-amd64.zip) and run `python vscode/package_vsix.py` from the repository root. The build verifies the archive SHA-256 before packaging.
