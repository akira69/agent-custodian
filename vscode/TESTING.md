# Building and checking the 0.5.0 preview

Use Node 20+, npm and Python 3 on the build machine. Desktop users only need VS Code. The root of the source repository is the working directory for these commands.

```sh
npm ci --prefix vscode/build --ignore-scripts
vscode/build/node_modules/.bin/tsc -p vscode/build
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
python3 -I -B vscode/package_vsix.py
```

The Python script writes an exclusive, deterministic agent-custodian-0.5.0.vsix. The packaged test checks its file list, permissions and forbidden launch dependencies before exercising the report viewer. The old Linux Python experiment in refresh.js, folder.py and its tests is source-only and excluded from activation and packaging. No native compiler or platform binary is used.

## Desktop acceptance

Install the same checksum on Windows x64, macOS arm64 and Linux x64 with isolated user-data and extension directories. Also test an upgrade from the platform-specific 0.4.3 build. Confirm activation in a trusted local window. Check that the extension contains the icon and compiled TypeScript, no native binaries and no child process imports. Run the synthetic measurement with no developer tools on PATH.

Use `node vscode/test/native.js PATH_TO_EXTRACTED_EXTENSION_DIRECTORY` with a disposable extraction. Confirm 383 bytes, four files, three subfolders, two exclusions and refusal of the linked selection. Exercise cancellation, retry, a missing folder, a directory replaced between selection and confirmation, progress below 1,000 entries, and a scan beyond 250,000 files. Verify diagnostics never include synthetic names. Confirm totals manually in the Explorer report when an interactive session is available.

Path and identity rechecks can detect many changes but cannot prevent a concurrent path swap between two filesystem operations. A passing test does not establish atomic containment. Limit this preview to trusted, stable local folders.

## Saved reports

Open vscode/test/sample.json and run **Agent Custodian · Show Report**. Expect 1,024 logical bytes including 256 protected bytes, a partial snapshot and three expired candidates. Editing or closing the document clears its results.
