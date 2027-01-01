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

## Worker volumes in the private queue profile

The version 1 queue profile accepts an optional `worker_roots` array. The existing `multica` boolean, offline fixture schema, enrollment files and `multica inventory --root` protections stay independent. Each entry adds managed-path protection within this queue profile. Enrollment grants no cleanup permission and never invokes Multica.

On a Linux test host, first verify the intended local mount independently. This read-only command prints one proposed entry for a synthetic worker directory.

```sh
python -B skills/cleanup/scripts/agent_cleanup.py queue worker-root \
  --mount /mnt/build --path /mnt/build/jobs --role scratch
```

Keep the output private. Review it before adding the object to `worker_roots`. The command writes no profile or enrollment file. Each object contains exactly five fields.

| Field | Meaning |
| --- | --- |
| `host` | Installation fingerprint derived locally from the Linux machine ID |
| `path` | Absolute canonical worker directory, disjoint from every other worker root |
| `mount` | Exact local mount point enclosing the directory, or `/` for the system volume |
| `filesystem_id` | Fingerprint binding this boot, mount ID, device, filesystem, mount origin and boundary inode |
| `role` | Nonempty description of the directory's purpose, such as `scratch` |

Live worker review opens each path component relative to its pinned parent. It verifies the configured mount before opening descendants and rechecks the root when the refresh finishes. A redirect, absent or replaced volume, unknown identity, intermediate mount or nested mount (including a same-device bind) blocks review. Disjoint sibling directories may share a mount. Worker roots on different mounts of the same device are held because bind mounts can hide shared ancestors. A device change inside one mount also blocks review. Supported local Linux filesystems are ext4, XFS, Btrfs and the native ZFS datasets described below. Each requires descriptor mount IDs and filesystem identity. Keep network storage outside this enrollment.

For native Linux ZFS, enroll the full dataset mount with mountinfo origin `/`. A worker directory can be below that boundary. The accepted pool name starts with an ASCII letter. Pool and dataset components use ASCII letters, digits, underscores, hyphens, dots and colons. Empty components, `.`, `..`, snapshots, subdirectory binds, unknown sources and FUSE mounts are unsupported. The source must fit in 255 characters. The filesystem fingerprint also binds the dataset source. A source change invalidates the observation even when the other mount fields stay the same. Profiles and reports omit the raw source.

Multiple datasets can draw on the same pool. Capacity remains unknown when writes or reservations span enrolled datasets in that pool. Review pool headroom and quotas separately. File allocation does not prove exclusive ownership of extents. Unknown sharing earns zero eligible bytes for the affected allocation.

A reboot or remount can invalidate the fingerprint. Verify the replacement independently before generating and reviewing a new entry. The displayed volume name comes from the mount basename or `system` for `/`. Use the fingerprint to distinguish volumes with the same display name. A pinned observation does not reserve a workspace against concurrent writers.

## Opt-in read-only Multica review

A profile with enrolled worker roots can request a fresh join using
`queue scan --profile "$PRIVATE_PROFILE" --multica-live --json`. The same
flag is required for a matching `queue preview` or `queue apply`. Both
refresh every page and path binding. A changed lifecycle revision invalidates
a live preview. No worker row has an action. The existing `multica` boolean
does not enable these queries. Without the flag the queue never invokes
Multica. Requesting live review without an enrolled root gives an incomplete
scan without invoking the CLI.

The adapter uses read-only JSON responses as its field and paging probes.
It reads the agent list, issues in pages of up to 100, and each agent's
task history in pages of up to 200. Roster arrays use the unpaged list
contract. Counted roster and issue pages must agree on total, offsets and
continuation. Explicit page offsets must match the request. Freshness and
capture times are checked on both the page and individual rows. The first
issue page requests project and lifecycle fields. If that projection fails,
the collector retries a smaller projection for a partial report and keeps
the accepted projection for subsequent pages. Run pagination follows only
the recognized timestamp and UUID
cursor on stderr. A full run page without a cursor is ambiguous and held.
The collector repeats the complete read and reopens the bound directories
relative to the pinned roots. A changed roster, inconsistent pages, ambiguous
ID, changed directory, explicit stale state or capture spanning more than five
minutes makes the scan partial. These observations do not reserve the scheduler.

Only full IDs join the agent, issue, project, runtime and run. The collector
checks the attempt against its maximum. Issue and run project IDs must agree.
The synthetic complete-run fixture in
`tests/test_multica_live.py` supplies the additional evidence below. A CLI
that omits these fields can still return a **partial** report. The adapter
does not assume that any particular version supplies them.

