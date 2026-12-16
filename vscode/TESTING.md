# Building and checking 0.4.1

Use Node 20+, npm, Python 3 and a target C compiler on the build machine. The VSIX contains compiled JavaScript and a single native directory helper. Users need only the matching desktop VS Code.

From the repository root in a POSIX shell, choose one target and build the common scanner.

```sh
export CUSTODIAN_TARGET=win32-x64  # or linux-x64 or darwin-arm64
npm ci --prefix vscode/build --ignore-scripts
vscode/build/node_modules/.bin/tsc -p vscode/build
out="vscode/dist/$CUSTODIAN_TARGET"
mkdir -p "$out"
case "$CUSTODIAN_TARGET" in
  win32-x64) x86_64-w64-mingw32-gcc-posix -Os -Wall -Wextra -Werror -s -municode -Wl,--no-insert-timestamp vscode/native/list.c -lntdll -o "$out/list.exe" ;;
  linux-x64) gcc -Wall -Wextra -Werror -Os -s vscode/native/list.c -o "$out/list" ;;
  darwin-arm64) cc -Os vscode/native/list.c -o "$out/list" ;;
esac
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
python3 -I -B vscode/package_vsix.py
```

Build the Linux and Mac helpers on their matching CPU and OS. The Windows command uses MinGW-w64. The packaging script refuses to overwrite an existing VSIX. Compare the SHA-256 from the packaged test with the distribution. Extract the VSIX as a ZIP preserving executable permissions. On the matching platform run `node vscode/test/native.js PATH_TO_EXTRACTED_EXTENSION_DIRECTORY` to exercise the real helper on disposable files.

The TypeScript scanner consumes a stream of metadata and instructs the helper which directories to enter. It retains only counters and a bounded stack. The cursor skips links and opens subfolders relative to directory handles. The scanner discards incomplete streams. Test progress, cancellation and retry on a synthetic large folder. A paced scan producing entries for over 30 seconds should finish. A stalled cursor should fail at 30 seconds. The separate five-minute scan deadline starts after confirmation.

Install that exact VSIX into a disposable desktop profile with separate extension storage. Use an empty local window and a temporary folder containing a small known file. Check that declining the confirmation clears the report. Scan again and confirm the file count and bytes. Try a nested build folder, a junction pointing outside the selection and a .git folder. Only ordinary files under the selection should count. Repeat without external developer tools on PATH.

## Saved reports

Open vscode/test/sample.json and run **Agent Custodian · Show Report**. Expect 1,024 logical bytes including 256 protected bytes, a partial snapshot and three expired candidates. Editing or closing the document clears its results.

The viewer accepts the original ten fields and saved reports from `report --scoped` with an additional versioned scope field. A legacy zero may mean unmeasured. The viewer rejects duplicate keys, unexpected fields, inconsistent totals, invalid UTC timestamps, unsafe numbers and buffers over 64 KiB UTF-8. Saved reports and folder measurements are independent snapshots. Neither authorizes cleanup.
