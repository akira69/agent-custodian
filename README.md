<p align="center">
  <img src="skills/cleanup/scripts/icon.png" alt="Agent Custodian logo" width="128" height="128">
</p>

<h1 align="center">Agent Custodian</h1>

<p align="center">
  <b>Find what takes up space in your projects, protect active work and review what you can clean up.</b><br>
  Use the <a href="https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian">VS Code extension</a>, the Python CLI or the <code>/cleanup</code> skill.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3776AB.svg?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20WSL%20%7C%20Windows-555.svg" alt="macOS, Linux, WSL and Windows">
  <a href="https://agentskills.io"><img src="https://img.shields.io/badge/Agent%20Skills-compatible-2ea44f.svg" alt="Agent Skills compatible"></a>
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="https://github.com/akira69/agent-custodian/releases/latest">Latest release</a> ·
  <a href="vscode/README.md#local-cleanup">VS Code cleanup</a> ·
  <a href="#selective-orbit-cache-cleanup-on-linux">Orbit caches</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="#inspect-storage">Diagnostics</a> ·
  <a href="#search-cleanup-history">History</a> ·
  <a href="#limit-a-scan-to-selected-clients">Select agents</a> ·
  <a href="#use">Use</a> ·
  <a href="#archive-generated-agent-runs">NAS archiving</a> ·
  <a href="#what-it-finds">What it finds</a> ·
  <a href="#safety">Safety</a> ·
  <a href="#faq">FAQ</a>
</p>

---