- An explicit `runtime_host` matching enrollment binds absolute `work_dir`
  and `scratch_dirs` entries to directories. Missing host proof leaves only
  unverified in-root claims. A relative path, folder name or task prefix
  cannot bind a directory. Only directory metadata is inspected.
- Boolean `pending`, `retry`, `handoff`, `review_open`, `delivered` and
  `ownership_released` on both issue and run distinguish a known hold from
  missing evidence. Conflicting values block review.
  A queued retry on another runtime holds every run of the issue. Completing
  a run does not close an open issue or release app ownership.
- Optional server observation times use Unix seconds. The private
  `sources.worker` entry contains capture times, cursors, errors and an
  evidence revision. The revision excludes observation times. Keep reports
  private because they contain run IDs and paths. Raw task content, command
  failures and machine IDs are not exported.

A partial scan suppresses all actions. Review coverage gaps before considering
a fresh scan. The offline inventory projection and its enrollment files remain
independent of this flow.

## Compact review for older Multica clients

Use `queue scan --multica-live --profile PROFILE --json --html REPORT` with enrolled roots. A partial inventory over 64 runs groups relevant claims by issue and retains active or queued writers. The overall counts, run states and missing-field counts in `sources.worker.summary` cover the roster, including unrelated history. Group rows include the run IDs and claimed paths. These paths are hints. The scanner never uses an unverified claim to open a checkout. Missing fields on a different job no longer appear as individual defects on every run. Any incomplete coverage still blocks approvals.

### Compare an exact list with earlier restore evidence

A private profile can opt in to reading the contents of specific checkouts by adding a nonempty `worker_reviews` list alongside `worker_roots`. Each entry requires the following values.

| Field | Meaning |
| --- | --- |
| `path` | Exact absolute directory under one pinned worker root. Overlaps are rejected. |
| `run_id`, `issue_id`, `runtime_id` | Full UUIDs from the original trusted run assignment. Never derive these from a folder name. |
| `receipt` | Absolute path of a private local restore receipt outside Git and the enrolled worker roots. |
| `sha256` | Lowercase digest of the exact receipt bytes, pinned from the trusted recovery inventory. |

The receipt must record `restored` as true, `run` as the full run ID, `issue` as the issue identifier, `source` as the exact path, `files` as the regular-file count, and `catalog` and `catalog_sha256` as the adjacent private manifest filename and digest. The filename is `manifest.json` or an opaque alphanumeric, dash or underscore prefix followed by `.manifest.json`. Catalog keys are every relative path, including `.` for the root. Each value is an array containing the full Unix mode including type, UID, GID, nanosecond modification time, byte count and SHA-256. Directory byte count and digest are null. The synthetic fixture in `tests/test_worker_review.py` illustrates the format.

In this mode the report lists only nominated worker comparisons. The scanner checks full IDs, issue project, terminal state, conflicting writers across issues, mount identity, local activity, markers, exact files and metadata. It rechecks file identity stamps and scheduler evidence. A mismatch or expired snapshot keeps the result on hold. This is an advisory comparison against a local historical catalog. It does not authenticate the original upload, read the NAS, check external Git consumers, establish an independent retained copy or grant ownership release. It exposes no retirement action. Keep all profiles, receipts, catalogs and reports private. Never manufacture a restore receipt from current local contents.

### Request and verify a worker owner release

For a Multica runtime without a native checkout release, the worker owner can
sign a short-lived handoff for an exact list. This is a statement by the owner.
Custodian cannot lock the scheduler, stop retries or reserve the directories.
A verified handoff records one piece of evidence. All managed rows stay on
hold, including rows with missing scheduler fields or incomplete recovery.

1. Enroll the actual runtime owner's Ed25519 public key through a trusted
   channel. Keep it separate from the checkouts and reports. The owner keeps
   the private key. Use one project and one runtime per private profile.
2. Start with the nominated profile above, without a `worker_release` entry.
   Use a new filename in a private directory outside repositories and worker
   roots. Run the following command on the worker.

   ```sh
   umask 077
   python3 -B skills/cleanup/scripts/agent_cleanup.py queue scan --multica-live --profile "$PROFILE" \
     --release-request "$REQUEST" --json
   ```

   Check `sources.worker.release.state` for `requested`. The request is
   unsigned. The whole list must match its restore catalogs. A shallow store,
   active writer, retry, ownership conflict or changed roster blocks the batch.
   Missing fields on older clients are listed for the owner to check.
