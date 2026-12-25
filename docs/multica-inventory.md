# Offline Multica inventory

See the [retirement review requirements](retirement-review.md) for the proposed live workflow, recovery checks and acceptance tests. This preview stays advisory.

Use disposable local fixtures only. Run from the source tree with Python 3.9+.

```sh
python -B skills/cleanup/scripts/agent_cleanup.py multica inventory --root "$LOCAL_CONTAINER" --json < projection.json
python -B skills/cleanup/scripts/agent_cleanup.py multica combine --json < runners.json
python -B -m unittest discover -s tests -p test_multica_inventory.py
```

Omit `--json` for text. Each absolute `--root` selects a local container. Its direct subdirectories are possible workspaces. Deeper references select just their own directory under that container. Unreferenced siblings of a deeper path are never recursively searched. An unknown top-level directory stays unmeasured. Use disjoint roots. No auto-discovery, network fetch, state file or apply token.

## Synthetic input

The executable example is `Inventory.snapshot` in the test module. Supply a single host's version 1 projection on stdin, with CLI schema label `0.16.0`, a snapshot ID, runtime-to-host map, expected task IDs by agent and ordered pages. For example, substitute the absolute path to a disposable directory directly under the selected root for WORKSPACE.

```json
{
  "version": 1, "cli": "0.16.0", "storage": "local", "snapshot": "v",
  "fresh": true, "online": true, "roster_complete": true, "lifecycle_complete": true,
  "runtimes": {"r": "h"}, "expected": {"a": ["t"]},
  "pages": [{"agent": "a", "snapshot": "v", "before": null, "next": null, "ok": true,
    "rows": [{"task": "t", "agent": "a", "runtime": "r", "issue": "i", "session": "s",
      "path": "WORKSPACE", "activity": 100, "status": "completed", "pending": false,
      "retry": false, "handoff": false, "retained": false, "hold": false, "review_open": false}]}]
}
```

Activity uses Unix seconds. Each page holds at most 200 rows. The final cursor must be null for every agent. Snapshot consistency, freshness, roster and lifecycle flags are assertions from the fixture producer. Actual interface availability, clock accuracy and pagination remain unverified. Supply only the projection, never raw task content. Injected identity maps are ignored. The operator selects local storage explicitly through roots. A non-local storage label vetoes inspection. Keep shares and mounts out of the inputs. Linux checks descriptor mount IDs, Windows requires fixed drives and rejects reparse points. Device and link checks cannot certify physical locality on all platforms. This is a point-in-time observation with rechecks, without a reservation against concurrent replacement.

## Interpretation

Exit 2 indicates incomplete coverage or invalid input. Exit 0 still permits unknown, protected and missing entries. No review threshold is enabled by default. A positive `--review-days N` only permits manual review of a completely empty directory with clear history and sufficiently old local and reference timestamps. All repositories, including clean local commits and attached worktrees, and all payloads including ignored files are preserved as possible local work. Evidence is based on names and metadata. It cannot establish tracked status, uniqueness, upstream durability or lock state. No Git invocation, hooks, index refresh or file body reads are needed.

The version 1 report counts references, unmapped rows, workspace states and measured identities. Null means unavailable. Individual sizes include regular file payloads once per workspace. Use totals across workspaces to count hard links once by device and inode. Allocation uses 512-byte blocks when reported. Snapshots, shared objects, other links and clones make actual savings unknown. No measured bytes are a promise of reclaimable space.

For a four-runner comparison, use a distinct stable alias per host in the projection’s runtime-to-host map. All runtimes on one host must share that alias. Combine expects exactly four slots in order, `runner-1` through `runner-4`. Supply null for a missing host. A missing, duplicated, misplaced or unrecognized alias suppresses totals. Host identity is asserted by the producer. A report cannot independently verify physical machines. A missing or incomplete slot suppresses combined totals. Only generated aliases, fixed counters, times and numeric estimates cross the report boundary. Neither output can authorize mutation. Reports never enroll or release a workspace.

## Local protection in disposable fixtures

The cleanup commands consult a separate local enrollment file at `STATE_DIR/multica/roots.json`. Here `STATE_DIR` is the installation’s agent-cleanup state directory. The fixture helper in `tests/test_multica.py` creates a nonempty JSON array of rows, each containing an absolute directory path, its device number and its inode number. Write the same rows to `STATE_DIR/multica-required.json` first. This independent enrollment anchor must match the directory record. Keep both outside the inventory roots.

An enrolled root, its descendants and enclosing directories are protected from generic cleanup. If either record is lost or the records disagree, cleanup stops. Losing both records is indistinguishable from never enrolling. Back up the whole state directory. A “protected” inventory classification describes task evidence only. It does not prove that local protection is configured. The preview has no enrollment writer or scheduler reservation. Never rely on a report to make an active workspace safe to move.