**VS Code on Linux, macOS and Windows** supports [confirmed local cleanup](vscode/README.md#local-cleanup). Send eligible folders and ignored artifacts to Trash or the Recycle Bin. Removing a merged Git worktree is permanent, requires separate confirmation and keeps the branch.

**The CLI and skill** also review merged branches, caches and logs, and can archive completed runs to a NAS. They run on macOS, Linux, WSL and native Windows (experimental). Install `/cleanup` for Claude Code, Codex, Cursor, Gemini CLI, OpenCode or GitHub Copilot.

**New in 1.4.2** — VS Code protects documents inside ignored artifact folders and withholds cleanup suggestions when scan filters hide plans. The CLI checks the exact commit before deleting a local branch and reports partially completed cleanup. [Release notes and downloads](https://github.com/akira69/agent-custodian/releases/tag/v1.4.2).

This independent project builds on [luchasarie/agent-cleanup](https://github.com/luchasarie/agent-cleanup) and [the previous development fork](https://github.com/akira69/agent-cleanup/tree/main). The original [MIT notice](LICENSE) and Git history are preserved.

**Upgrading from the fork?** Use this repository for future updates. The skill remains `/cleanup` and the CLI remains `agent_cleanup.py`. Use the same installer destination, review any local changes and run a fresh scan. The two installations share the same skill name and state directory.

Find [Orbit graph caches left by missing checkouts](#selective-orbit-cache-cleanup-on-linux). Preview them on Linux, then open the saved report in VS Code to see which graphs are eligible and why others are held.

[Guided Multica setup](docs/multica-inventory.md#check-the-connection) is available in the CLI and VS Code. Custodian brings local Git, GitHub, worktree and storage findings together in a [combined review](#combined-review). Explore the same charts in the offline CLI report or the [VS Code extension](vscode/README.md#open-a-cleanup-review). Cleanup and recovery stay local to the originating installation. [Inventory reports](#opt-in-inventory-reports) are advisory only. They can be stale or incomplete and never authorize changes. Direct report publication, moving shared runs and restoring another installation’s archives are disabled. The earlier 2.x numbers belong to the original project.

**Ordinary apply can permanently delete files.** Use [quarantine and restore](#quarantine-and-restore) for supported local files and clean linked Git worktrees. [Interactive review](#review-in-a-terminal) previews specific IDs before confirmation.

- **Review one agent at a time.** Use `scan --agent copilot --all` to include protected VS Code worktrees. Repeat `--agent` to combine clients. Omit it for a general cleanup scan.
- **Free space after a merge.** Run `scan` to review worktrees, branches and caches, then `apply` to remove selected items.
- **Keep older runs on a NAS.** Run [`archive`](#archive-generated-agent-runs) to preview completed runs. With `--move`, it copies eligible runs to a mounted volume, verifies them and removes the local copies.

<p align="center">
  <img src="assets/demo.svg" alt="agent-cleanup scan output: merged worktrees, uv cache and stale node_modules marked REMOVE, a dirty worktree and Codex diagnostic logs marked NEEDS-DECISION, 21.4 GB reclaimable" width="820">
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/flow-dark.svg">
    <img src="assets/flow-light.svg" alt="How it works: scan, classify into REMOVE, NEEDS-DECISION, KEEP-ACTIVE or SKIP, confirm once, then apply after re-checking each item" width="820">
  </picture>
</p>

## Install

### VS Code

1. Install [Agent Custodian by Finch13](https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian) or download the VSIX from the [latest release](https://github.com/akira69/agent-custodian/releases/latest).
2. In a trusted local desktop window, open the Command Palette and run **Agent Custodian · Scan Folder**. Scanning is read-only.
3. Expand **Cleanup** to review candidates. Check the full paths before confirming an action. [See the safety checks](vscode/README.md#local-cleanup).

### Python CLI and agent skill

Choose the setup for your operating system.

| Platform | Setup | Command |
|---|---|---|
| macOS | Python 3.9+ and Git | `python3` |
| Linux | Python 3.9+ and Git | `python3` |
| WSL | Python 3.9+ and Git inside the Linux distribution | `python3` |
| [Native Windows](#native-windows-experimental) (experimental) | Tested with CPython 3.13 and Git for Windows | `python` |

The optional [GitHub CLI](https://cli.github.com) lets cleanup check pull request status. Without it, cleanup uses local Git history and content comparisons.

**WSL performance tip.** Use Windows Python and Git for repositories on `C:\`. For Linux Git, keep the checkout and test fixtures in the Linux filesystem, such as `~/src`. Scanning a checkout under `/mnt/c` can trigger a warning about I/O-intensive operations. See [Microsoft’s WSL filesystem guidance](https://learn.microsoft.com/en-us/windows/wsl/filesystems).

Clone the repository for the [standalone CLI](#without-an-agent) or the built-in skill installer.

```sh
git clone https://github.com/akira69/agent-custodian
cd agent-custodian
```

If you already use the [`skills` installer](https://github.com/vercel-labs/skills), you can install directly with `npx skills add akira69/agent-custodian`.

### Choose a client

To install the skill, run **one** command from the trusted checkout. Substitute `python3` for `python` on macOS, Linux and WSL.

| Installation | Command | Destination |
|---|---|---|
| Copilot only | `python scripts/install_shared.py --agent copilot` | `~/.copilot/skills/cleanup` |
| Codex only | `python scripts/install_shared.py --agent codex` | `~/.codex/skills/cleanup` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `python scripts/install_shared.py --agent claude` | `~/.claude/skills/cleanup` |
| [Cursor](https://cursor.com/docs/context/skills) | `python scripts/install_shared.py --agent cursor` | `~/.cursor/skills/cleanup` |
| [Gemini CLI](https://geminicli.com/docs/cli/tutorials/skills-getting-started/) | `python scripts/install_shared.py --agent gemini` | `~/.gemini/skills/cleanup` |
| [OpenCode](https://opencode.ai/docs/skills/) | `python scripts/install_shared.py --agent opencode` | `~/.config/opencode/skills/cleanup` |
| Selected clients | `python scripts/install_shared.py --agent claude --agent codex` | Only the named destinations |
| All six clients | `python scripts/install_shared.py --agent all` | All six destinations, including missing ones |
| Other compatible clients | `python scripts/install_shared.py --agent agents` | `~/.agents/skills/cleanup` |

With no argument, the installer uses existing client homes among the six listed above. If none exists, choose a destination explicitly. It honors `CODEX_HOME`, `COPILOT_HOME`, [`CLAUDE_CONFIG_DIR`](https://code.claude.com/docs/en/env-vars) and `XDG_CONFIG_HOME` for OpenCode. Use absolute paths. Directory presence is only a hint. Select specific clients if old installations left folders behind.

Repeat `--agent` for any subset. The installer also accepts `--agent both` for Codex and Copilot. Some clients discover skills from other clients' folders too. This setting limits where the installer writes. If you already use `~/.agents/skills/cleanup`, use `--agent agents` to maintain that shared copy. The shared folder is separate from the six client destinations.

Run the same command after pulling updates. The installer checks local edits against `.cleanup-install.json` beside the skill. Identical files can be adopted. Extra files stay in place. Back up and reconcile customized files before retrying.

When Codex and Copilot are selected together, Windows gets two copies without requiring symlink permission. On macOS, Linux and WSL a fresh dual installation links Copilot to Codex. Previously managed independent copies stay separate. Updating the target of a shared link affects both clients. Use `python3 scripts/install_shared.py --unlink` to remove only the Copilot link. Open a fresh chat and check for `/cleanup`.

### Native Windows (experimental)

From PowerShell in the cloned repository, adjust the project folder and review the scan before previewing any removals.

```powershell
$scriptPath = ".\skills\cleanup\scripts\agent_cleanup.py"
python $scriptPath scan --root "$HOME\Code" --only git --all
$plan = Read-Host "Plan ID from the reviewed scan"
python $scriptPath apply --plan $plan --recommended --dry-run
```

Close editors and stop builds before applying. Exclusive access probes cannot detect unsaved buffers or prevent later writes. Missing worktrees, junctions and inaccessible targets are retained. Use semicolons between protection paths. The Windows Recycle Bin is outside the scan.

For [reversible cleanup](#quarantine-and-restore), preview an individual file or worktree with the commands below. The final command prepares a separate [purge preview](#retention-and-holds). These previews leave the originals and recovery copies in place.

```powershell
$scriptPath = ".\skills\cleanup\scripts\agent_cleanup.py"
python $scriptPath scan --root "$HOME\Code" --only "git,archives,artifacts" --quarantine --all
$plan = Read-Host "Plan ID from this quarantine scan"
$item = Read-Host "One reviewed item number"
python $scriptPath apply --plan $plan --quarantine --dry-run $item
python $scriptPath history --json
python $scriptPath purge --expired
```

For `archive`, use a dedicated private folder on an existing mapped SMB drive or UNC share. Check its identity and inherited access permissions before using `--move`. Use only disposable generated files. Tar does not preserve Windows ACLs or alternate data streams. The optional Windows integration test uses `AGENT_CLEANUP_TEST_SHARE` to create and remove a unique fixture folder.

### Limit a scan to selected clients

Installation controls which clients can find the skill. **Scan scope is separate.** Without `--agent`, the CLI scans the usual categories and skips missing client folders. Repeat `--agent` to combine clients.

```sh
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent claude --all --min-size 0
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent codex --only git --all
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent claude --agent copilot --only agents --min-size 0 --all
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent all --all
```

Client scans include local Git worktrees, their artifacts and client storage where supported. Codex, Cursor, Conductor and Vibe Kanban use their configured worktree locations. Claude Code uses the repository's `.claude/worktrees` folder. Copilot worktrees require verified VS Code session metadata. Generic VS Code chat storage is included for review only. Gemini and OpenCode cover storage. Worktree location defines scope and does not prove who created a checkout.

`--agent all` selects all eight known scan sources, including the Conductor and Vibe Kanban worktree locations. The separate `--all` flag shows protected and skipped entries. Client scans exclude standalone branches, unknown worktrees, general archives, caches and trash. Omit `--fetch` and `--remote`. Manual pins and other clients' active sessions remain protected. For unverified Copilot CLI worktrees use an unfiltered `scan --repo PATH --only git --all` and review ownership manually.

### Worktrees and session history

[VS Code sessions](https://code.visualstudio.com/docs/agents/run/worktrees) can share a checkout or work in separate Git worktrees. [Copilot CLI](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference) defaults to `<repo>.worktrees/` and supports custom locations. Use `scan --repo /path/to/repo --only git,artifacts --all` to include registered sibling worktrees. Use `--agent-root` for additional checkout roots. A branch name or folder suffix cannot establish who created it. Unverified entries in Copilot containers are skipped. Aliases and overlapping roots count once.

`scan --only agents --all --min-size 0` reports session storage as **SKIP**. It measures files without reading conversations. The scanner checks Code and Code - Insiders under `~/Library/Application Support` on macOS and `$XDG_CONFIG_HOME` (default `~/.config`) on Linux. It looks for `User/workspaceStorage/*/{chatSessions,chatEditingSessions}`, empty-window chats and `User/globalStorage/github.copilot-chat`. These are local implementation details and can vary. The extension directory includes other state, so its size is an upper bound for chat history. Set `AGENT_CLEANUP_VSCODE_USER` to an additional local User directory if needed.

The scanner checks local VS Code and Insiders profiles for `agentSessionData/*/session.db`. It reads selected ownership and archive fields from `session_metadata` in read-only mode. It labels a worktree **VS Code Copilot** when the session's checkout and repository agree with Git registration. Opening a folder in VS Code alone does not establish ownership.

| Platform | Default VS Code data folder |
|---|---|
| macOS | `~/Library/Application Support/Code` |
| Windows | `%APPDATA%\Code` |
| Linux | `$XDG_CONFIG_HOME/Code` or `~/.config/Code` |

Use `scan --only git --all` to see protected worktrees. Active or uncertain session links protect the checkout and its contents. An archived session still requires normal Git checks. Worktrees discovered only through session metadata outside the requested repositories are review-only. These local databases can be missing or inaccessible. Pin any uncertain checkout with `.keep`.

Recent chat files mapped by a local single-folder `workspace.json` protect the checkout during scan, apply and archive moves. If a session database or recent workspace mapping exists but cannot be read, close the writer, check access and rescan. Missing mappings, idle editors, remote sessions, multi-root workspaces and unsaved buffers may be invisible. Set `AGENT_CLEANUP_PROTECT` to absolute paths separated by semicolons on Windows or colons on macOS and Linux. Keep these settings local.

## Use

For a single read-only view of branch history, checkouts, output and duplicate files, start with the [combined review](#combined-review). For the separate generated-run workflow, see [NAS archiving](#archive-generated-agent-runs). The steps below cover ordinary cleanup.

In your agent, type `/cleanup`, or ask something like *"my disk is full, clean up"* or *"delete merged worktrees"*. The agent:

1. Scans. By default it covers the current repo, the agent worktree folders, package caches, agent logs and the trash. For a whole-machine sweep it adds the folders where your projects live.
2. Asks once. REMOVE items are pre-selected. Each NEEDS-DECISION item is listed on its own with what is unique in it. KEEP-ACTIVE and SKIP items are never offered.
3. Applies what you picked. Each item is re-checked first, so anything that changed since the scan is skipped.
4. Reports the space freed and what it left behind, with the reason. For logs that keep growing, it points you at the agent's own retention setting.

### Without an agent

Run these commands from the cloned repository on macOS, Linux or WSL. For PowerShell, see [Native Windows](#native-windows-experimental). Each scan prints a plan ID (`plan_id` in JSON). Every apply requires that ID, including a dry run. Plans expire after 24 hours. Agent Custodian checks the product, format, release, platform and local installation ID. Rescan after an upgrade. Older clients cannot use new plan IDs.

Keep the state directory private and local to one computer. The first scan writes a random ID to `host-id` there. Clients sharing that directory share the same ID. Copying the entire directory also copies the identity. Plan hashes detect changes and do not authenticate the person who created the plan. Only apply a plan you generated and reviewed locally.

```sh
S=skills/cleanup/scripts/agent_cleanup.py
python3 "$S" scan --root "$HOME/code" --only git --all
PLAN=REVIEWED_PLAN_ID                    # replace with the ID from this scan
python3 "$S" apply --plan "$PLAN" --recommended --dry-run
```

To remove only the items you reviewed, replace `--recommended --dry-run` with their IDs, for example `apply --plan "$PLAN" 3 5`. To preview those same IDs first, add `--dry-run`. Deleting remote branches requires `--remote` on both the scan and the apply command.

| Option | Default | |
|---|---|---|
| `--root DIR` | none | Folder of projects to sweep (repeatable) |
| `--only` | all | Any of `git,artifacts,archives,caches,agents,trash` |
| `--stale-days` | 14 | Untouched this long counts as stale |
| `--keep-days` | 30 | Agent logs newer than this are kept |
| `--recent-hours` | 24 | Merged worktrees with any file outside disposable folders like `node_modules` edited this recently are KEEP-ACTIVE, since an agent may still be working in them |
| `--min-size` | 20M | Hide storage items smaller than this |
| `--fetch` | off | `git fetch --prune` each repo first. A failure or timeout emits an incomplete-scan warning on stderr and a SKIP row in the plan. Git and artifact scans continue for successful repositories |
| `--remote` | off | Also offer deleting merged branches on `origin` |
| `--base` | per repo | Base branch (default: `origin/HEAD`, then `main`/`master`) |
| `--agent-root DIR` | | Another folder where an agent keeps worktrees (also `AGENT_CLEANUP_WORKTREE_ROOTS`) |
| `--agent NAME` | unrestricted | Repeat for codex, copilot, claude, cursor, conductor, vibe-kanban, gemini or opencode. Use `all` for all eight. |
| `--json` | | Print the plan as JSON |

### Find disk space on macOS and Linux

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

### Selective Orbit cache cleanup on Linux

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

### Combined review

From a trusted checkout use Python 3.9+ and Git. The [skill installer](#choose-a-client) includes all providers and offline dashboard files. An installed skill works from outside this repository. Keep its entire `scripts` directory together.

**1. Choose the scope.** Create a private local folder outside Git and the scan roots, for example `$HOME/.config/agent-custodian` (mode 0700). Save a user-owned `review.json` there (0600). Start small. Substitute absolute, canonical paths you own for the examples below. Omit unused fields.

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

**2. Scan and open the file.** Run from outside the folders under review. With the shared installation, use the following commands. For a checkout, set CLI to its absolute `skills/cleanup/scripts/agent_cleanup.py` path instead.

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

**3. Review one action at a time.** Expand a finding and select it for preview or select eligible matches of one action. Bulk selection includes later pages of the current filter and excludes deferrals. Selections persist across filters until cleared or the page reloads. Verify IDs and flags against your local scan. The dashboard supplies preview text only. Run a chosen preview in a trusted shell with CLI and PROFILE set as above. For example, to inspect a suggested project instruction change, substitute its exact finding ID.

```sh
python3 -B "$CLI" queue preview --profile "$PROFILE" --action update-agents --id FINDING_ID
```

Inspect the exact items, diff, recovery path and estimated impact. For a personal task eligible for owner completion, `queue complete --profile "$PROFILE" --id FINDING_ID` records confirmed delivery against current evidence. To defer an unchanged finding use `queue defer --profile "$PROFILE" --id FINDING_ID --days 7`. Use the same flags as the scan, including `--multica-live` for live worker evidence. Rescan after either. Neither grants permission to act.

Only after explicit approval of the reviewed action, run `queue apply` with the same profile, flags, action and ordered IDs (repeat `--id`), plus `--approve DIGEST` from that local preview. Approval expires after 15 minutes. The queue rechecks the full selection before the first action and the remaining items before each later action. A retirement must retain a verified independent copy outside the entire selection. Changed or missing evidence invalidates the approval even if the evidence later changes back. A mismatch in command flags or ID order leaves the original approval unused. After invalidation, interruption or partial failure, inspect the receipt and rescan before requesting a fresh preview and approval. Never automatically retry. Live validation is read-only. Test mutations only on disposable fixtures.

**4. Recover or hand off.** Rescan for independent `restore-local`, `restore-remote`, `restore-worktree`, `restore-output` and `restore-archive` offers. Preview and approve each separately. Branch removals retain a verified local `refs/agent-cleanup/rescue/` ref. Checkout quarantine leaves its branch in place. Preserve receipts and quarantine copies. For an instruction edit, verify the original length and remove only the appended block and its separator. Record unfinished work, owner, branch, base, worktree, output and rebuild steps. Keep `.active` while writing and `.keep` for retained work. Mark only delivered disposable runs `.archive-ready` once writers have stopped.

#### Optional queue archive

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

Use a strong random 32–4096 character printable ASCII passphrase, trusted `/usr/bin/gpg` and a working GnuPG agent. Protect the key separately. Allow about three times the logical package size for local staging. The queue retains the two newest eligible runs per effort and at least seven days. `archive` encrypts locally, copies and verifies by restoring. It keeps the original. `restore-archive` writes a fresh payload under the profile's private state. `retire` needs separate approval, fresh verification and a matching independent run or actual rebuild in the configured roots. Keep receipts, keys and independent recovery data. Investigate incomplete uploads or changed mount identity before continuing.

#### Optional exact cache review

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

#### Receipts and interruptions

Every attempted batch has a private version 1 receipt. Its ID is the preview digest. A fresh scan shows receipt IDs, restore instructions and volume measurements even after a source disappears. The signed free-space delta includes other writers. Archive, restore and same-volume quarantine earn zero reclaimed bytes. A successful removal reports `null` when attribution is unknown. Staging measures logical payload bytes written during provider execution, excluding queue metadata and the earlier read-only discovery passes. An interrupted stage leaves its total unknown. The receipt preserves the bytes from completed stages in `staging_completed_bytes`. Quarantine records the local recovery ID and file inventory before copying, including when a later interruption leaves the outcome uncertain. Unknown physical sharing contributes no eligible bytes.

Read the full private receipt with `queue receipt --profile "$PROFILE" --receipt DIGEST`. Add `--redacted` to export anonymous outcome and byte counters. Keep full receipts, profiles and snapshots private.

Before each provider operation the queue saves a durable intent with the member marked `uncertain`. After a crash or partial failure, inspect the exact sources, destinations, retained copies and provider receipts for every member. Preserve all uncertain data. Only after resolving the interruption, record your inspection with `queue reconcile --profile "$PROFILE" --receipt DIGEST --inspected`. This keeps the original history and changes no reviewed files. Run a fresh scan before a new preview. No approval can be replayed.

Multica is optional. After `multica login`, run `python3 -B "$S" queue multica-setup` or choose **Agent Custodian · Connect Multica** in VS Code. [Save and verify a private profile](docs/multica-inventory.md#check-the-connection) before reviewing local Linux worker folders. The runtime owner can [confirm reviewed agent replies and recovery evidence](docs/multica-inventory.md#verify-agent-replies-with-the-runtime-owner).

For nominated Multica checkouts, use the [worker owner release workflow](docs/multica-inventory.md#request-and-verify-a-worker-owner-release) to request and verify a signed 15-minute handoff. The CLI and dashboard show its state at scan time. A handoff cannot stop scheduler activity or authorize removal. The worker actions `archive-checkout`, `restore-checkout` and `retire-checkout` stay unavailable. Completion flags and archive evidence cannot release a managed root. Runnable package retirement also stays held without a compatible trusted verifier.

#### Verify a previous checkout upload

On Linux, use an existing signed checkout receipt under `checkout_archives/ID.json` in this profile's private queue directory. Use the 32-character lowercase hexadecimal archive ID from the receipt. Worker uploads remain disabled in the queue. Generated-run receipts and standalone bundles are unsupported.

```sh
python3 -B "$S" queue checkout-check --profile "$PROFILE" --archive-id "$ID" --verify-in-scratch
python3 -B "$S" queue scan --profile "$PROFILE" --multica-live --github --details "$ROW"
```

The first command needs the private local key, the same trusted NAS mount and destination, GnuPG, Git and room for a private scratch restore. The transport requires a writable private destination. Verification reads the encrypted parts without writing to the NAS. It compares the complete restored file inventory, refs, index and objects offline. The temporary restore is removed on normal exit. The signed result stays beside the manifest as `ID.verified.json`. After interruption, preserve any remaining scratch data for inspection. A pending or failed result gives no verification credit.

For the second command, use the checkout row ID from a live scan. Allowlist the repository in `github_repositories` for current GitHub coverage. Without that access, remote coverage stays unverified. Ranked details in the terminal, offline HTML and VS Code distinguish local Git, the last verified restore, the current default branch and checkpoints. Scans read the signed result and compare the exact checkout inventory, project and run IDs, Git evidence and archive part identities. Missing or stale proof stays unverified. Scans never restore a checkout. A verified restore cannot establish a merge or release a worker. Persistent restore, upload and retirement each require separate authorization.

#### Check capacity before dispatch

Run `python3 -B "$S" queue capacity --profile "$PROFILE" --request "$REQUEST" --json`. This reads the profile, request and [enrolled worker volumes](docs/multica-inventory.md#worker-volumes-in-the-private-queue-profile). It writes only to standard output. Replace `--json` with `--html` for the offline dashboard on standard output. Keep either snapshot private. The command creates no queue state, makes no scheduler calls and never dispatches, reserves space or approves cleanup.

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

#### Optional daily scan

To opt in manually, add one entry like this to your own crontab after testing the same local profile and paths. Match your usual PATH and state directory. Omit GitHub flags and NAS configuration for a local-only job.

```cron
15 7 * * * umask 077 && /usr/bin/python3 -B "$HOME/.agents/skills/cleanup/scripts/agent_cleanup.py" queue scan --profile "$HOME/.config/agent-custodian/review.json" >"$HOME/.config/agent-custodian/daily.log" 2>&1
```

Check the private log and current JSON after the first run. A daily scan updates the comparison baseline. Run an interactive scan with a fresh HTML filename for a new dashboard. Remove just this entry to stop. Never schedule completion, previews or actions.

### Review in a terminal

Run `python3 "$S" review --plan "$PLAN"` or `python $scriptPath review --plan $plan` in PowerShell. The scan determines the action. Start with `scan --quarantine` for verified recovery copies. **An ordinary scan offers permanent deletion.**

Nothing starts selected. The picker groups rows by project, agent and kind. It lists protected items separately with their reasons.

- Use `filter TEXT` to narrow the list and `filter` to clear it. Use `sort size` for largest first and `sort group` to return to groups.
- Type `diagnose` for a separate read-only report on the scan's absolute roots and repositories. For relative roots, run `diagnose --root DIR` separately. Diagnostic rows have no cleanup IDs.
- Enter visible IDs together, such as `12 3`. Sorting and filtering preserve original IDs. Duplicate IDs count once. Check the exact targets and dry run. Logical size can exceed actual savings. A local quarantine can use additional space.
- Press Enter to cancel. To proceed, type exactly `QUARANTINE` or `DELETE` as prompted. Review rechecks the plan and targets before acting. It never enables force or remote deletion.

Review requires a terminal for both input and output. Use `scan --json` and `apply --dry-run` for scripts.

### Inspect storage

Use `diagnose` for an inventory without an apply plan. Choose one or more directories explicitly. Use `python` on Windows.

```sh
S=skills/cleanup/scripts/agent_cleanup.py
python3 "$S" diagnose --root "$HOME/code" --root "$HOME/.codex" --min-size 100M
python3 "$S" diagnose --root "$HOME/code" --agent codex --agent claude --json
```

Rows separate worktrees, build outputs, dependencies, client storage and database files, including SQLite write-ahead logs and sidecars. Directories under `agent-runs/<effort>/<run>` have their own protected rows. Only the archive command checks transfer eligibility.

The report uses file metadata for database sizes. It checks selected VS Code session metadata for ownership without reading conversations. Busy or inaccessible session databases can make the protection check incomplete. An incomplete size is a lower bound. A stale dependency label indicates age alone.

The JSON field `logical_bytes` sums visible file sizes after filtering. Nested groups and overlapping roots count once. Git internals, linked children and the cleanup state directory are excluded. Codex checkpoint refs under `refs/codex/turn-diffs/checkpoints/` may share objects, so their reclaimable bytes are unknown. Partial clones can omit commit dates to avoid downloading objects. No row supplies an apply ID. Use a fresh `scan` to assess removal.

### Manual JSON reports

```sh
python3 -B "$S" report --json
python3 -B "$S" report --root "$HOME/projects" --output "$HOME/private-reports/week-01.json"
```

Add `--scoped` to either command for a versioned `scope` field and JSON `null` for unavailable measurements. The default ten-field format uses zero for both unavailable and measured zero.

- `diagnostics-v1` sums selected diagnostic groups after filtering. Zero includes a successfully measured empty folder. Partial totals cover only observed data.
- `recovery-only-v1` means no roots were requested. `excluded-v1` means no groups qualified, for example a requested `.git` directory. `unavailable-v1` means an incomplete scan yielded no usable size. All three return null for both byte counts.
- Checkpoints are null without a successful checkpoint query. Both share counts are null without a requested check. Recovery reminders remain machine-wide.

Without roots you get local recovery reminders only. Repeat `--root` to measure directories and `--agent` to filter diagnostics as in `diagnose`. Recovery counts always cover the local history. The summary omits names, paths, conversation text and archive contents. Keep roots separate from archives. Use `diagnose` directly for item paths.

- `logical_bytes` includes `protected_bytes`. Checkpoint counts imply no space savings. Treat all totals as partial when `incomplete` is true, even on exit code zero.
- `holds` and `expired_candidates` use local metadata and effective retention dates. Review with `history` and `purge --expired` before deciding anything. No payload verification or purge runs during reporting. `failed_restores` counts unresolved needs-review records with a restore destination. Failures that left no such record are invisible.
- Optional repeated `--share DIR` checks an already mounted archive folder using volume metadata only. `offline_shares` includes missing, inaccessible and unverified mounts. Zero `shares_checked` means unknown availability. A reachable volume does not establish NAS identity. No share is inferred from history.
- Use a new filename in an existing private local directory supporting hard links. Publication is atomic and refuses existing names. Files use mode 0600 on Unix. On Windows use a user-only NTFS directory and verify inherited permissions. Review and remove old reports manually.

#### Optional weekly examples

Nothing enrolls automatically. Only enroll manually after testing the command with disposable paths. Run as yourself without elevated privileges. Keep output outside scanned roots and synced folders. Substitute absolute paths for Python, the installed script, a local root and a private report directory.

**Windows Task Scheduler.** In Create Basic Task choose “Custodian weekly”, weekly Monday at 09:00, only when logged on. Choose Start a program with `powershell.exe` and these arguments. Remove it by disabling and deleting that task in Task Scheduler Library.

```powershell
-NoProfile -Command "& 'C:\Python313\python.exe' -B 'C:\Tools\agent_cleanup.py' report --root 'C:\Projects' --output ('C:\PrivateReports\' + (Get-Date -Format yyyyMMdd-HHmmss) + '.json')"
```

**macOS and Linux.** Save this example as a private user-owned script named `weekly.sh`. Test with `/bin/sh /absolute/path/weekly.sh`. Adjust the paths before use.

```sh
exec /absolute/path/python3 -B /absolute/path/agent_cleanup.py report \
  --root "$HOME/projects" --output "$HOME/private-reports/$(date +%Y%m%d-%H%M%S).json"
```

On macOS save the following as `~/Library/LaunchAgents/local.custodian.weekly.plist`. Manually load with `launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.custodian.weekly.plist"`. To remove, run `launchctl bootout "gui/$(id -u)/local.custodian.weekly"` and delete the plist and script.

```xml
<plist version="1.0"><dict>
  <key>Label</key><string>local.custodian.weekly</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>/absolute/path/weekly.sh</string></array>
  <key>StartCalendarInterval</key><dict>
    <key>Weekday</key><integer>1</integer>
    <key>Hour</key><integer>9</integer><key>Minute</key><integer>0</integer>
  </dict>
</dict></plist>
```

On Linux save these two files under `~/.config/systemd/user/`. Run `systemctl --user daemon-reload` then manually enroll with `systemctl --user enable --now custodian.timer`. Remove with `systemctl --user disable --now custodian.timer`, delete both files and the script, then repeat the daemon reload.

```ini
# custodian.service
[Service]
Type=oneshot
ExecStart=/bin/sh /absolute/path/weekly.sh
```

```ini
# custodian.timer
[Timer]
OnCalendar=Mon *-*-* 09:00:00
[Install]
WantedBy=timers.target
```

### Quarantine and restore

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

#### Recover a Git worktree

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

### Retention and holds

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

### Search cleanup history

```sh
S=skills/cleanup/scripts/agent_cleanup.py
python3 "$S" history --query my-project --kind worktree
python3 "$S" history --agent copilot --since 2026-01-01 --until 2026-01-31 --json
python3 "$S" history --id RECORD_ID
python3 "$S" history --claims
```

History reads local action summaries and versioned recovery manifests. It shows applied and unsuccessful attempts, including older logs. A history entry alone cannot restore a deleted file. Events appear newest first. Timestamps without an offset are treated as UTC. Filters use inclusive calendar dates as recorded. Agent filtering only finds labeled rows. Damaged records appear as `unavailable` in unfiltered results.

During apply, a claim reserves the target against another client using the same local state. Parent and child paths conflict. An interrupted process can leave a claim behind. Inspect `history --claims`, check for active clients and reconcile the filesystem with the log before retiring an abandoned claim. Use `history --claims --json` for machine-readable output. The listing includes regular and queue claims, registration locks and their exact paths. New queue claim names identify the operation. Claim listings reject history filters. Claims never expire automatically. Keep history private because paths can reveal project names.

## Offline Multica inventory

The [Multica preview](docs/multica-inventory.md) checks disposable workspace roots against a supplied offline task snapshot. It produces an advisory report without connecting to Multica. Selecting a root for inventory does not enroll it for cleanup protection.

## Opt-in inventory reports

Use a dedicated, trusted private directory. Keep the configuration on each computer in
`$XDG_STATE_HOME/agent-cleanup/inventory.json` (default `~/.local/state/agent-cleanup/inventory.json`).
For reports only, map a project alias to run aliases and canonical absolute local directories.

```json
{"studio":{"runs":{"batch":"/example/agent-runs/build/001"}}}
```

```sh
python3 skills/cleanup/scripts/agent_cleanup.py inventory export --project studio
python3 skills/cleanup/scripts/agent_cleanup.py inventory list --from DIR
```

Choose non-sensitive aliases of up to 32 lowercase ASCII letters, digits or underscores, starting
with a letter. Use only private local run directories. Export prints one JSON report on stdout
and a warning on stderr. It may initialize a random local installation ID. The old `--to`
option is rejected before destination access. No automatic publication, refresh or withdrawal
occurs. Keep any saved output private. Installation IDs can link reports over time.

To compare observations, supply a private local directory containing copies named
`PROJECT-HOST.json` using the exact project and host from each report. Listing reads only
the supplied reports. It accepts original schema 1 and schema 1 with the exact advisory
fields. Strict older readers will reject the new fields. List output is now an object with
a `reports` array and the same warning fields, including when the directory is empty.
Malformed, mismatched, future or older-than-15-minute reports fail validation.

**Advisory only.** Reports may be stale or incomplete. They cannot prove freshness,
absence or ownership and cannot authorize any action. Even identical reports are unsigned.
Both commands emit `advisory: true`, `authorizes_changes: false` and a `warning`.
Each report includes Unix time, aliases, regular file counts, logical bytes including
markers and holds. Ineligible or busy runs report a hold and zero totals.

### Shared runs

Keep an empty `.shared` marker on every shared copy before marking it ready.
Shared moves are disabled. Legacy policy fields beyond `runs` keep the configured
runs blocked even if a marker disappears. Preserve those protections. Ordinary unmarked
local runs remain eligible for the normal local checks. A shared marker or configured
shared run also blocks moves and restores beneath it. Use distinct run names.
The guard compares names case-insensitively and treats equivalent Unicode spellings
as equal. It refuses the same shared name even under another parent. Use canonical
local paths without links, trailing dots or spaces in any component.

A different name can still be a link to a protected run. For legacy shared policies,
the guard checks the final entry without following links. It accepts only entries
directly beside the local source or restore target, or beside the state directory
when its parent is on one of those paths. It refuses links, Windows reparse points,
ambiguous identities and locations outside these checked directories. This may
block unrelated operations when a shared policy points elsewhere. The guard never
searches other directories to resolve an alias or consults the policy's archive
destination. These checks cannot prevent changes racing a filesystem operation.

On Windows a missing shared name can become an 8.3 alias when a restore creates a
directory. Preview and apply both refuse ambiguous names before writing. When the
missing name is beside a component of the restore path, that component must start
with a different ASCII letter, ignoring case. Both names must otherwise contain only
ASCII letters or digits, with a tilde also allowed in the policy name. This conservative
rule can block unrelated names. The guard does not predict a numeric suffix or create
a directory to discover its alias. On POSIX the guard refuses the operation if either
the directory-only or no-follow open flag is unavailable.

Never clear a hold or abandoned claim based on a report or elapsed time.

## Maintain large files and development caches

The [storage CLI guide](docs/storage-maintenance.md) covers resumable single-file archives, optional NAS-side verification, offline QCOW2 compaction, interrupted installation recovery and Unreal cache cleanup. Use `storage --help` for the available operations. Disk replacement and cache removal require their own reviewed approvals. Ordinary scans continue to protect virtual machines.

## Archive generated agent runs

Give each development effort its own directory under an ignored output path. Point `--runs` at the **effort directory**. Each immediate subdirectory represents one run.

```text
outputs/agent-runs/review/
├── 2026-04-01-a/    # .archive-ready, builds/, logs/, traces/
├── 2026-04-09-b/    # .keep
└── 2026-04-10-c/    # .active
```

### Set up an agent

Add a rule like this to the project's agent instructions and specify the approved archive location. Installing the skill alone schedules no transfers.

> Write generated files to a unique run folder and create `.active` before writing. After all writers close, remove `.active` and create an empty `.archive-ready` file at the run root. Pin dependencies with `.keep`. At task wrap-up, preview completed runs for this effort. Move them only when the project authorizes archiving to the mounted destination.

Keep source, credentials and unique deliverables outside these folders. The command excludes runs with tracked files, nested repositories, app bundles, Photos libraries, hard-linked files or symlinks. It also protects sibling runs targeted by detected symlinks. Use `.keep` for dependencies outside the scan. Use a platform-specific backup tool for files requiring macOS extended attributes or ACLs.

### Preview and move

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

### Restore a run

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

## What it finds

Each row shows the size of that item on its own. The total counts overlapping paths once. For example, if a 1 GB worktree contains 300 MB of recommended dependencies, removing the whole worktree adds about 700 MB to the recommended cleanup. The review heading shows that additional space. Actual disk savings can vary with shared storage and cache pruning.

| Kind | What | Class |
|---|---|---|
| `worktree` | Worktrees whose branch was merged (by PR, or because merging it changes nothing on the base branch, which catches squash and rebase merges) | REMOVE |
| `worktree` | Missing worktrees on an available drive on macOS, Linux or WSL. Cleanup removes the registration and evaluates the branch separately. Windows retains missing worktrees. | REMOVE / SKIP |
| `worktree` | Worktrees with uncommitted files, ignored files that aren't build output (`.env`, local data), unmerged commits, or a closed PR | NEEDS-DECISION |
| `branch` | Local branches with no worktree, classified the same way | REMOVE / NEEDS-DECISION |
| `remote-branch` | `origin` branches whose local copy is merged and whose remote tip is merged too (only with `--remote`) | REMOVE |
| `orphan-worktree` | Folders whose `.git` file points at a repository that no longer exists | NEEDS-DECISION |
| `artifacts` | `node_modules`, `.next`, `.nuxt`, `.turbo`, `target`, `.gradle`, `.pytest_cache`, `playwright-report`, … in projects with no file touched for `--stale-days` and no process running inside. Inside a git repo, only directories git ignores and tracks nothing in. | REMOVE |
| `build-output` | `dist`, `build`, `out`, `coverage`, `.venv`, `venv` in the same projects. They may hold a release, an export or hand-installed packages. | NEEDS-DECISION |
| `archive` / `backup` | `.zip`, `.tar.gz`, `.dump`, `.sql`, `.bak` files and `*.bak-*`, `*-backup(s)`, `*.old` folders untouched for `--stale-days` and not tracked by git | NEEDS-DECISION |
| `cache` | npm, pnpm, yarn, bun, pip, uv, Go build, Homebrew, Xcode DerivedData, Docker build cache. Cleared with the tool's own command where it has one. | REMOVE |
| `session-storage` | Chat history and session storage | SKIP |
| `agent-data` | Other agent logs and checkpoints older than `--keep-days` | NEEDS-DECISION |
| `trash` | The desktop trash | NEEDS-DECISION |

Left alone: open PRs, anything touched in the last `--stale-days`, branches created recently but not yet committed to, the main checkout and base branch, long-lived branches (`develop`, `staging`, `release/*`, …), branches that track a live remote branch, locked worktrees, worktrees mid-rebase, worktrees a running process is inside (so an agent mid-task keeps its checkout), and worktrees on a drive that isn't mounted.

### Agent folders it knows

| Agent | Worktrees | Logs and state | Built-in retention |
|---|---|---|---|
| Claude Code | `<repo>/.claude/worktrees/` (via `git worktree list`) | `~/.claude/projects`, `file-history`, `debug`, `shell-snapshots`, `paste-cache` | `cleanupPeriodDays` (default 30) |
| VS Code / Copilot | Git registration and local Copilot worktree metadata | VS Code User storage, agentSessionData and `$COPILOT_HOME` (default `~/.copilot`) session-state, session-store.db and logs | review only |
| Codex | `$CODEX_HOME/worktrees` | `$CODEX_HOME/sessions`, `archived_sessions`, `log` | none |
| Gemini CLI | | `~/.gemini/tmp` | `general.sessionRetention` (default 30d) |
| OpenCode | | `~/.local/share/opencode/snapshot`, `log` | none; `"snapshot": false` turns snapshots off |
| Cursor | `~/.cursor/worktrees`¹ | | `cursor.worktreeMaxCount` |
| Conductor | `~/conductor/workspaces`¹ | | |
| Vibe Kanban | `/var/tmp/vibe-kanban/worktrees` on Linux when both directories pass the ownership checks below | | cleans orphans on startup |

¹ These paths are conventions. A missing folder is skipped. If your agent keeps worktrees somewhere else, pass `--agent-root` or [open an issue](https://github.com/akira69/agent-custodian/issues).

Worktrees in any other folder are found through their repository. A scan with `--root` covers every repo under it, and every repo lists all of its worktrees, wherever they live.

## Safety

These rules cover `scan` and `apply`. The [archive workflow](#archive-generated-agent-runs) records a separate receipt for each transfer.

Run cleanup from a trusted environment. It searches absolute directories on `PATH` for known tools and passes their absolute paths to subprocesses. Empty, relative and working-directory entries are excluded. This applies to Git and archive checks as well as cache commands. Keep the remaining directories and repositories trusted. If Git or `lsof` cannot be found, fix `PATH` before retrying.

The built-in Vibe Kanban location is a shared Linux path. Cleanup only discovers it automatically if `vibe-kanban` and `worktrees` are real directories owned by the current user and neither permits group or public writes. It checks them again before applying a plan to paths there.

- **`scan` doesn't change your files.** It runs git with optional locks off, so it doesn't refresh the index. The merge check may leave a few loose objects that `git gc` removes later. `--fetch` updates remote-tracking refs.
- **Deletion takes a pick.** `apply --recommended` takes REMOVE items only. NEEDS-DECISION items need their id. KEEP-ACTIVE and SKIP items are refused even by id. Remote branches need `--remote` on both scan and apply.
- **Re-checked before acting.** Each selected item gets a fresh check before execution. The scanner hashes changed Git files, unique ignored content, release outputs, old archives, backups, selected logs and trash contents. A large trash folder can take time to read. Use `--only` to narrow the scan. Incomplete inventories cannot authorize removal. Artifact sizes are estimates based on file lengths. Regenerable directories receive age and ownership checks.
- **git does the removal.** `git worktree remove` without `--force`, so git itself refuses a worktree that has changes. `--force` exists for when you've decided to throw those changes away.
- **Nothing unmerged is orphaned.** A branch with unmerged work is kept when its worktree goes. A detached worktree's commits, and a deleted branch's commits that no remote has, are saved under `refs/agent-cleanup/` first. An existing rescue ref can be reused only for the same full commit ID. A conflicting pin stops removal. The CLI checks for other checkouts and pending Git operations, then asks Git to delete the local branch only if its tip still equals the reviewed commit. A remote branch is deleted with a lease, so the push fails if anyone pushed to it after the scan.
- **Unknown means hands off.** If running processes can't be listed, every worktree counts as in use. If `git status` fails, the worktree is skipped.
- **Partial results.** If a worktree is removed but its branch stays, or a batch stops after removing some targets, `apply` exits with status 1 and records a `partial` result. Inspect `history --json` and the remaining paths before rescanning. Docker space totals use the amount reported by the prune command. Unrecognized amounts are marked unknown and excluded.
- **Logged.** Ordinary apply opens `history.jsonl` in local state before changing files. It requires a regular file with a single link. On POSIX it must belong to the current user with no group or other access. For older logs, verify ownership and contents before restricting permissions to 0600. On Windows use a private NTFS state directory. The log must inherit permissions without explicit rules or named streams. Dry runs leave the log alone. If recording an outcome fails, apply stops with a nonzero status. Check the printed outcome and actual files before retrying because completed changes remain in effect. Quarantine and restore use per-path recovery manifests.

Use `apply --plan PLAN_ID --dry-run` with the same flags and IDs to preview cleanup commands. A preview cannot guarantee that a later operation will succeed.

## FAQ

### How do I delete git worktrees after their branch is merged?

Run `/cleanup` in your agent, or run the script by hand with `python3 ~/.claude/skills/cleanup/scripts/agent_cleanup.py scan --only git` (adjust the path to wherever you installed the skill; see [Without an agent](#without-an-agent)). A worktree counts as merged when its PR was merged on GitHub or when merging its branch would change nothing on the base branch, so squash and rebase merges are caught too. `apply` then runs `git worktree remove` for the ids you pick and keeps any branch that still has unmerged work.

### How do I free up disk space used by Claude Code?

Claude Code keeps task worktrees in `<repo>/.claude/worktrees/` and logs in `~/.claude/projects`, `file-history`, `debug`, `shell-snapshots` and `paste-cache`. Agent Custodian offers merged worktrees for removal and logs older than `--keep-days` (30 by default) for a decision. Project transcripts and memory are review-only. To stop logs piling up again, lower `cleanupPeriodDays` in Claude Code's settings.

### Where do Codex, Cursor and other agents keep their worktrees?

See [Agent folders it knows](#agent-folders-it-knows). Codex uses `$CODEX_HOME/worktrees` and keeps sessions under `$CODEX_HOME/sessions` with no built-in retention, so they grow until something deletes them. Cursor appears to use `~/.cursor/worktrees`, though its docs don't say so; the folder is skipped if it doesn't exist. Worktrees anywhere else are still found through their repository.

### Will it delete `node_modules` in a project I'm working on?

No. Build artifacts are only offered in projects where no file was touched for `--stale-days` (14 by default) and no process is running inside. In a git repo, only folders git ignores and tracks nothing in qualify. They come back with the next install or build.

### Is it safe to run?

`scan` doesn't change your files; with `--fetch` it updates remote-tracking refs. `apply` acts on the ids you pick, re-checks each one first, and skips anything that changed since the scan. Worktrees are removed by git without `--force`, unmerged commits are kept, and every action is logged. See [Safety](#safety).

### Can I use it without an AI agent?

Yes. Keep the entire `skills/cleanup/scripts` directory together. The CLI uses Python 3.9+ and Git. Archive moves also require `lsof` outside native Windows. See [Without an agent](#without-an-agent).

### Does it delete branches on GitHub?

The combined queue requires `--github --remote` throughout and separate preview approval, including for remote-only branches. The standalone cleanup command deletes remote branches only when you pass `--remote` to both `scan` and `apply`, and only branches whose local copy and remote tip are both merged. The push uses a lease, so it fails if anyone pushed to the branch after the scan.

## Development

Run the checks locally from the repository root. Use `python` on Windows. Ruff is a development dependency only.

```sh
ruff check --config skills/ruff.toml skills scripts
python3 -m unittest discover -s tests -v
```

To inspect the two line-specific security exceptions, add `--ignore-noqa --select S` to the Ruff command. They cover the checked Vibe Kanban path and the validated subprocess call.

Tests create disposable Git repositories and VS Code metadata databases. Platform-specific tests skip where unavailable. The [optional workflow](.github/workflows/test.yml) defines Ubuntu, macOS and Windows jobs. Its macOS jobs also mount a temporary disk image to exercise archive moves. Runs containing Mac resource forks are retained. Use a metadata-preserving backup for other extended attributes or ACLs.

PRs that add an agent's worktree or log location are welcome. Please include a link to where the agent documents it.

## License

[MIT](LICENSE)
