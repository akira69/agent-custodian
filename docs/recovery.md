# Recover files and review cleanup history

[All guides](README.md) · [Agent Custodian](../README.md)

## Quarantine and restore

Use a private local state directory with space for a second copy. Stop writers first. On macOS, Linux and WSL install `lsof` for open-file checks. Windows uses native file and stream checks. Set `ROOT` to the project directory you want to inspect.

```bash
S=skills/cleanup/scripts/agent_cleanup.py
python3 "$S" scan --root "$ROOT" --only archives,artifacts --quarantine
```

Use the printed plan ID and substitute your reviewed item numbers for `3 5`. The second command removes originals after verification.

```bash
python3 "$S" apply --plan "$PLAN" --quarantine --dry-run 3 5
python3 "$S" apply --plan "$PLAN" --quarantine 3 5
python3 "$S" history --json
```

Quarantine supports ordinary archives, backups, build outputs, regenerable folders and clean linked Git worktrees. `scan --quarantine` hashes regenerable files and worktree contents, including ignored outputs, and binds the plan to reversible cleanup. A normal scan suffices for the first three kinds. Use explicit IDs. Branch deletion, caches, logs and trash need separate review. A mixed unsupported selection stops before any removal. Busy files, links, nested repositories, recognized sensitive files, named streams and unsupported permissions or extended metadata can block a transfer. Keep independent backups of unique work.

