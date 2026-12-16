# Checking the Windows VSIX

Follow the source build instructions in [README.md](README.md). From the repository root with Node 20+ and Python 3, run the following commands with CUSTODIAN_RUNTIME set to an absolute archive path.

```sh
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
```

The second command rebuilds the VSIX and checks saved reports against the extracted viewer. Compare its printed SHA-256 with the distribution file. On Windows x64, extract the same VSIX as a ZIP into a new temporary folder. Run `node vscode/test/windows-native.js PATH_TO_EXTRACTED_EXTENSION_DIRECTORY` to exercise the packaged scanner against synthetic files and a junction.

Install that exact VSIX into a disposable desktop profile with separate extension storage. Use an empty local window and a temporary folder containing a small known file. Check that declining the confirmation clears the report. Scan again and confirm the file count and bytes. Try a nested build folder, a junction pointing outside the selection and a .git folder. Only ordinary files under the selection should count. Repeat without external developer tools on PATH.

## Saved reports

Open vscode/test/sample.json and run **Agent Custodian · Show Report**. Expect 1,024 logical bytes including 256 protected bytes, a partial snapshot and three expired candidates. Editing or closing the document clears its results.

The viewer accepts the original ten fields and saved reports from `report --scoped` with an additional versioned scope field. A legacy zero may mean unmeasured. The viewer rejects duplicate keys, unexpected fields, inconsistent totals, invalid UTC timestamps, unsafe numbers and buffers over 64 KiB UTF-8. Saved reports and folder measurements are independent snapshots. Neither authorizes cleanup.