3. The owner must independently inspect each path, run, issue, project,
   runtime, outstanding handoff and missing field. Only sign if all use has
   ended and the runtime will leave the paths idle for the entire window.
   On the owner's trusted machine, sign the original request bytes.

   ```sh
   umask 077
   ssh-keygen -Y sign -n custodian-multica-release-v1 -f "$OWNER_SIGNING_KEY" "$REQUEST"
   ```

4. Put the detached signature beside the request as `$REQUEST.sig`. Both
   files must be private, owned by the scanning account, with no links.
   Add this object to a private copy of the original profile, substituting the
   absolute path and previously pinned public key without its trailing comment.

   ```json
   "worker_release": {
     "request": "/private/review/request.json",
     "public_key": "ssh-ed25519 REPLACE_WITH_PINNED_OWNER_KEY"
   }
   ```

5. Run `python3 -B skills/cleanup/scripts/agent_cleanup.py queue scan --multica-live --profile "$SIGNED_PROFILE" --json`
   on the original worker. Custodian rebuilds the ordered list, root pins,
   checkout identities, receipt digests and live roster revision before using
   OpenSSH to verify the signature. The scan must finish verification within
   15 minutes of request creation. Any change requires a fresh request.
   Withdraw trust by disabling the profile entry. Offline reports only show
   the state at scan time. Never use a report to authorize an action.

A `verified` release covers worker ownership for local retirement review only.
No archive, restore, local deletion, worktree operation or remote change is
approved. Keep independent recovery evidence, check external dependencies,
and obtain separate approval before any removal. If the runtime cannot stay
idle or the owner cannot be independently identified, keep the checkouts.

### Check the connection

Multica is optional. The disk, cache and Git reviews work without it. The live
checkout review runs on the Linux worker with access to its own mounts and
processes. A Mac or Windows user can open the resulting private report in
VS Code without connecting to the worker.

Install the Multica CLI on a trusted PATH. Sign in with `multica login` in a terminal
as the account that runs Custodian. Use a CLI that supports `--workspace-id`
and JSON output. Never enter a token in the wizard or the profile.

Run **Agent Custodian · Connect Multica** in a trusted local VS Code desktop
window with Python 3.9+ available, or start the CLI wizard from the repository.

```sh
S=skills/cleanup/scripts/agent_cleanup.py
python3 -B "$S" queue multica-setup
```

1. Check the signed-in account. Choose the workspace and an online runtime you own.
   If the runtime is missing, check `multica daemon status` on the worker and
   verify workspace membership. The wizard leaves the default workspace alone.
2. On the matching Linux host, add each local worker folder. Choose **system**
   for the system drive or **scratch** for a data drive. Custodian measures the
   mount and filesystem identity. Use distinct absolute folders without links.
   Skip folders for a connection-only profile, including on macOS and Windows.
3. Choose a new private JSON file outside workspaces, repositories and worker
   folders. The CLI also accepts `--profile NEW_FILE` as the destination.
   Review the details and confirm to save. Cancelling before confirmation
   creates no profile. Existing files are never overwritten.

Keep this file private. It contains account, workspace and runtime IDs plus
any local folder identities. It does not store login credentials. Use the
saved path as `PROFILE` below. Run the last command only on the Linux worker
after enrolling its folders.

```sh
PROFILE="$HOME/private/multica.json"  # replace with your saved path
python3 -B "$S" queue multica-check --profile "$PROFILE"
python3 -B "$S" queue scan --multica-live --profile "$PROFILE" --json
```

Without a profile, `queue multica-check` still reads the current CLI account
and default workspace. Connected scans select the saved workspace explicitly
and recheck ownership and availability before and after collection. The scan
checks workspace activity across runtimes for conflicting writers. Successful
login cannot establish complete project visibility, authorize a release or
approve cleanup. Check coverage, recovery evidence and separate approvals
before acting. Repeat setup with a fresh file to change the saved selection.

### Verify agent replies with the runtime owner

This optional alternative to a signing key requires authenticated workspace
access and independent reconstruction evidence. The release applies to one
ordered batch. It never enables a delete action. The owner must read the
answers and check that every agent explicitly disclaims use and pending work
for every nominated checkout. Silence, ambiguous answers and exceptions mean
keep the batch.

1. The runtime owner opens a separate Multica discussion. List each issue
   identifier with its full run UUID on the same line. Ask every agent in the
   source histories about writers, reviews, handoffs, dependencies, retries and
   reuse. Get one unedited reply per agent from its completed discussion run.
   Close the discussion. Leave project work and the original issues alone.
