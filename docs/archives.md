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
identity again before trusting earlier evidence. Directory evidence grants no retirement eligibility.

---

[Large files and development caches](storage-maintenance.md) · [History and holds](recovery.md)
