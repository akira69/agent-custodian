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

## Diagnose low disk space

Both `queue space` and `queue scan` keep system cache estimates separate from the folders you selected. Add `--system-caches` only when standard local package cache directories and the Linux Docker socket are in scope. The check reads standard locations in your home folder, so custom package manager paths can be missing. It queries the local Docker daemon for its data location and reported build-cache estimate. A missing or unverified provider is never cleanup credit. Neither estimate grants approval. A cache can already be in the folder total.

Use the claim minimum configured for the affected Multica worker and a free-space target for that volume. An online worker can still refuse claims below its minimum. The following example assumes a 5 GiB minimum and an 8 GiB target. Specify the actual minimum because a heartbeat does not supply that value. Use `--volume ID` to focus the pressure review when a scan covers multiple volumes.

```sh
umask 077
python3 -B "$S" queue space --root "$HOME/.cache" --system-caches \
  --multica-min-free 5GiB --target-free 8GiB --json > "$HOME/space-before.json"
python3 -B "$S" queue space --root "$HOME/.cache" --system-caches \
  --multica-min-free 5GiB --target-free 8GiB --previous "$HOME/space-before.json"
```

Use a fresh private file outside the scanned roots. Only compare trusted reports. Thresholds accept decimal GB or binary GiB. A bare G means GiB. The measured free-space change includes other writes and deletions across the volume. It requires the same Linux boot, device, filesystem identifier and capacity, and observations no more than seven days apart. Missing evidence leaves the change unknown. Previous reports are limited to 32 MiB and cannot supply approvals.

A space scan groups ticket-shaped paths such as `ABC-123-build` by label and volume, counting Git markers and local pins without entering Git metadata. A live worker scan groups enrolled evidence by issue, counts runs with holds, and reports observed shared Git object files, dependency edges and verified checkout restores. The inventory counts each file identity once. A catalog match alone cannot establish recovery. Groups are for review only. Unknown data, uninspected checkouts and partial scans cannot support a cleanup estimate.

## If a scan stops

Check the affected directory and reason in the terminal, the dashboard coverage section or `coverage_gaps` in private JSON. Split large scopes into smaller authorized subfolders. The queue walker checks a default budget of 200,000 entries across the selected roots, 128 levels, 10,000 findings during discovery and 120 seconds between the start of discovery and a progress check. A blocked operating system call can take longer. Duplicate hashing has a separate byte budget. The walker stops at the first exhausted limit and reports the affected root and any remaining unstarted roots. Results from a partial walk are incomplete. A failed monitor observation leaves its prior baseline intact.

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

The optional ticket review groups observed allocation by filesystem, enrolled
workspace and issue. Each observed filesystem identity counts once. Files
shared by several groups appear once in a separate volume row. Equal content
on two distinct inodes uses two allocations. Shared extent measurements outside
the observed scan remain unknown.

Ticket groups show dependencies, local holds and recovery coverage for review.
Read the unknowns before interpreting any totals. Package cache and Docker
estimates remain separate. Ticket review contributes zero approved savings.
For a multi-volume review, pair `--multica-min-free` with `--claim-volume FILESYSTEM_ID` to identify the affected worker volume. If the selector is missing on a multi-volume scan or fails to identify exactly one measured volume, the report lists the measured IDs in a warning (`claim_warning` in JSON). The explicit minimum is ignored. Existing monitor thresholds still apply. At exact equality the worker meets the disk minimum with zero spare headroom. The optional free-space target remains separate from claim eligibility.

An enrolled local monitor can record up to seven complete observations per forecast series. Set optional `monitor.claim_min_free_bytes` by enrolled root to record the applicable worker claim threshold. The existing `monitor.min_free_bytes` values describe desired free space. A forecast needs at least three comparable observations spanning 24 hours and a latest reading within 24 hours. It uses the median daily drawdown and warns at an observed deficit or an estimated crossing within 48 hours. Replaced mounts, changed capacity, sparse history and an increase in the latest free-space reading can leave the forecast unknown. Use `queue space --forecast-profile /private/monitor.json` to read the matching enrolled volume history alongside current measurements. Missing forecasts leave current pressure and signed measured changes available.
