# Agent Custodian report viewer

Open a saved synthetic JSON file in a trusted local desktop window. From the
Command Palette (F1), run **Agent Custodian · Show Report**. Use the arrow
keys in **Explorer → Agent Custodian Report** to read the snapshot. The
command uses the current buffer, including unsaved edits. Editing, closing
or switching away from the document clears the rows. Run the command again
to display a new snapshot.

## Example

Save the JSON below in a disposable local file. The source archive also
includes this example in `vscode/test/sample.json`.

```json
{
  "at": "2026-12-15T12:00:00.000001+00:00", "incomplete": true,
  "logical_bytes": 1024, "protected_bytes": 256, "checkpoints": 2,
  "holds": 1, "expired_candidates": 3, "failed_restores": 1,
  "shares_checked": 0, "offline_shares": 0
}
```

The 256 protected bytes are part of the 1,024 logical bytes. The snapshot
is partial. Three expired candidates are reminders only. Holds are
machine-wide. Zero checks leave share availability unknown. Reports may
be stale, even when the producer reports no errors. Root coverage is
unknown because a recovery-only report can have the same zero totals as
a measurement. No value indicates reclaimable space or authorizes changes.

## Limits

The viewer accepts the original ten fields and saved reports from
`report --scoped` with an additional versioned `scope` field. Scoped
reports distinguish selected diagnostic groups from absent, excluded or
unavailable storage. Unavailable byte and checkpoint counts appear as
unavailable. A legacy zero may mean unmeasured. The private direct-file
refresh format is separate.

Extra or missing fields, duplicate keys, invalid UTC dates,
counts outside the safe integer range, non-decimal-integer notation,
inconsistent totals and buffers over 64 KiB UTF-8 are refused. Timestamps
use +00:00 and either whole seconds or six fractional digits.

Use disposable local files only. A file URI cannot prove physical locality.
The viewer rejects remote windows, web hosts, untrusted workspaces and
non-file or authority-bearing URIs. It never opens paths, scans roots,
launches Python, refreshes reports, saves results or performs cleanup.
It has no dependencies beyond the desktop extension API and Node.

## Private preview and refresh decision

Only **Show Report** is available. Refresh is disabled. In Agent Custodian
1.0.0 the selected root limits measurement but cannot confine other reads.
In an offline Linux fixture, the report consulted a separate VS Code profile,
resolved a configured protection path, read recovery manifests and history,
and queried the main Git repository outside a selected linked checkout.
A trusted window and a folder picker cannot enforce that boundary.

No Python or Git is required to view an already-open report.

## Developer checks (source only)

The VSIX excludes tests, build tools and the Python producer.

### Offline acceptance checklist

1. Verify the supplied archive SHA-256 and Git comment. Extract into an
   empty disposable directory. From its root run the commands below with
   an existing Node 20 or later. Record OS, VS Code, Node, Python if used,
   commit, hashes, passes, failures, errors, skips and missing checks.

   ```sh
   node --test vscode/test/report.test.js vscode/test/extension.test.js
   node --check vscode/extension.js
   node --check vscode/report.js
   ```

2. In an already equipped offline Extension Development Host use a fresh
   disposable profile and the extracted `vscode` directory as the extension
   development path. No installation is needed. The provisional desktop
   minimum is 1.85.0 pending native matrix verification.
3. Hash `vscode/test/sample.json`, open it and invoke the command by
   keyboard. Check the totals and warnings above. Verify the rows have
   no actions.
4. Switch files, edit and close the source in separate trials, showing
   the example again before each trial. Check immediate clearing. Retry
   with malformed JSON and verify no old rows or input fragments appear.
   In a restricted workspace verify the viewer is unavailable. Simulate
   remote rejection only through the tests.
5. Compare the original example hash afterwards. Separate editor housekeeping
   from extension effects when observing writes, processes and network use.
   The fake API and import checks do not measure native desktop behavior.
   Record any missing desktop coverage. Close the development host to
   disable the prototype.

### Linux regression check

From the root of the disposable source tree, run the four-mode loop in
`vscode/REFRESH.md`. It checks for known reads outside the selected root
and does not certify isolation.

### Private VSIX build

From the same source root, run `python3 -I -B vscode/package_vsix.py`.
In a disposable development host confirm there is no refresh command or
interpreter setting.
