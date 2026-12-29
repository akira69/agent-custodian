# Storage maintenance

Run these commands from the repository root. For an installed skill, set `S` to its absolute script path. Examples use a private directory on a separately mounted volume. Verify the mount identity, permissions and capacity before writing. Use canonical paths without symlinks. Treat paths, previews, receipts and archives as private.

## Archive a large file

```sh
S=skills/cleanup/scripts/agent_cleanup.py
STORE=/Volumes/Archive/custodian
IMAGE="$HOME/VM/system.qcow2"
python3 "$S" storage archive --source "$IMAGE" --destination "$STORE"
```

Close writers first. This command keeps the source and prints the path of the completed receipt. It transfers the regular file's bytes, including internal disk snapshots. It does not preserve host filesystem metadata, encrypt the archive or capture external backing files. Keep the entire receipt directory together. Only use receipts from trusted storage.

To pause ahead of a shutdown, add `--stop-at UNIX_SECONDS`. Allow time for the current operation to finish. Exit 75 signals a pause. Repeat the original command with a later deadline or omit the deadline. Custodian recomputes and checks completed chunks and transfers missing chunks. Keep the same source path, file identity and compatible zlib version. With a changed source, expect a new archive. Leave mismatched chunks intact for investigation. A hard stop can leave an unpublished temporary file.

Compression uses independent 64 MiB chunks. Single files larger than 64 GiB are supported. The 16 MiB receipt limit and the original generated-run tar safeguards remain in force.

```sh
# Use the exact receipt path printed by archive.
python3 "$S" storage verify --receipt "$RECEIPT"
python3 "$S" storage restore --receipt "$RECEIPT" --output "$HOME/VM/restored.qcow2"
```

Verification needs scratch space on the archive volume for the full expanded file. Restore checks compressed chunks and the original SHA-256 before publishing to a new path. Verification and restore accept the same deadline. An interrupted restore starts over.

## Compact offline QCOW2 disks

On macOS or Linux, install QEMU's `qemu-img` and `lsof`. Stop the VM and disable automatic restarts. Keep the files idle until the command exits. Include a paired settings disk in the same invocation. Omit the second image for a single disk.

```sh
SETTINGS="$HOME/VM/settings.qcow2"
python3 "$S" storage qcow "$IMAGE" "$SETTINGS" --destination "$STORE" --dev-root "$HOME/VM/scripts"
```

Inspect snapshot names, blockers, destination, predicted compact sizes and private allocation. A negative estimated free-space change means a replacement could consume more space. Unknown sharing produces a null estimate. Filesystem snapshots and other writers can change the observed result. Allow local staging room for both replacements and archive space for compressed data plus the larger expanded disk.

**Compaction removes internal snapshots from the live disks.** Scripts using saved state names may need the archived originals. Restore both members from their matching receipts to fresh paths to use those states again. This workflow supports standalone, unencrypted disks. Check for other images that depend on these disks before proceeding.

After approval, repeat the exact preview with its `approval_digest` in `DIGEST`.

```sh
python3 "$S" storage qcow "$IMAGE" "$SETTINGS" --destination "$STORE" --dev-root "$HOME/VM/scripts" --apply --approve "$DIGEST"
```

Custodian verifies a scratch restore, compares the current virtual contents and retains rollback copies through installation. Keep the printed receipt paths. The deadline is cooperative. In-flight tools, verification and rollback may take time.

If installation stops, leave the files and hidden journals together. Preview `storage qcow "$IMAGE" "$SETTINGS" --recover` in the same order. An uncommitted pair can roll back locally. For committed cleanup include the original `--destination` and verification options. Inspect the new preview and append `--apply --approve "$DIGEST"` with its new digest. Preserve all copies if verification fails.

## Review Unreal projects

```sh
python3 "$S" storage unreal --project "$HOME/Projects/Flight" --min-age-days 14
```

Close the editor and build tools. Review the eligible and blocked paths. Repeat with `--apply --approve "$DIGEST"` only after approving the preview. This deletes eligible caches permanently. A failure can leave a partially cleaned cache. Scan again before retrying. Only recognized files in project-level `Intermediate` and `DerivedDataCache` are eligible. The default is 14 days of project inactivity. Unknown files block that cache. Use repeated `--project` options for multiple projects.

Both Unreal and QCOW2 accept repeated `--active`, `--pin` and `--dev-root` paths. The first two protect overlapping paths. The last checks bounded trees for literal names in scripts and configuration, including snapshot names in files using `loadvm`. Historical references in non-executable notes and logs are advisory. Current references block changes. Omitted roots and dynamically constructed paths can hide dependencies.

## Verify near the NAS

Use a trusted POSIX host with the same archive visible at the mapped root, GNU sha256sum, Python 3 and this version of Custodian. Provision an SSH alias and its host key first. Place these connection options before `archive` or `qcow` on both preview and apply.

```sh
python3 "$S" storage --verify-host archive-host --remote-root /pool/custodian \
  --remote-cli /opt/agent-custodian/skills/cleanup/scripts/agent_cleanup.py \
  archive --source "$IMAGE" --destination "$STORE"
```

Uploads still use the mounted volume. SSH checks each compressed digest on the host. For compaction, the host runs the scratch restore and returns its byte count and SHA-256. Failures stop the operation. The SSH host must be able to read the private archive files and create temporary restore directories.

## Review build and installer evidence

Both queue scan modes recognize exact versioned editor downloads under `.vscode-test` and project-level `Intermediate` trees beside an Unreal project descriptor. Review keeps test profiles, Unreal source, binaries, saved data and other retained project files visible as separate holds. The Unreal review checks the known cache file types and the Git index if available. Use the separate `storage unreal --project` preview to verify age, dependencies and action scope.

A private version 1 profile can opt into local build references with `build_reviews`. Put the source under an explicitly enrolled root.

```json
{
  "version": 1,
  "roots": ["/private/build-fixtures"],
  "build_reviews": [
    {
      "kind": "test-runtime",
      "path": "/private/build-fixtures/.vscode-test/vscode-linux-x64-1.100.0",
      "reference": "/private/editor-reference/vscode-linux-x64-1.100.0"
    },
    {
      "kind": "installer",
      "path": "/private/build-fixtures/editor.zip",
      "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
      "members": ["editor"]
    }
  ]
}
```

Substitute a trusted installer digest and the exact ZIP member names from a trusted inventory. The reader checks bounded ZIP central-directory metadata without extracting any members. A lone empty `.complete` file is an allowed completion marker. Split archives, ZIP64 containers, special entries and unexpected members stay held. Build references supply advisory evidence. Queue review of runtime and Unreal tree activity requires Linux process visibility. An inaccessible process or exhausted inspection budget holds the finding. Tracked build paths stay held even when the supplied reference matches. Confirm the exact download, platform and rebuild inputs before acting.
