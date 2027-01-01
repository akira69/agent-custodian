# Combined review

[All guides](README.md) · [Agent Custodian](../README.md)

Review local Git, GitHub, project files and recovery copies in one offline dashboard. For a quick read-only report without a profile, use the [disk space guide](space.md).

From a trusted checkout use Python 3.9+ and Git. The [skill installer](install.md#choose-a-client) includes all providers and offline dashboard files. An installed skill works from outside this repository. Keep its entire `scripts` directory together.

## Warn before packaging another Mac app

Choose one canonical local generated-output directory for an effort targeting a single app, architecture and release channel. Use the same effort directory across agent runs. Run this before creating the next package or staging copy:

```sh
CLI="$HOME/.agents/skills/cleanup/scripts/agent_cleanup.py"
EFFORT="$HOME/work/example/mac-builds/arm64-review"
python3 -B "$CLI" queue prebuild --root "$EFFORT" --executable ExampleRunner \
  --working-marker .example-working.json --growth-bytes 21474836480
```

- **0** means the observed effort is healthy. **2** means an existing copy might meet the need or package growth reached the threshold. Review the exact paths and evidence, and reuse a suitable copy after checking it meets the current revision and test needs. **1** means coverage is incomplete. Review the reported gaps and keep uncertain copies.
- The review finds nested package revisions with `archive/NAME.app` and staged bundles in `Saved/StagedBuilds/Mac`, including staging under a revision's generated `src` tree. The enclosing package revision is one run. An archived app and matching staging copies count toward the same run. Mac bundle identifier and the named executable group related copies even when the binary changes.
- Successful `logs/editor.exit` and `logs/package.exit` files, plus `logs/shell.exit` when present, record package completion. Completion and a successful app test are separate facts. An optional working marker from your own verification workflow holds `packaged` (the package log's nanosecond modification time) and `bundle` (the exact archived bundle inventory's SHA-256). The check verifies file contents, modes, internal links and supported extended attributes. Use the marker name your workflow already writes after testing. Omit the option if there is no established marker.
- Keep all tested builds and their evidence, including the latest verified working archive. Keep newer untested builds, active work and pinned copies. The check honors protection markers on local ancestor directories. A pinned build can still supply valid working proof. A superseded label applies to an earlier complete revision with a verified newer working archive of the same identity. Review that label manually. Preserve source, editable Content, assets, logs, saves and worktrees. The command leaves files, jobs, queue state and approvals alone.
- With two or more runs, the growth warning compares the allocated bytes of the latest ten observed runs to the threshold (20 GiB by default). Footprints count regular-file identities once within each run and across that recent-run total. App bundle resources contribute to the footprint. Symlinks contribute no file bytes. Clones and other shared filesystem extents can make the estimate differ from physical use.

Add `--json` to save an observation in an owner-private location outside the effort. Use `--previous /absolute/path/to/prior.json` on a subsequent invocation to compare signed changes in estimated package allocation and measured filesystem free space. A comparable package increase at or above the threshold also warns. The comparison requires the same effort directory, executable, proof setting, host boot, mount and measurement basis, complete coverage and a newer observation within seven days. Changes in free space can come from anywhere on the volume. Both deltas are unknown when the observations cannot be compared.

The local reader bounds discovery and proof hashing and leaves remote mounts and redirected paths out of coverage. Keep each effort small enough to inspect and repeat after active writers finish if coverage is incomplete. This command works independently of `queue monitor`. Native macOS desktop acceptance remains a release gate.

## 1. Choose the scope

Create a private local folder outside Git and the scan roots, for example `$HOME/.config/agent-custodian` (mode 0700). Save a user-owned `review.json` there (0600). Start small. Substitute absolute, canonical paths you own for the examples below. Omit unused fields.

```json
{
  "version": 1,
  "roots": ["/home/me/projects"],
  "repositories": ["/home/me/projects/app"],
  "bases": {"/home/me/projects/app": "main"},
  "github_repositories": ["example/app"],
  "generated_roots": ["/home/me/output/app"],
  "managed_roots": ["/home/me/projects/managed"],
  "task_roots": ["/home/me/tasks"],
  "protected_paths": ["/home/me/projects/retained"],
  "protected_branches": ["release/*", "backup/*"],
  "min_bytes": 104857600
}
```

Roots enable discovery. List each trusted primary checkout explicitly under `repositories` for actions. To quarantine and restore a linked checkout, include its parent directory in `roots`. Keep every scan root outside the linked checkout so rescans still work during quarantine. The base map selects integration targets. Managed and task roots protect work owned elsewhere. Optional `"multica": true` includes enrolled local task folders. The size threshold controls duplicate candidates. Leave NAS settings out for a local review. Keep settings, state and reports private. They identify paths, branches and recovery copies.

## 2. Scan and open the file

Run from outside the folders under review. With the shared installation, use the following commands. For a checkout, set CLI to its absolute `skills/cleanup/scripts/agent_cleanup.py` path instead.

```sh
umask 077
CLI="$HOME/.agents/skills/cleanup/scripts/agent_cleanup.py"
PROFILE="$HOME/.config/agent-custodian/review.json"
PAGE="$HOME/.config/agent-custodian/review-$(date -u +%Y%m%dT%H%M%SZ).html"
python3 -B "$CLI" queue scan --profile "$PROFILE" --html "$PAGE"
```

The HTML target must be new. Open it locally in a browser with JavaScript enabled. It shares the VS Code dashboard template, works offline and never executes a command. Omit `--html` for terminal output or add `--json` for the full snapshot. The scanner writes private state under `$XDG_STATE_HOME/agent-cleanup/queue` (default `~/.local/state/agent-cleanup/queue`). Scans replace the current snapshot and update the last complete scan only on success. To keep a separate copy, save the JSON or HTML report. Existing historical snapshots, receipts and rescue references stay in place. Keep these files private. Review source errors first. A partial scan blocks all previews. A complete scan can still contain individual unknowns.

Local scans leave Git refs alone. Add `--github` only with permission to query allowlisted repositories using authenticated `gh`. GitHub-backed repositories need live checks even for local removal. Compare non-default GitHub tips by ancestry. A contained tip has zero commits ahead of the integration target. Unique commits can still have an independently verified squash or rebase merge. Expand a group for exact tips, PR evidence and blockers. Unknown rules keep affected actions unavailable. Remote deletion and remote restore require the additional `--remote` flag. Use the same profile, state and flags throughout a review.

Check allocated bytes and possible savings per volume under scan coverage. Duplicate sets show overlapping measurements. Matching contents alone say nothing about whether a file is disposable. Same-volume quarantine and branch removal receive zero credit. Eligible retirement credits the output's allocated bytes once on its source volume. Shared extents and snapshots can reduce actual savings, so the retirement result reports `confirmed_freed_bytes` as `null` (unknown). Keep unmarked builds, active or app-managed work, and uncertain dependencies for manual investigation.

With `--github`, **Auto-delete after merge** shows each repository’s setting for future PR merges. Disabled settings appear under **Needs investigation**. Missing or unreadable settings stay unknown. This check is advisory. It never changes settings or authorizes branch removal.

## 3. Review one action at a time

Expand a finding and select it for preview or select eligible matches of one action. Bulk selection includes later pages of the current filter and excludes deferrals. Selections persist across filters until cleared or the page reloads. Verify IDs and flags against your local scan. The dashboard supplies preview text only. Run a chosen preview in a trusted shell with CLI and PROFILE set as above. For example, to inspect a suggested project instruction change, substitute its exact finding ID.

```sh
python3 -B "$CLI" queue preview --profile "$PROFILE" --action update-agents --id FINDING_ID
```

Inspect the exact items, diff, recovery path and estimated impact. For a personal task eligible for owner completion, `queue complete --profile "$PROFILE" --id FINDING_ID` records confirmed delivery against current evidence. To defer an unchanged finding use `queue defer --profile "$PROFILE" --id FINDING_ID --days 7`. Use the same flags as the scan, including `--multica-live` for live worker evidence. Rescan after either. Neither grants permission to act.

Only after explicit approval of the reviewed action, run `queue apply` with the same profile, flags, action and ordered IDs (repeat `--id`), plus `--approve DIGEST` from that local preview. Approval expires after 15 minutes. The queue rechecks the full selection before the first action and the remaining items before each later action. A retirement must retain a verified independent copy outside the entire selection. Changed or missing evidence invalidates the approval even if the evidence later changes back. A mismatch in command flags or ID order leaves the original approval unused. After invalidation, interruption or partial failure, inspect the receipt and rescan before requesting a fresh preview and approval. Never automatically retry. Live validation is read-only. Test mutations only on disposable fixtures.

## 4. Recover or hand off

Rescan for independent `restore-local`, `restore-remote`, `restore-worktree`, `restore-output` `restore-archive` and `restore-directory` offers. Preview and approve each separately. Branch removals retain a verified local `refs/agent-cleanup/rescue/` ref. Checkout quarantine leaves its branch in place. Preserve receipts and quarantine copies. For an instruction edit, verify the original length and remove only the appended block and its separator. Record unfinished work, owner, branch, base, worktree, output and rebuild steps. Keep `.active` while writing and `.keep` for retained work. Mark only delivered disposable runs `.archive-ready` once writers have stopped.

## Optional queue archive

For explicitly authorized Linux NAS access, add an `archive` object to the profile. Use the exact mounted NFS or SMB export, an existing private 0700 subdirectory and a private local key file outside repositories and job folders.

```json
{
  "mount": "/mnt/archive",
  "export": "nas.example:/archive",
  "destination": "/mnt/archive/private-runs",
  "key_file": "/home/me/.config/agent-custodian/archive.key",
  "independent_roots": ["/home/me/verified-rebuilds"]
}
```

Use a strong random 32–4096 character printable ASCII passphrase, trusted `/usr/bin/gpg` and a working GnuPG agent. Protect the key separately. Allow about three times the logical package size for local staging. The queue retains the two newest eligible runs per effort and at least seven days. `archive` encrypts locally, copies and verifies by restoring. It keeps the original. `restore-archive` writes a fresh payload under the profile's private state. `retire` needs separate approval, fresh verification a matching independent run or actual rebuild in the configured roots and private owner confirmation of
independent key recovery. Add `archive.key_recovery_confirmed` with the current passphrase's lowercase
SHA-256 `key_id` and the owner's Unix timestamp in seconds as `confirmed_at`. Record it only after recovering
the key from separate custody and checking its identity. A missing confirmation or a different key leaves
the restore offer available and holds retirement. Keep receipts, keys and independent recovery data. Investigate incomplete uploads or changed mount identity before continuing.

For nominated releases and standalone Git checkouts, use [directory archive enrollment](archives.md#directory-archive-enrollment).
The `archive-directory` and `restore-directory` actions have separate previews and receipts. Review the
planned archive IDs, receipt, archive status, independent recovery and local retirement fields. A stored
directory yields zero savings and has no retirement action. Directory restores require a new
`--destination` per selected ID. The default mode preserves exact symlink text, while `--portable`
relocates internal absolute links. For older keys, follow the [restore-only procedure](recovery.md#private-queue-archive-recovery).

## Optional exact cache review

On Linux, add `cache_files` to a private version 1 queue profile to verify individual files under `roots` during `queue scan`. The disk findings show the exact paths, SHA-256, selected version where applicable, recovery proof or a hold. Review alone grants no permission to remove a file. `queue space` stays advisory.

```json
{
  "version": 1,
  "roots": ["/example/Code/CachedExtensionVSIXs"],
  "cache_files": [
    {
      "path": "/example/Code/CachedExtensionVSIXs/download.vsix",
      "copy_root": "/example/retained",
      "restore_path": "installers/download.vsix",
      "selection": "/example/Code/User/profiles/personal/extensions.json",
      "extensions": "/example/extensions"
    }
  ]
}
```

Keep an idle, independent local copy at `copy_root/restore_path`. The scanner checks its contents and rejects links, unsafe paths, missing evidence and open handles. The installer check reads the VSIX manifests, the selected profile's extension list and the installed package manifest. It requires matching publisher, extension ID, version and explicit platform. Metadata is limited to 1 MiB per file and a VSIX to 128 MiB.

For a model file under `.cache`, replace `selection` and `extensions` with `archive_id`, the 32 lowercase hex characters of an existing verified queue archive receipt in this profile. Put that ID on a single line in `.custodian-archive` beside the file. Configure `archive` as above and list the local `copy_root` in `archive.independent_roots`. Use the exact relative archive member as `restore_path`. The scan verifies the signed receipt and restores the archive into temporary private local storage for comparison. With an archive configured, installers also require the archive ID, marker and matching restore. Only opt in where this read access and staging space are available.

The profile queue can offer `retire-cache-file` only for those exact verified files. A separate ordered preview and approval authorize just that action. It rechecks the enrolled recovery, installer or archive proof, activity, holds and identity immediately before each removal. It keeps siblings, settings, markers, installed extensions and recovery copies. Use the receipt's relative restore path and SHA-256 to verify an independent copy before any separately approved restoration. Unknown filesystem sharing and concurrent writes prevent reliable attribution.

## Receipts and interruptions

Every attempted batch has a private version 1 receipt. Its ID is the preview digest. A fresh scan shows receipt IDs, restore instructions and volume measurements even after a source disappears. The signed free-space delta includes other writers. Archive, restore and same-volume quarantine earn zero reclaimed bytes. A successful removal reports `null` when attribution is unknown. Staging measures logical payload bytes written during provider execution, excluding queue metadata and the earlier read-only discovery passes. An interrupted stage leaves its total unknown. The receipt preserves the bytes from completed stages in `staging_completed_bytes`. Quarantine records the local recovery ID and file inventory before copying, including when a later interruption leaves the outcome uncertain. Unknown physical sharing contributes no eligible bytes.

Read the full private receipt with `queue receipt --profile "$PROFILE" --receipt DIGEST`. Add `--redacted` to export anonymous outcome and byte counters. Keep full receipts, profiles and snapshots private.

Before each provider operation the queue saves a durable intent with the member marked `uncertain`. After a crash or partial failure, inspect the exact sources, destinations, retained copies and provider receipts for every member. Preserve all uncertain data. Only after resolving the interruption, record your inspection with `queue reconcile --profile "$PROFILE" --receipt DIGEST --inspected`. This keeps the original history and changes no reviewed files. Run a fresh scan before a new preview. No approval can be replayed.

Multica is optional. After `multica login`, run `python3 -B "$CLI" queue multica-setup` or choose **Agent Custodian · Connect Multica** in VS Code. [Save and verify a private profile](multica-inventory.md#check-the-connection) before reviewing local Linux worker folders. The runtime owner can [confirm reviewed agent replies and recovery evidence](multica-inventory.md#verify-agent-replies-with-the-runtime-owner).

For nominated Multica checkouts, use the [worker owner release workflow](multica-inventory.md#request-and-verify-a-worker-owner-release) to request and verify a signed 15-minute handoff. The CLI and dashboard show its state at scan time. A handoff cannot stop scheduler activity or authorize removal. The worker actions `archive-checkout`, `restore-checkout` and `retire-checkout` stay unavailable. Completion flags and archive evidence cannot release a managed root. Runnable package retirement also stays held without a compatible trusted verifier.

## Verify a previous checkout upload

On Linux, use an existing signed checkout receipt under `checkout_archives/ID.json` in this profile's private queue directory. Use the 32-character lowercase hexadecimal archive ID from the receipt. Worker uploads remain disabled in the queue. Generated-run receipts and standalone bundles are unsupported.

```sh
python3 -B "$CLI" queue checkout-check --profile "$PROFILE" --archive-id "$ID" --verify-in-scratch
python3 -B "$CLI" queue scan --profile "$PROFILE" --multica-live --github --details "$ROW"
```

The first command needs the private local key, the same trusted NAS mount and destination, GnuPG, Git and room for a private scratch restore. The transport requires a writable private destination. Verification reads the encrypted parts without writing to the NAS. It compares the complete restored file inventory, refs, index and objects offline. The temporary restore is removed on normal exit. The signed result stays beside the manifest as `ID.verified.json`. After interruption, preserve any remaining scratch data for inspection. A pending or failed result gives no verification credit.

For the second command, use the checkout row ID from a live scan. Allowlist the repository in `github_repositories` for current GitHub coverage. Without that access, remote coverage stays unverified. Ranked details in the terminal, offline HTML and VS Code distinguish local Git, the last verified restore, the current default branch and checkpoints. Scans read the signed result and compare the exact checkout inventory, project and run IDs, Git evidence and archive part identities. Missing or stale proof stays unverified. Scans never restore a checkout. A verified restore cannot establish a merge or release a worker. Persistent restore, upload and retirement each require separate authorization.

## Check capacity before dispatch

Use the `CLI` and `PROFILE` paths from [the scan setup](#2-scan-and-open-the-file). Set `REQUEST` to the absolute path of the request file below.

Run `python3 -B "$CLI" queue capacity --profile "$PROFILE" --request "$REQUEST" --json`. This reads the profile, request and [enrolled worker volumes](multica-inventory.md#worker-volumes-in-the-private-queue-profile). It writes only to standard output. Replace `--json` with `--html` for the offline dashboard on standard output. Keep either snapshot private. The command creates no queue state, makes no scheduler calls and never dispatches, reserves space or approves cleanup.

Use a private JSON request outside Git with the same permissions as the profile. Replace each `WORK` with the enrolled `filesystem_id`. Use whole bytes for peak **additional** writes. Omitted categories count as zero. You can copy `totals.review.volumes` from a current scan into `volumes` and add `headroom` for each requested filesystem. Reviewed allocations provide context only. The CLI reads current free space from pinned directory handles.

```json
{
  "volumes": {"WORK": {"headroom": 200}},
  "writes": {"WORK": {"input": 100, "checkout": 100, "build": 200, "scratch": 50, "staging": 30, "restore": 20}},
  "reservations": [{"id": "other-job", "volume": "WORK", "bytes": 400, "expires_at": 4102444800}],
  "revision": "revision-A",
  "owner": "team-A",
  "milestone": "demo",
  "reusable_input": {"revision": "revision-A", "verified": true, "read_only": true},
  "checkouts": [{"revision": "revision-A", "owner": "team-A", "milestone": "demo"}]
}
```

Include every concurrent job's remaining writes once per volume. Use `[]` for no reservations. Identical records with the same job ID and volume count once. Conflicting duplicates fail validation. Set `expires_at` to the actual expiry in Unix seconds. Expired reservations remain charged and make the estimate uncertain until the owner checks them. Include headroom even for volumes used only by reservations. Those volumes show zero requested writes. A reservation referencing an obsolete filesystem stays visible and marks the report partial.

The example assumes every write overlaps. With 1,000 free bytes, headroom leaves 800 available. The request and reservation need 900, a shortfall of 100. The limiting measured volume has the smallest margin. Unknown space, missing headroom or multiple participating ZFS datasets on one pool require a separate check. Check `capacity.volumes` and `partial` before dispatch. Exit zero means the report ran successfully.

The last five fields are optional. Provide a verified read-only store for the exact revision only after checking its contents and access. The estimate trusts this declaration for a reuse suggestion and keeps the full baseline cost. Matching checkouts flag a possible redundant clone. Isolate writable checkouts by owner and milestone, keep incremental build outputs outside source and offer completed outputs for archive review only after confirmed delivery and writer exit.

## Optional daily scan

To opt in manually, add one entry like this to your own crontab after testing the same local profile and paths. Match your usual PATH and state directory. Omit GitHub flags and NAS configuration for a local-only job.

```cron
15 7 * * * umask 077 && /usr/bin/python3 -B "$HOME/.agents/skills/cleanup/scripts/agent_cleanup.py" queue scan --profile "$HOME/.config/agent-custodian/review.json" >"$HOME/.config/agent-custodian/daily.log" 2>&1
```

Check the private log and current JSON after the first run. A daily scan updates the comparison baseline. Run an interactive scan with a fresh HTML filename for a new dashboard. Remove just this entry to stop. Never schedule completion, previews or actions.

---

[Visual tour](visual-guide.md) · [Multica worker setup](multica-inventory.md) · [Recovery](recovery.md)

## Storage review and version 1 snapshots

The optional `storage_review` block ranks the same findings shown by the terminal and offline viewers. It records filesystem pressure, project attribution, hold reasons, gaps, estimated recoverable bytes and the next review step. The existing provider findings, approval expiry and recovery requirements still govern actions. Choose a finding ID from a fresh scan when starting a separate preview.

Earlier version 1 reports still open through **Agent Custodian · Show Cleanup Review**. To return to 1.4.4, retain private evidence and receipts, use the previous CLI and viewer, and remove optional `dependency_reviews` and `build_reviews` entries from a copy of the profile for that version. Keep the original profile privately if you plan to resume the comparison. Check that a fresh read-only scan and a historical snapshot both open before resuming your workflow.

## Protect working builds by family

Use one versioned build directory per child of an explicitly enrolled family root. Separate targets, release channels, platforms and architectures into disjoint roots. The optional `build_families` profile field takes the same list as the owner's private enrollment below. A family declared only in the profile stays held until enrollment matches.

To opt in, create the owner-private directory `build-retention` under `${XDG_STATE_HOME:-$HOME/.local/state}/agent-cleanup`. Set the directory mode to `0700` and create `families.json` inside with mode `0600`. The state file is the enrollment used by standalone and queue paths. Keep it and the success records outside source trees. An unreadable or invalid enrollment holds affected cleanup, and a missing file in the enrolled directory holds all cleanup until the configuration is repaired. Profiles without build retention continue to work when there is no enrollment.

```json
{
  "version": 1,
  "build_families": [
    {
      "project": "editor",
      "target": "desktop",
      "platform": "linux",
      "architecture": "x64",
      "channel": "stable",
      "root": "/home/operator/builds/editor-linux-stable",
      "keep_count": 3,
      "min_days": 14,
      "success_record": "/home/operator/private/editor-linux-stable.json"
    }
  ]
}
```

After independently testing a build, record the UTC test time and the inventory digest while the tested output is still unchanged. The digest command prints local evidence only and runs no build or tests.

```sh
/usr/bin/python3 -B /home/operator/.agents/skills/cleanup/scripts/agent_cleanup.py queue build-inventory \
  --path /home/operator/builds/editor-linux-stable/build-042
```

The owner-private success record (`0600`) has this shape. Insert the actual digest and time from the independent test.

```json
{
  "version": 1,
  "family": {
    "project": "editor",
    "target": "desktop",
    "platform": "linux",
    "architecture": "x64",
    "channel": "stable",
    "root": "/home/operator/builds/editor-linux-stable"
  },
  "path": "/home/operator/builds/editor-linux-stable/build-042",
  "inventory_digest": "INSERT_TESTED_INVENTORY_DIGEST",
  "tested_at": "2026-12-29T07:30:00+00:00"
}
```

Keep the newest two or more builds, all builds at their cutoff timestamp, builds within the age floor of seven days or more, the last tested build, and existing holds. Version ordering uses direct build-directory modification times. Keep failed attempts in their own directories. Stale records, unknown ownership, changed tested contents and unverified inventories hold the family. To pin a later independently tested build, replace the private success record at the enrolled location. Any pending action needs a fresh review after the evidence changes. An older build outside these floors still needs the normal action-specific evidence and approval.

The guidance offered through `update-agents` explains checkout discovery, safe reuse, scratch reservation, active markers and tested-build handoff. Review its diff and approve it separately. A previously generated, unmodified managed block can be refreshed. Custom text outside it stays in place. Copy the current [monitoring and rollback instructions](reports.md#local-storage-monitor) into private operating notes as needed.

Before creating package output, run `queue prebuild --root DIR --executable NAME --json` against the existing effort. Check `possible_reuse` before starting another copy and confirm that any reuse meets the requested revision. If another build is intentional, leave the working proof, pinned output, source and assets in place. Family results report observed bundle versions, protected members and allocated bytes across the latest ten runs. Mac packages with distinct executable architectures stay in separate families. To include a private enrolled project and channel, pass `--profile` with a matching `build_families` entry. An enrolled Linux family uses its verified working-package inventory and leaves other directories out of the preview.

To preview completed work, use a private profile with enrolled worker roots and a pinned Multica workspace and runtime. This command requests read-only service evidence.

```sh
python3 -B "$CLI" queue scan --profile "$PROFILE" --multica-live --keep-completed 2 --min-completed-days 7 --json
```

This example keeps the newest two distinct runs for each project, ticket and work type, including ties. It also keeps work completed within seven days. Multiple folders from one run use a single slot. Both limits must be positive and supplied together. An ownership hold still applies when the preview recommends keeping or reviewing a run. Older work without proof of independent recovery stays on hold for archive review.

For a disk-only check, `queue space --keep-completed 2 --min-completed-days 7` can show unknown ownership and missing evidence. It has no live worker records, so it cannot confirm completed runs. Neither preview grants cleanup approval.
