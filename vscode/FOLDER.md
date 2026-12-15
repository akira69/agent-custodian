# Private folder measurement candidate

The extension still activates Show Report alone. The offline host test calls
`register(api, context, refresh)` with the implementation from `refresh.js`.
Only that host registers `agentCustodian.refreshFolder`. No setting, environment
variable or workspace file opts a user into this experiment.

## Folder measurement format

The private pipe uses `scope: "direct-files-v1"`, UTC `at`, `incomplete: true`,
and a nonnegative safe integer `logical_bytes`. The seven other legacy metrics
are JSON null. Sessions are unavailable. Zero means the immediate regular files
total zero logical bytes, even if nested folders contain data. A linked checkout's
regular .git pointer contributes its file length without being read. Directory
entries and symlinks count toward the 4096 entry limit but contribute no bytes.
Special files, hard links, .git roots, lookup failures, changes detected during
the scan and overflow refuse the entire result. There is no recovery or
protection inference. Keep this scope distinct from recursive totals and
unmeasured saved reports. The exact private wire encoding is checked separately
from the saved-report parser. No saved report format changes here.

## Evidence and limits

Run from the disposable repository root on Linux x86-64 with a known local
root filesystem and fixtures on that same mount. Use Node 20 and system Python
3.11+ with openat2 available.

    node --test vscode/test/*.test.js
    for mode in --snapshot-only --report --nested --count
    do
      python3 -I -B vscode/test/boundary.py "$mode" || exit 1
    done

The launcher uses an empty environment, fixed absolute interpreter, isolated
startup, fixed working directory, 30 second deadline and 64 KiB output cap.
The helper pins the selected directory before modal confirmation. It reopens
the selection with no mount or symlink traversal and compares identity and
directory timestamps before and after enumeration. Child lookup is relative
to the pinned descriptor. No recursion, file content, Git, profile or state
lookup is needed. This is advisory. Directory timestamps cannot prove an
atomic snapshot or detect every in-place file write.

The two report probes run the old handler and helper in separate observation
windows. IN_ACCESS detects watched content reads and directory enumeration.
It cannot prove absence of all metadata lookups. No mount transition was
created for these tests. NO_XDEV assumes the starting filesystem itself is
local. It does not establish that fact or authenticate the installed runtime.

Keep activation disabled until a native packaged host independently proves
trusted interpreter and helper provenance, local root and mount isolation,
selection and trust lifecycle, cancellation, deadline and stale clearing.
Linux results here use the real helper with a simulated editor. macOS and
Windows need native handle and mount or reparse point support and their own
evidence. The viewer package continues to omit both experimental modules.