Each path gets a recovery ID. Quarantine verifies SHA-256 hashes, rechecks the source and keeps the copy under `$XDG_STATE_HOME/agent-cleanup/recovery` (default `~/.local/state/agent-cleanup/recovery`). A move on the same disk can free zero bytes or use additional space. Measured disk changes can include unrelated activity. [Retention and holds](#retention-and-holds) control when file copies become eligible for manual purge.

Set `RECORD` to a recovery ID. The first command previews restoration to the original location. The second restores to a different, unused absolute path. Omit `--to` to restore at the original location. Existing files and directories are never overwritten or merged. The parent must exist. Windows requires compatible inherited permissions.

```bash
python3 "$S" restore "$RECORD"
python3 "$S" restore "$RECORD" --to "$NEW_PATH" --apply
```

Restore keeps the recovery copy. If an operation stops, inspect `history --json` and `history --claims`. For `needs-review`, check both the original and recovery folder. Preview into an unused location to verify that the payload is complete. Leave partial output intact until you reconcile the copies. A failed restore can leave a partially written destination.

### Recover a Git worktree

Use a trusted repository. Close editors and stop builds. Run the scan below and review the worktree ID. Set `PLAN` and `ITEM` from that scan, then preview and apply. Set `RECORD` from the result or `history --kind worktree`.

```sh
python3 "$S" scan --repo "$REPO" --only git --quarantine --all
python3 "$S" apply --plan "$PLAN" --quarantine --dry-run "$ITEM"
python3 "$S" apply --plan "$PLAN" --quarantine "$ITEM"
python3 "$S" restore "$RECORD"
python3 "$S" restore "$RECORD" --apply
```

Quarantine pins the exact commit under `refs/agent-cleanup/recovery/RECORD` in the original repository. It verifies the files, including safe ignored outputs, before asking Git to remove the checkout. It keeps the branch. Main checkouts, dirty, locked or busy worktrees, uncertain ownership, active sessions, submodules, private worktree refs and unsupported layouts are excluded. Keep both the original repository and local recovery data. Keep writers stopped throughout removal. Another process can still write between the final check and Git removing the directory.

Restore asks Git to register the worktree again, rebuilds the index and verifies the recovered files and HEAD. A detached checkout returns detached. If the original branch moved, disappeared or is checked out elsewhere, use a different, unused absolute path for detached recovery. Existing branches and other checkouts stay unchanged.

```sh
python3 "$S" restore "$RECORD" --detached --to "$NEW_PATH"
python3 "$S" restore "$RECORD" --detached --to "$NEW_PATH" --apply
```

If restore stops, inspect `git worktree list` and the recorded `destination` in `history --json` before retrying. A partial checkout can still own the branch. Keep the recovery ref and payload while you reconcile it.

## Retention and holds

**Purge is always manual.** Local file copies become eligible for review 30 days after quarantine by default. Restoring a file keeps the copy, its deadline and any hold. For a different policy, create `retention.json` beside `host-id` in your private local state directory. For example, keep backups for 90 days and other file copies for 30 days.

```json
{"days": 30, "by_kind": {"backup": 90}}
```

Use positive whole days. Supported overrides are `archive`, `backup`, `artifacts` and `build-output`. Each new copy records its minimum retention period. A longer current policy extends protection while in effect. Reducing or removing that policy cannot move the deadline earlier than the original minimum. Invalid settings block new file quarantines and purges. Use a hold for indefinite protection.

```bash
python3 "$S" history --json
python3 "$S" hold "$RECORD"
```

Use `unhold "$RECORD"` only to release an intentional hold. This changes eligibility and invalidates old approvals. To preview eligible copies, run the following command.

```bash
python3 "$S" purge --expired
```

Review each original path, size and recovery ID. `--json` also lists skipped record IDs. **Purge permanently removes the selected recovery copies**, including the last copy if you have never restored it. It keeps the manifest. Git worktrees, recovery refs and NAS archives are excluded. Do not proceed if you need any selected copy.

Only after review, set `PURGE_PLAN` to the purge preview ID and replace `2 4` with the numbered items from that preview.

```bash
python3 "$S" purge --plan "$PURGE_PLAN" 2 4 --apply
```

The plan is local and valid for up to 24 hours. Purge checks the whole selection before removal and each item again before acting. Changes, holds, open files and unverified copies block removal. A failure after removal starts can leave a partial batch. Inspect `history --json` and records marked `needs-review` before retrying.

### Protect recovery copies by original build path

Standalone `purge --expired` checks both the recovery payload and the original path recorded at quarantine. [Working-build enrollment](queue.md#protect-working-builds-by-family) applies even if quarantine happened before enrollment. A pin added after preview or a change in build evidence invalidates the selection. An absent original working build holds the family because the current tested inventory cannot be confirmed. Preserve that recovery copy and verify or restore the working build before reviewing its family again. Existing expiry, per-kind retention and manual holds still apply.

Before downgrading from 1.7, disable the operator-managed monitor schedule and preserve working-build protection with explicit pins and recovery holds. Keep the private enrollment and evidence, monitor history, any archive or key material and the 1.6-compatible restore tooling required by retained receipts. Reconcile any interrupted action before retrying.

## Verify and quarantine a secondary npm installation

In the private version 1 queue profile, enroll the parent project in `roots`. Add one
`dependency_rebuilds` entry per idle, disposable secondary install. Use canonical
absolute paths for the exact `node_modules` directory and its independent owner-only
local npm cache. This enrollment is the owner's confirmation that the installation
is secondary. Nominated caches stay protected from disk actions in this profile.
Keep primary, shared and active installations out of the list. A directory archive
nomination protects the entire source. Queue removal cannot select that source,
its parent or any member, including an enrolled dependency install.

```json
{
  "version": 1,
  "roots": ["/home/me/secondary-test"],
  "dependency_rebuilds": [
    {"path": "/home/me/secondary-test/node_modules", "cache": "/home/me/offline-npm"}
  ]
}
```

A `dependency_reviews` reference remains comparison evidence and existing comparison
holds still apply. To verify an independently rebuilt copy, use a fresh queue scan and the displayed `verify-dependencies` ID.

```sh
python3 "$S" queue scan --profile "$PROFILE"
python3 "$S" queue preview --profile "$PROFILE" --id "$ID" --action verify-dependencies
python3 "$S" queue apply --profile "$PROFILE" --id "$ID" --action verify-dependencies --approve "$DIGEST"
```

The Linux verifier uses root-owned system Node and npm at `/usr/bin/node` and
`/usr/bin/npm`. It copies the project manifest and lockfile to private local scratch
and stages only the cache blobs matching the lock's SHA-512 tarball entries. The
public npm registry tarballs must already be in the approved cache. The rebuild runs
offline, with no lifecycle scripts, credentials, project npm config, audit, funding
or version checks. It leaves the original project and cache in place. Simple npm tar
files are supported within 1,024 lock records, 25,000 entries, 256 MiB and a two-minute
cache and npm budget. Custom registries, linked dependencies, unsupported tar metadata
and installations requiring lifecycle output or generated binary links stay on hold.
Incomplete process visibility can also hold a project that otherwise compares exactly.
The verifier checks every enclosing Git index. A tracked dependency, a changing or
unreadable index, or a linked Git worktree holds the install. Quarantine checks
the index again immediately before removing the original.

The private receipt binds the two manifests, installed metadata, filesystem and file
identities, trusted tool identity, retained cache blobs and matching tree digests. Rescan to see a
`quarantine` offer for the unchanged folder, then use that scan's ID and a separate
preview and approval. Each approval is single-use and expires in 900 seconds.
Quarantine rechecks live inputs and the rebuild receipt, verifies a local recovery
copy, and reports zero reclaimed bytes. Another scan can offer a separately approved
`restore-output` to the absent original path. Follow the same preview and apply
commands with those action names and the new IDs and digests. This offer uses the
original private profile and stays available while the original path is within
an enrolled root, even after removing the `dependency_rebuilds` nomination.
`queue receipt` includes the local recovery ID. The copy is also visible in ordinary
`history` and supports the existing `restore`, `hold`, `unhold` and separately
approved manual `purge` commands above.

For an interrupted batch, inspect `queue receipt` and local recovery history before
reconciling the batch or retrying. To disable new dependency offers, remove
`dependency_rebuilds` from the profile. Retain local quarantine manifests and payloads.
Keep the 1.6 reader and private state for outstanding dependency quarantine or
directory archive recovery before returning to 1.5. Use a fresh scan and preview after either upgrade or rollback.

## Private queue archive recovery

Keep the exact private profile path and its `queue/<profile-id>/` state. For each `directory-v1` archive,
retain both `directory_archives/ID.json` and `directory_archives/ID.catalog`. Keep generated-run receipts
under `archives/`. The opaque NAS objects and separately recovered keys complete the recovery set.
Protect a private backup of state and profile outside the archive share, and keep keys in independent custody.
Verify the recovery set while the source is still available.

To restore after rotation, recover the historical passphrase into a private mode-0600 local file outside
the repository and share. In the same profile at the same path, add its absolute path as
`archive.historical_key_file`. Keep the current `key_file` entry. Rescan and take a new
`restore-directory` or `restore-archive` preview. Historical-key mode only offers restores for matching
receipts and disables archive-provider uploads and retirement. Remove the historical-key field when
finished and rescan. Old approvals expire or become invalid when the profile changes. Confirm independent
recovery again for the current published key before requesting any generated-run retirement. Its
fingerprint hashes the passphrase bytes after removing one optional final newline.

After host loss, preserve the backed-up state, matching profile path, compatible reader, independently
recovered key and original encrypted objects. Reestablish the pinned export and verify its identity before
importing any state. Confirm the local profile and state are privately owned. Start with a read-only scan
and attempt a separately approved restore into a new directory. A rebuilt host may see different mount
or remote object identities. The queue holds those archives until the verified original access can be
restored. Preserve the recovery set and use your independent backup if the original identity cannot be
reestablished. Changing receipt identifiers or importing a receipt as deletion authority cannot make a
copy safe to use.

After an interruption, read `queue receipt` with the approval digest. Look at each outcome's phase,
archive receipt, object and staged destination. An incomplete directory receipt may have an opaque
object on the share and local scratch from the interrupted verification. Preserve both plus the original.
A verified first member in a partial batch remains recoverable independently. Failed directory restores
can leave a private staging directory for inspection. Use the recorded stage path and inspect a restore
with an uncertain final commit before reusing its destination. Reconcile the exact batch only after inspection,
then rescan and request fresh approval. Successful retries use different archive IDs. Do not delete partial
objects to make a retry possible.

To roll back new offers, remove the `directory_archives` enrollment and keep the 1.6 recovery reader,
private catalog and receipts, ciphertext and key access until every retained object is independently
recoverable. Older generated-run readers ignore the separate directory receipt namespace.

## Search cleanup history

```sh
S=skills/cleanup/scripts/agent_cleanup.py
python3 "$S" history --query my-project --kind worktree
python3 "$S" history --agent copilot --since 2026-01-01 --until 2026-01-31 --json
python3 "$S" history --id RECORD_ID
python3 "$S" history --claims
```

History reads local action summaries and versioned recovery manifests. It shows applied and unsuccessful attempts, including older logs. A history entry alone cannot restore a deleted file. Events appear newest first. Timestamps without an offset are treated as UTC. Filters use inclusive calendar dates as recorded. Agent filtering only finds labeled rows. Damaged records appear as `unavailable` in unfiltered results.

During apply, a claim reserves the target against another client using the same local state. Parent and child paths conflict. An interrupted process can leave a claim behind. Inspect `history --claims`, check for active clients and reconcile the filesystem with the log before retiring an abandoned claim. Use `history --claims --json` for machine-readable output. The listing includes regular and queue claims, registration locks and their exact paths. New queue claim names identify the operation. Claim listings reject history filters. Claims never expire automatically. Keep history private because paths can reveal project names.

---

[Review a new plan](cleanup.md) · [Restore an archived run](archives.md#restore-a-run)

For directory recovery coverage, restore each selected directory to a fresh
private destination with sibling sources unavailable. Review the independent
result for each receipt. A changed source requires a fresh preview. A drill
does not change the directory retirement hold or grant removal approval.
