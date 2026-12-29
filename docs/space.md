# Review disk usage and Orbit caches

[All guides](README.md) · [Agent Custodian](../README.md)

[See the browser report](visual-guide.md#read-an-offline-html-report) or [open a saved review in VS Code](vscode.md#open-a-cleanup-review).

## Find disk space on macOS and Linux

From the repository or an extracted CLI bundle, run this read-only review. It requires no profile, network connection or GitHub login.

```sh
umask 077
S=skills/cleanup/scripts/agent_cleanup.py
python3 -B "$S" queue space
python3 -B "$S" queue space --html "$HOME/custodian-space.html"
```

Use a new private HTML filename outside repositories. For VS Code, save the output of `queue space --json` locally and open it with **Agent Custodian · Show Cleanup Review**. Reports include absolute paths.

The default scan checks common developer caches, older Copilot packages and code-server installers, VS Code downloads, Codex visualizations and Linux journals where present. On macOS it also checks Library caches, Xcode build data, archives and simulator storage. Archives, simulator data, logs and deliverables are for inspection. A newer cached package does not establish which version is installed. Confirm versions, active processes, offline needs and a recovery source before any cleanup.

To investigate other folders, supply one or more `--root DIR` arguments. These replace the defaults unless you add `--include-defaults`. A large tree can take several minutes. Only scan directories you are authorized to inspect.

```sh
python3 -B "$S" queue space --include-defaults --root "$HOME/projects" --root "$HOME/work"
python3 -B "$S" queue space --root "$HOME/Downloads" --min-size 50M --hash-budget 16G
```

The scan compares same-size files of at least 100 MiB by fresh SHA-256, with a 32 GiB read budget by default. Unverified candidates are reported separately. The walker skips sensitive names, symlinks and nested filesystem boundaries. A root must be a real directory. Each inode counts once. Cache estimates and extra copies can overlap, and shared blocks or snapshots can reduce the physical space recovered. Keep virtual disks and Git packs intact. Equal contents alone cannot establish whether a file is needed. Space reports never generate removal commands.

## Selective Orbit cache cleanup on Linux

Run the preview as the account that owns the indexes. Give it existing checkout parents and exclude protected project names. Use one or more `--only` flags to narrow a second preview to specific IDs.

```sh
umask 077
S=skills/cleanup/scripts/agent_cleanup.py
python3 -B "$S" queue orbit --root "$HOME/projects" --exclude current-project
report=$(mktemp "$HOME/orbit-review.XXXXXXXX.json")
python3 -B "$S" queue orbit --root "$HOME/projects" --exclude current-project --json > "$report"
printf '%s\n' "$report"
```

Open the JSON file in a trusted local VS Code window and run **Agent Custodian · Show Cleanup Review**. Keep this file private. It includes paths and may contain a short-lived approval code. The viewer displays graph IDs, sizes and hold reasons. To select fewer graphs, repeat the preview with `--only ID` for each one.

The command uses `orbit workspace list` to map revision records to generated graphs in `~/.gitlab/orbit/var`. Each graph ID is counted once. The preview ranks missing checkouts by allocated bytes. It omits excluded, ambiguous and out-of-scope IDs. It holds existing checkouts, pending refreshes, open or locked graphs, uncertain paths and unrecognized files. Check that the expected volume is mounted before reviewing a missing checkout. An explicitly given parent can be a stable directory alias. Links below it block cleanup.

After reviewing the paths and obtaining approval, repeat the same preview command with `--apply APPROVAL`, substituting its 15-minute token. Save the private JSON result for removed IDs and the observed change in free space. A changed selection requires a fresh preview. A filesystem error during removal can leave a partial batch. Inspect the reported ID and rescan before retrying.

Custodian preserves the manifest, revision databases, locks and source files. A restored checkout can use its existing database and regenerate graph files during indexing after changes. No global reset is needed. If Linux prevents inspection of open files, the scan stops. Resolve the access issue before retrying.

---

[Review Git and storage together](queue.md) · [Inspect large files](reports.md)

## Project storage review

The terminal, JSON, HTML and VS Code use the same ordered findings. The first volumes have the smallest measured free fraction. A blank filesystem or an unknown free percentage means pressure could not be measured. Findings on the same filesystem use the allocation from the existing walk. Hard-linked files and overlaps contribute to allocation once. Duplicate groups remain visible, including across volumes, and contribute no cleanup savings.

Use `--volume FILESYSTEM_ID` with `queue space` or `queue scan` to filter the ranked review and `--details FINDING_ID` in the terminal to expand a row. Estimated recoverable bytes, provider savings, archive candidates and holds have separate totals. Unknown sharing prevents an estimate for the affected row. Open evidence in the HTML or VS Code row to see the next check and recovery requirements.

## Compare an npm installation

Add an optional `dependency_reviews` array to a private version 1 queue profile.

```json
{
  "version": 1,
  "roots": ["/private/projects/demo"],
  "dependency_reviews": [
    {
      "path": "/private/projects/demo/node_modules",
      "reference": "/private/reference/demo/node_modules"
    }
  ]
}
```

Both paths must be exact, distinct local `node_modules` directories. The source must be visible in the enrolled scan. Independently prepare the reference on the same platform and stop processes that use either tree before scanning. The comparison reads package manifests, npm lockfiles and installed package metadata. It checks file names, modes, contents, identities and safe internal link targets. It does not run npm or access a registry. Missing files, custom media, changed executables, nested repositories, workspace links and unsupported dependency inputs are reasons to hold.

A copied executable can match a reference when its declared bin mapping and exact installed target explain the destination. An exact empty package-internal vendor marker can be annotated only where there is no applicable hold. A matching tree is `comparison_only` evidence. It receives no cleanup credit and supplies no action. Tree comparisons currently require a bounded Linux process-table check. Other platforms and accounts with incomplete visibility hold the comparison. Comparison reads share the scan hash budget and stop at the inventory limits.
