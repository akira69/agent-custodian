# Archive generated agent runs

[All guides](README.md) · [Agent Custodian](../README.md)

Give each development effort its own directory under an ignored output path. Point `--runs` at the **effort directory**. Each immediate subdirectory represents one run.

```text
outputs/agent-runs/review/
├── 2026-04-01-a/    # .archive-ready, builds/, logs/, traces/
├── 2026-04-09-b/    # .keep
└── 2026-04-10-c/    # .active
```

## Set up an agent

Add a rule like this to the project's agent instructions and specify the approved archive location. Installing the skill alone schedules no transfers.

> Write generated files to a unique run folder and create `.active` before writing. After all writers close, remove `.active` and create an empty `.archive-ready` file at the run root. Pin dependencies with `.keep`. At task wrap-up, preview completed runs for this effort. Move them only when the project authorizes archiving to the mounted destination.

Keep source, credentials and unique deliverables outside these folders. The command excludes runs with tracked files, nested repositories, app bundles, Photos libraries, hard-linked files or symlinks. It also protects sibling runs targeted by detected symlinks. Use `.keep` for dependencies outside the scan. Use a platform-specific backup tool for files requiring macOS extended attributes or ACLs.

## Preview and move

From your project directory, adjust the script and NAS paths for your installation. For a repository checkout, set `S` to the absolute path of `skills/cleanup/scripts/agent_cleanup.py`.

```sh
S="$HOME/.codex/skills/cleanup/scripts/agent_cleanup.py"
RUNS="outputs/agent-runs/review"
DEST="/Volumes/Data/review"
python3 "$S" archive --runs "$RUNS" --destination "$DEST"
```

Preview lists candidates. By default, `--keep 2` protects the two newest eligible runs even if both are old. Of the remainder, only runs whose newest modification is older than `--days 7` qualify. Marker files count toward that age. Seven days and two eligible runs are enforced minimums. Increase either for stricter retention.

Keep private paths and expected NAS identity in local configuration. Verify the actual mount source and any project identity marker before authorizing a move. The script checks mount and directory continuity but cannot authenticate a particular NAS. Confirm the intended share is mounted and the destination directory exists on a separate volume. Moving requires enough temporary space for one compressed run and, outside native Windows, `lsof`. **The following command processes every eligible run without another prompt.** It recomputes eligibility each time.

```sh
python3 "$S" archive --runs "$RUNS" --destination "$DEST" --days 7 --keep 2 --move
```

The move checks for open files and changes, creates a dated folder per run and verifies `run.tar.gz` by SHA-256 on readback. Its `receipt.json` contains the run name, relative names, sizes, modes and checksums. Keep the share private. The original path stays in a local recovery record with the package digest and mount identity. Before local removal the command reads back this record and rechecks the source, remote files, protected paths, open files and retention rules. Keep writers stopped throughout the move. These checks cannot lock out concurrent changes.

| Result | Meaning |
|---|---|
| `SKIP` | The run was busy or changed before packaging. |
| `VERIFIED` | The remote package and receipt passed verification. |
| `RETAINED` | The final checks prevented local removal. |
| `MOVED` | Local removal completed. |

If a transfer stops, inspect the last reported path. Treat folders without a verified receipt as incomplete. Retrying creates a fresh folder. If removal stopped partway through, check the verified package before restoring missing files.

## Restore a run

Find the local ID with `history`. Mount the same share, choose a new absolute path under a private local folder and preview before applying. Allow temporary space for the compressed package as well as the restored files.

```sh
python3 "$S" history --kind run
python3 "$S" verify RECORD
python3 "$S" restore RECORD --to "$HOME/recovered-run"
python3 "$S" restore RECORD --to "$HOME/recovered-run" --apply
```

Verification checks the mount, receipt, compressed digest and each file. Restore accepts one marked run with up to 200,000 regular files and directories, 64 GiB expanded and a 64 MiB receipt. Links, special files, unsafe names and case collisions stop recovery. The new directory holds the run's contents directly. On Unix only the owner gets access and files retain the owner execute bit. Other permissions and timestamps can change. The remote package stays in place. If interrupted, inspect `needs-review` entries and any partial output before retrying into a new path.

Run restoration requires the original installation's local archive record. Cross-host,
shared and previously imported runs cannot be restored, including after a retry.
If local history is missing, `history --import-receipt` can still preview one receipt.
An independently saved SHA-256 can check integrity. It cannot establish local origin.
Receipt indexing with `--apply` is disabled. Legacy receipt paths are ignored.

```sh
python3 "$S" history --import-receipt "$RECEIPT" --sha256 "$TRUSTED_SHA256"
```


## Directory archive enrollment

