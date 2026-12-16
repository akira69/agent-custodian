# Building and checking the 0.6.0 preview

Use Node 20+, npm and Python 3 on the build machine. Desktop users only need VS Code. The root of the source repository is the working directory for these commands.

```sh
npm ci --prefix vscode/build --ignore-scripts
vscode/build/node_modules/.bin/tsc -p vscode/build
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
python3 -I -B vscode/package_vsix.py
```

The Python script writes an exclusive, deterministic agent-custodian-0.6.0.vsix. The packaged test checks its file list, permissions and forbidden launch dependencies before exercising the report viewer. The old Linux Python experiment in refresh.js, folder.py and its tests is source-only and excluded from activation and packaging. No native compiler or platform binary is used.

## Desktop acceptance

Install the same checksum on Windows x64, macOS arm64 and Linux x64 with isolated user-data and extension directories. Also test an upgrade from the platform-specific 0.4.3 build. Confirm activation in a trusted local window. Check that the extension contains the icon and compiled TypeScript, no native binaries and no child process imports. Run the synthetic measurement with no developer tools on PATH.

Use `node vscode/test/native.js PATH_TO_EXTRACTED_EXTENSION_DIRECTORY` with a disposable extraction. Confirm 383 bytes, four files, three subfolders, two exclusions and refusal of the linked selection. Exercise cancellation, retry, a missing folder, a directory replaced between selection and traversal, progress below 1,000 entries, and a scan beyond 250,000 files. Verify diagnostics never include synthetic names. Confirm totals manually in the Explorer report when an interactive session is available.

Path and identity rechecks can detect many changes but cannot prevent a concurrent path swap between two filesystem operations. A passing test does not establish atomic containment. Limit this preview to trusted, stable local folders.

## Saved reports

Open vscode/test/sample.json and run **Agent Custodian · Show Report**. Expect 1,024 logical bytes including 256 protected bytes, a partial snapshot and three expired candidates. Editing or closing the document clears its results.

## Long-running scan regression

Run `node vscode/test/long-scan.js PATH_TO_EXTRACTED_EXTENSION_DIRECTORY` separately. Allow about six minutes. The first test delays 31 real directory reads by ten seconds apiece and checks that 62 entries and 124 logical bytes are reported after the old five-minute cutoff. The second stalls a directory read until the default inactivity timeout fires. Neither test changes the scanner clock.

## Interactive view

Use a synthetic tree with nested build output under node_modules, unrelated files, a marked .keep tree, a .codex/worktrees path, a session folder and an excluded link. Check total sizes, ranking, file types, top files, protection reasons, paging and reveal after replacement. Select an agent location using a test picker pointing to a disposable directory. Verify no automatic scan or cleanup operation is offered. Test an upgrade from 0.5.3 and verify the existing view now appears as Agent Custodian with Report underneath.

## Windows-first dashboard and trend checks

1. Use a clean Windows x64 profile first, then upgrade a second profile from 0.5.3. Repeat on macOS and Linux using the identical private VSIX.
2. In a trusted local window scan a disposable project with build artifacts, a protected session folder and a known data file. Check the six Explorer sections. Only Report should expand by default.
3. Open Overview, sort categories by size and check both largest-file lists. The list under Other should exclude dependencies. Check that a file name containing markup renders as plain text on systems that allow those characters.
4. Add exactly 1 MiB of ordinary data and rescan. Expect a +1 MiB total and Other delta. Check a second location has its own baseline. A cancelled scan or imported report must not add a sample.
5. Reload the same workspace, repeat the scan and verify continuity. Check the stored samples exclude names and raw paths. Clear workspace trends, rescan and expect a new baseline. Verify no changes to measured files.
