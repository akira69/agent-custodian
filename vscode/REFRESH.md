# Refresh decision for Python 1.0.0

Keep Show Report as the only command. The preview package is unchanged.
Run the updated probe from the disposable base with the source overlay on
Linux with Python 3.11+, inotify and /usr/bin/git.

```sh
for mode in --snapshot-only --report --nested --count
do
    python3 -I -B vscode/test/boundary.py "$mode" || exit 1
done
```

The probe calls the real handler in process with synthetic profile, state,
protection and Vibe Kanban locations. It freezes Python observations and drains
kernel file access events before comparing contents. The comparison must read
all seven canaries. The negative control must observe none in the handler
window. Watches cover these files only. Python audit events also distinguish
session enumeration, protection resolution and launching Git from content reads.

Both linked checkout layouts read external Git settings and HEAD, workspace
metadata, history and recovery. Neither read the chat item or VS Code
settings.json. The direct entry experiment counted two links and a nested
checkout without opening their targets. It refused a selected final link and
an entry limit of two. This assumes a known local parent in the fixture.
It proves neither safe root acquisition nor cross-platform isolation.

## Minimum proposed producer change for review

Add one separate Python entry point under skills/cleanup/scripts, invoked
with a trusted absolute interpreter and fixed arguments
`-I -S -B <absolute-folder-script> --root <absolute-selection> --json`.
Use only the standard library. Accept one root and stdout only. Avoid importing
agent_cleanup or running its startup, diagnostics.diagnose (session discovery,
pins and Git), reporting.command (recovery even with no rows), or build_report
(which would turn absent measurements into zeros). Keep ordinary report and
all protection logic unchanged.

* Verify a local directory and its identity at selection and use. Require
  platform support for handle-relative acquisition without following links,
  reparse points or mount transitions. Reject remote or ambiguous paths
  before probing them. Refuse unsupported hosts, identity changes and I/O
  failures. A string prefix or a final O_NOFOLLOW check alone cannot do this.
* For the smallest bounded mode enumerate only the verified directory handle.
  Count up to 4096 immediate entries including links, with no child lookup,
  recursion, names in output, file reads, Git, state, environment-derived
  locations or writes. Return nonzero with no JSON on overflow or uncertainty.
* Emit only a versioned object with scope "direct-entries-v1", UTC at,
  incomplete true and integer entries. A separate strict view must say
  “Immediate entries including links · may be stale” and explicitly mark
  bytes, protection, sessions, checkpoints, recovery and shares unavailable.
  No safety or reclaimability inference. This limited count cannot supply
  any of the eight required report metrics. If storage totals are essential,
  this mode is insufficient and needs separate confined measurement design.

Before enabling even that mode, verify explicit trusted local desktop selection,
fixed paths and arguments without a shell, isolated startup and working directory,
64 KiB combined output bound, cancellation, timeout and termination, invalid
output refusal, clearing on start/error/trust or selection change, and late result
suppression. Repeat canaries with native hosts and changed ancestors. None of
these launcher guarantees are claimed by this test-only change.