An optional `directory_archives` list in the private version 1 queue profile nominates exact, nonoverlapping
Linux release directories and standalone Git checkouts. Configure the existing `archive` mount,
destination, export and private local key first. Each entry contains an absolute canonical `path` and
a `kind` of `release` or `checkout`. Set `publisher_fingerprint` on a release entry to require the
[publisher signature check](retirement-review.md#independent-directory-evidence).

Directory evidence requires owner-controlled local files and an idle source. Managed paths, generated runs,
protected paths, live locks, recognized credentials, linked parents, special files, nested mounts and
extended metadata such as ACLs block evidence. Local files and Git blobs are held for recognizable
private-key armor endings or PuTTY key headers, even when the start of an armor delimiter is absent.
The limit is 200,000 entries and 64 GiB of logical file data.
Internal hard links are recorded as groups. Links shared with files elsewhere count as source evidence.
Each copy must contain the full content independently. The inventory checks symlink chains against the
directory entries and holds broken, escaping or cyclic links. Capacity checks reserve space for full logical
expansion in local staging, private verification scratch and the share.

The inventory records numeric ownership, modes, nanosecond modification times, link text and file digests.
Keep the bounded catalog and source identity with private archive records. Review source activity and mount
identity again before trusting earlier evidence. An enrolled directory protects its source, ancestors
and members from queue removal. Independent archive copies and restores remain available through their
own approvals. Directory evidence grants no retirement eligibility.

### Publish one independently recoverable directory

Use [the private queue profile](queue.md#optional-queue-archive), trusted Linux GnuPG and Git where applicable.
Start with an idle nominated directory and a complete `queue scan`. Use each exact `archive-directory` finding ID
and keep the order if selecting several. Review the inventory digest, destination, planned archive ID and
verification facts in the preview. Apply only the explicitly approved digest.

```sh
python3 -B "$CLI" queue preview --profile "$PROFILE" --action archive-directory --id "$ID"
python3 -B "$CLI" queue apply --profile "$PROFILE" --action archive-directory --id "$ID" --approve "$DIGEST"
```

Each successful result identifies its source, signed `directory-v1` receipt, private catalog and one opaque
`.directory.gpg` object. The share receives ciphertext only. The catalog supplies exact member boundaries,
hashes and metadata for the directory's encrypted byte stream. Its authenticated length and SHA-256 live in
the much smaller receipt, alongside the plaintext and ciphertext lengths and digests and the source and
remote object identities. Back up the receipt and catalog as a pair. No sibling archive is needed.

The queue reopens the encrypted object, decrypts it in private local scratch, and verifies exact and relocated
trees. After rechecking the share, catalog and profile, it hashes the original again and checks its identity
before signing the verified receipt. The receipt records the source as observed during that final inventory.
Keep writers stopped throughout verification. Offline Git verification checks each standalone checkout,
including shallow, detached and unborn states. Shared source file content is packaged independently.
A hard-linked symlink whose aliases require different relative text to relocate stays held. Relative names, numeric ownership,
mode and modification time must be representable on the verified local filesystem. Restores use an exclusive
directory rename on Linux. Unrecognized filesystems, changed identities and unavailable tools hold recovery.

The result shows archive status, independent recovery and local retirement eligibility separately. Directory
archives always hold local retirement, including runnable releases and signed packages. Signature checks
establish publisher and integrity evidence. Launch readiness still requires separate runner evidence. Managed
worker uploads stay disabled.

### Restore exact or portable links

Run a new `queue scan` for the `restore-directory` ID. You can remove the enrollment after upload and still
restore from the same private profile and receipt namespace. If you place a new protection on
the old source, remove any conflicting source nomination while retaining its receipt. Select an
unused absolute path with an existing, private local parent outside the original, archive state,
and protected or managed paths. An exact restore preserves
absolute link text. It may refer to the unavailable original path, so use a separate portable restore to use
internal absolute links after relocating the tree.

```sh
python3 -B "$CLI" queue preview --profile "$PROFILE" --action restore-directory --id "$RESTORE_ID" --destination "$EXACT"
python3 -B "$CLI" queue apply --profile "$PROFILE" --action restore-directory --id "$RESTORE_ID" --approve "$EXACT_DIGEST"
python3 -B "$CLI" queue preview --profile "$PROFILE" --action restore-directory --id "$RESTORE_ID" --destination "$PORTABLE" --portable
python3 -B "$CLI" queue apply --profile "$PROFILE" --action restore-directory --id "$RESTORE_ID" --approve "$PORTABLE_DIGEST"
```

For a batch, supply one `--destination` per repeatable `--id`, in selection order. The preview binds every
destination and its parent's filesystem and identity. It binds one mode for the whole selection. Choose
distinct destinations with paths that do not overlap. The apply commands take the mode and destination only
from the approved preview. A changed parent, an existing leaf or a changed receipt or share stops the
restore. A successful portable output records the transformed manifest digest and verifies link resolutions
against the restored tree.

### Required Linux NFS recovery drill

First run the focused `test_directory_archive.py` suite with real GnuPG and the default synthetic share.
This covers installed recovery separately in `test_install.py`. For the release gate, use a dedicated disposable
Linux NFS export mounted under `/mnt`. Confirm that it contains no production data and supports private user-owned
directories. Run the mounted test on a host with complete activity visibility and trusted Git and GnuPG.

```sh
CUSTODIAN_TEST_NFS_MOUNT="$DISPOSABLE_NFS_ROOT" \
  python3 -B -m unittest discover -s tests -p test_directory_archive.py -k mounted_round_trip -v
```

The test verifies that the supplied directory is an actual NFS export root. It creates its own private subfolder
and temporary key, uploads six synthetic releases, takes the originals offline, and restores five outputs
with working relocated Python links. It truncates the sixth opaque object and checks that recovery is held
and the originals still match. Keep the test result and per-member plaintext and ciphertext digests, bytes
written, logical payload bytes at peak scratch occupancy and the reserved capacity with the private release
gate. Include a filesystem peak measurement for physical allocation when testing on a dedicated scratch
volume. Save the failed member's outcome and confirm that a later attempt uses a fresh preview. Ordinary CI
runs the synthetic drill. The real NFS test is a separately required manual gate and skips unless explicitly
enabled.

See [queue recovery and key rotation](recovery.md#private-queue-archive-recovery) for interrupted uploads,
host loss and rollback.

---

[Large files and development caches](storage-maintenance.md) · [History and holds](recovery.md)

Directory review shows whether an authenticated catalog matches the enrolled
source and whether a separate `restore-directory` drill has succeeded. A
successful drill records a private authenticated result bound to that exact
receipt. The directory-v1 receipt and recovery instructions retain their
existing format. A matching package elsewhere covers only that package.
