# Building and checking Agent Custodian 1.11.1

Set the test temp directory to a disposable local folder outside protected paths, agent roots and Git trees. A protected ancestor will correctly block even the mock provider positive controls.

Use Node 20+, npm, Git and Python 3 on the build machine. The Git integration suite creates disposable repositories, runs a non-forced removal of a synthetic linked checkout and simulates VS Code Trash and Recycle Bin requests. Desktop scans need only VS Code. The two Git commands also need installed Git. The root of the source repository is the working directory for these commands.

```sh
npm ci --prefix vscode/build --ignore-scripts
vscode/build/node_modules/.bin/tsc -p vscode/build
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
python3 -I -B vscode/package_vsix.py
```

The Python script writes an exclusive, deterministic agent-custodian-1.11.1.vsix. The packaged test checks its file list, permissions and forbidden launch dependencies before exercising both report viewers. The old Linux Python experiment in refresh.js, folder.py and its tests is source-only and excluded from activation and packaging. No native compiler or platform binary is used.

## Desktop acceptance

Install the same checksum on Windows x64, macOS arm64 and Linux x64 with isolated user-data and extension directories. Also test an upgrade from the platform-specific 0.4.3 build. Confirm activation in a trusted local window. Check that the extension contains the icon and compiled TypeScript, no native binaries and process launches confined to the explicit Git checks and Multica setup command. Run the synthetic measurement with no developer tools on PATH.

Use `node vscode/test/native.js PATH_TO_EXTRACTED_EXTENSION_DIRECTORY` with a disposable extraction. Confirm 383 bytes, four files, three subfolders, two exclusions and refusal of the linked selection. Exercise cancellation, retry, a missing folder, a directory replaced between selection and traversal, progress below 1,000 entries, and a scan beyond 250,000 files. Verify diagnostics never include synthetic names. Confirm totals manually in the Explorer report when an interactive session is available.

Path and identity rechecks can detect many changes but cannot prevent a concurrent path swap between two filesystem operations. A passing test does not establish atomic containment. Limit cleanup to trusted, stable local folders.

### Local cleanup on each desktop

Use disposable fixtures under the test account’s home, outside synced and shared locations. Keep the ordinary scan fixture outside any Git checkout. Check that cancelling the modal leaves all files intact. Confirm one eligible stale build folder and one ignored artifact separately. Verify both appear in the system Trash or Recycle Bin and restore them. Disable `files.enableTrash` and verify neither can be moved. In a separate synthetic repository, confirm removal of one clean merged linked worktree. Verify the branch and main checkout remain. Repeat with an ignored file created while the modal is open and verify the worktree stays. Confirm remote and untrusted windows cannot run these actions.

## Multica setup

With Python 3.9+ and an authenticated Multica CLI on PATH, compare the CLI wizard and **Connect Multica** using separate private files for the same runtime and folders. Verify both with `queue multica-check --profile FILE`. Check cancellation, missing tools, an offline runtime and an existing file. Confirm that activation and report viewing never launch setup. On macOS and Windows, expect a connection-only profile. Live checkout review needs local Linux worker folders.

## Saved reports

Open vscode/test/sample.json and run **Agent Custodian · Show Report**. Expect 1,024 logical bytes including 256 protected bytes, a partial snapshot and three expired candidates. Editing or closing the document clears its results.

## Native live-scan regression

Run `node --test vscode/test/liveScan.test.js vscode/test/windows.test.js` after compiling with Node 22. On Windows use `./vscode/build/node_modules/.bin/tsc.cmd -p vscode/build`. The tests use disposable local fixtures, deterministic filesystem barriers and real directory junctions on Windows. The injected permission failure exercises the scanner's EPERM handling.

To repeat against the checked package, run `python3 -I -B vscode/test/packaged.py --checked-output NEW_DIRECTORY`. Verify the VSIX matches the accompanying SHA-256, extract it to a fresh directory, set `CUSTODIAN_EXTENSION` to the absolute path of the extracted `extension` directory and run `node --test vscode/test/liveScan.test.js`. CI passes the already checked Linux build to Windows and uses those same package bytes for the Linux wall-clock gate.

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

## 0.9 recovery verification

Use a disposable trusted local profile and synthetic single-file recovery fixtures only. Start on Windows with the system drive. Verify a clean install and upgrade from 0.8 on the identical VSIX, then repeat on macOS and Linux. Check the command from the palette and the Recovery & History section. Dismiss the picker, cancel during a large hash, retry, replace with a scan and close the window mid-run. Confirm no stale match, no path in the result, and restore blocked on match, mismatch and missing files. Confirm the directory contents remain unchanged. Check refusal in untrusted windows. Use host doubles for remote and share rejection.

With the same synthetic manifest active, run Review Active History File. Check matching and nonmatching filters, cancellation, historical holds and expiry, interrupted states, and local destination constraints. Verify that switching between the two commands replaces prior results, always asks for a folder on verification and never enables restore. Exercise one-item history exports, claims, JSONL and offline inventory separately.

## 1.0 acceptance

Use the public 0.9.0 VSIX as the upgrade baseline and an empty second profile for each desktop. Confirm the same candidate checksum on every host. In each profile exercise keyboard navigation, current scan and saved reports, multiple roots, storage trends, cancellation and inactivity, verified and mismatched recovery payloads, stale results, privacy, offline inventory and run receipts. Expand selected items to read blocked prerequisites. Never infer successful cleanup or recovery from a blocked preview. Record omissions and simulated checks separately from native evidence. File-changing operations are unsupported by this candidate.

## Marketplace release

Use the Finch13 [Trusted Publishing policy](https://marketplace.visualstudio.com/manage) for owner `akira69`, repository `agent-custodian`, workflow `publish.yml` and environment `marketplace`. Restrict that GitHub environment to the main branch. The publisher uses OIDC with a read-only repository token. No personal access token is needed.

1. Match the extension and CLI versions. Run the checks above and the Python suite. Test a clean installation and an upgrade. Older `agent-custodian-local` installations have a different extension identity, so disable the local preview and retain its data.
2. Record the tested VSIX version and SHA-256 in `.github/workflows/publish.yml` before merging. Retain that exact tested file. Review the checksum change together with the version change.
3. Tag the tested main commit as `vX.Y.Z`. Create a draft GitHub release and attach `agent-custodian-X.Y.Z.vsix` and `SHA256SUMS` before publishing. Publishing a stable release triggers **Stable VSIX release**. The tag job checks the attachment without repository permissions. Only **Publish VS Code Marketplace** runs with the main branch deployment environment. It checks the release commit, version, extension identity and SHA-256, then submits the unchanged VSIX. Pushes, merges and prereleases do not publish.
4. Check [Actions](https://github.com/akira69/agent-custodian/actions/workflows/publish.yml) and [the Marketplace listing](https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian). To verify an existing release manually, select **Run workflow** on main with **Publish** unchecked. Only check **Publish** to recover a missed submission after confirming it is neither pending nor already listed. Release a new version for corrections.