2. Inspect the messages in Multica. Run the following commands with private
   output files. Use the discussion's full UUID and new request filenames.

   ```sh
   umask 077
   python3 -B "$S" queue multica-check --discussion "$DISCUSSION" > "$PRIVATE/candidates.json"
   python3 -B "$S" queue scan --profile "$PROFILE" --multica-live \
     --release-request "$PRIVATE/request.json" --json > "$PRIVATE/scan.json"
   ```

3. In a new private JSON file outside repositories and managed roots, copy
   `workspace_id`, `owner_id`, `discussion_id` and `question_sha256` from
   the connection output. After reviewing the original messages, put the
   approved comment records from `unreviewed_replies` into `replies`. Do not
   include the unreviewed field. Custodian checks the exact bytes, authors,
   runs and timestamps. It cannot infer consent from prose.
4. Add `members_sha256` from `sources.worker.release` in the scan JSON,
   `retained` containing the retained peer's worker review entry, and
   `receipt` and `sha256` for the trusted private reconstruction receipt.
   This mode supports a version 1 receipt with an absolute `archive` path,
   archive `sha256`, `retained_peer` path, `keeper_receipt_sha256` and a
   `checkouts` array. Each entry records `source`, `run_id`, `issue`,
   `catalog_sha256`, `files` and successful `inventory` and `fsck` booleans
   from an actual reconstruction. Preserve the reconstruction instructions
   and independent archive. If the evidence is unavailable, stop.
5. Preview with the new file and inspect the complete list.

   ```sh
   python3 -B "$S" queue scan --profile "$PROFILE" --multica-live --confirmations "$REVIEW"
   ```

6. Only the authenticated runtime owner should confirm the reviewed batch.
   Use the displayed `ISSUED.DIGEST` within 15 minutes. The CLI rechecks the
   workspace, roster, comments, wakeups, files, archive and retained peer.

   ```sh
   python3 -B "$S" queue scan --profile "$PROFILE" --multica-live \
     --confirmations "$REVIEW" --approve-release "$TOKEN"
   ```

The confirmations scan reads the entire roster before and after comparison.
It tracks the nominated histories and overlapping claims across issues. By
default, an unknown runtime or missing scratch list on the same runtime blocks
confirmation. Read the general coverage warnings even when exact checks pass.

### Confirming a batch on a busy worker

For workers that reserve separate scratch directories per issue, set
`"worker_scratch_layout": "issue-prefix-v1"` in the private queue profile.
Use this option only when jobs write within their own issue partition and
the nominated folders have no cross-issue consumers. If jobs share scratch
directories or can write anywhere, leave it unset. This convention cannot
enforce isolation. Check open handles and links, including Git alternates,
worktrees and local remotes, before any removal.

The profile needs nominated reviews, one pinned system root and one pinned
scratch root. Each top-level scratch directory must have an issue identifier
and suffix such as `BUILD-42.a1b2c3`. A nominated path must be inside the
matching issue directory. For a running job without a scratch list, Custodian
checks its system work directory and the adjacent `.task_owner` record
against the live run history. A reused directory must map back to the same
issue, workspace, runtime and path. Unknown owners, ambiguous directories,
unlocated queued jobs and overlapping claims still block clearance.

Use the same private profile for the request and subsequent confirmation.
Changing the layout invalidates the previous approval. General inventory
scans still report missing data. The option never performs cleanup.

Replies expire after 24 hours. A changed target history, edited comment, new writer,
incomplete history or mismatched identity requires another review. A
`confirmed` result records the authenticated operator's confirmation at scan
time. It cannot lock the scheduler. Keep any general inventory gaps visible.
Check external dependencies and current activity, then obtain separate
permission for the precise local removal. The earlier signing workflow remains
available independently.

## Orbit graphs and worker retirement

The separately scoped Linux `queue orbit --root DIR --only ID` preview reports whether an exact worker retirement record is available. A matching issue, closed run or missing checkout does not establish who retired the exact checkout. The current worker provider does not issue a trusted retirement record that binds the run, account, workspace, path and mount. Worker-linked recommendations stay held. The existing Orbit preview and 15-minute approval remain separate, and the review does not modify worker data.

The optional `ticket_review` in private queue reports explains which scratch
paths have scoped ownership evidence. Full run IDs require a current, complete
observation and a verified path binding on the pinned worker. Short IDs and
folder labels are hints, and a label reused by multiple projects is a conflict.
Offline reports preserve the local hints without inferring completion. Check
the observation time, per-reason counts and holds before relying on a row.
A completed issue can still have a writer, a protected working copy or an
unreleased owner hold.
