# Agent Custodian for VS Code

[All guides](README.md) · [Visual walkthrough](visual-guide.md) · [Marketplace](https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian)

Find what takes up space in local projects and agent folders. Compare scans, preview cleanup candidates and check recovery files before deciding what to do.

## Document protection

- Artifact cleanup protects hidden files and common documents inside ignored subfolders. For example, a PDF inside `local_artifacts/output` keeps the whole output folder out of Trash.
- When scan filters hide a plan or spec, the document check withholds finished-plan and leftover suggestions. Clear the filters, rescan and run the check again.

## Local cleanup on Linux, macOS and Windows

Run **Scan Folder** in a trusted desktop window, then expand **Cleanup**. Scans are read-only. On Linux, macOS and Windows, each cleanup action asks you to confirm the full paths.

- Send eligible build, dependency and cache folders or Git-ignored artifacts to **Trash** on Linux and macOS or the **Recycle Bin** on Windows.
- **Removing a merged Git worktree is permanent.** It requires separate confirmation and keeps the branch.

See [local cleanup](#local-cleanup) for path restrictions and the checks that run before each action.

## Review Orbit caches

When a checkout is gone, Orbit may still have a generated graph for it. [Download the Agent Custodian CLI](https://github.com/akira69/agent-custodian/releases/latest) and run this from the extracted folder on the Linux host with Orbit installed. Replace the example parent and protected project with your own.

```sh
umask 077
report=$(mktemp "$HOME/orbit-review.XXXXXXXX.json")
python3 -B skills/cleanup/scripts/agent_cleanup.py queue orbit --root "$HOME/projects" --exclude current-project --json > "$report"
printf '%s\n' "$report"
```

Open the saved preview in a trusted local desktop window and run **Agent Custodian · Show Cleanup Review**. The tables show the checkout and graph paths, graph IDs, eligible bytes and reasons for holds. Editing or closing the file closes the review.

Keep the JSON private. It can contain an approval code. The view is read-only. Use the [Linux CLI](space.md#selective-orbit-cache-cleanup-on-linux) for a fresh preview, selection and approval. For reports over 8 MiB, narrow the scope with `--only ID`.

## Connect Multica

This optional command needs Python 3.9+ (`python3` or Windows `python.exe`) and the Multica CLI on the desktop PATH. Run `multica login` in a terminal. Restart VS Code after installing the tools.

1. In a trusted local desktop window, open the Command Palette and choose **Agent Custodian · Connect Multica**.
2. Verify your account, choose a workspace and select an online runtime you own. On its Linux host, add local worker folders for a live checkout review. Skip folders to check the connection only.
3. Choose a new private JSON file outside your projects. Review the account, workspace, runtime and folders, then select **Save Profile**. You can cancel before saving. Custodian saves IDs and folder identities without credentials and leaves Multica defaults unchanged.

Use the [CLI connection check](multica-inventory.md#check-the-connection) with the saved profile. Run the live scan on the Linux worker and open its private JSON report below. Connecting does not start a scan or approve cleanup.

## Open a cleanup review

1. Save the JSON output of the CLI’s `queue space --json` or `queue scan --json --profile PRIVATE_JSON` in a private location. Keep the report local because it can include file paths and branch names.
2. Open the JSON file in a trusted local desktop window. Use **Agent Custodian · Show Cleanup Review** from the Command Palette.
3. Select a chart segment or its label to filter findings. Editing or closing the source document closes the snapshot. The view keeps your existing folder scan intact.

The viewer accepts queue snapshots up to 8 MiB. For larger scans, open the CLI's `--html` output in a browser. The extension uses the bundled dashboard assets and never runs commands from a report. Use the CLI for fresh previews and approvals. **Show Report** remains available for the smaller summary format.

For [capacity before dispatch](queue.md#check-capacity-before-dispatch), open the private output of `queue capacity --profile PRIVATE_JSON --request REQUEST_JSON --json` with the same command. The dashboard shows the limiting measured volume, per-volume peak writes, headroom, stale reservations and reuse options. Refresh the CLI estimate if inputs or reservations change. The view cannot dispatch jobs or authorize cleanup.

## Start on Linux, macOS or Windows

1. Open a trusted local workspace in desktop VS Code. Press **Ctrl+Shift+P** (**Cmd+Shift+P** on macOS) and run **Agent Custodian · Scan Folder**.
2. Pick a project folder on a local drive. The scan starts immediately. You can cancel it from the progress notification.
3. Open **Explorer → Agent Custodian → Report → Overview** to see the largest folders and files. Expand **Cleanup** to select items for a preview and inspect why actions are blocked.
4. Scan the same folder again in the same workspace to see the size change under **Storage Trends**. Use the same path spelling each time.

If access to a nested file or folder is denied, the scan continues. Expand **Report → Access denied** to see skipped paths relative to the selected folder. Totals cover only measured data. Incomplete folders cannot be selected for cleanup. Access to the selected folder itself is required. Copied diagnostics omit paths.

## Windows verification notes

- **Storage Trends** — Comparisons worked during testing. The upgrade test used separate test storage. We still need to confirm the extension retains its own samples after VS Code closes and upgrades.
- **Keyboard and screen readers** — Navigation through all six sections, visible focus, sorting, Escape, retry, returning to the editor and spoken errors need a full desktop walkthrough.
- **Diagnostics and cancellation** — Tests simulated the output and clipboard and triggered cancellation in code. The actual Copy Diagnostics command and Cancel button still need end-to-end checks.
- **Windows paths** — A junction was skipped and a drive root was refused. Different spellings of the same path can break trend comparisons. Alternate data streams are excluded from totals. Some reparse points and mapped drives may go undetected.

## Which folders deserve a closer look?

- **Report → Storage by category → Other** breaks down files by likely purpose and last modification. Expand a group to see up to 20 large examples. Select a file to reveal its parent folder. Counts include files of every size.
- **Report → Local artifact folders** and **Agents & Worktrees → Possible worktrees** list matching locations oldest first. Each shows the newest observed change, including folder metadata. Skipped entries can hide newer activity.
- **Report → Overview** shows age bands and purpose estimates side by side with the measured categories. Superpowers plans and specs use the conventional Markdown paths under docs/superpowers. Directory names and extensions are clues. A date cannot establish last use or prove a file can be regenerated.

## Track a task locally

Tracking is off by default. In a trusted desktop window, scan the open project root before starting work. Under **Agents & Worktrees → Manage task tracking**, choose a running VS Code task or a manual session for an external agent. Enter a short label such as Woody IT-42. Avoid secrets and private paths in labels.

- Start a manual session before the agent begins. Choose **Finish or stop task tracking** when the task finishes. A linked VS Code task finishes automatically on process exit. Only exit code zero counts as success.
- Rescan after finishing. **Task activity** matches observations to current worktrees and local artifacts. The first post-task scan establishes the baseline for subsequent comparisons. Rescan before closing the window. If the watcher missed a new item and its newest timestamp falls inside the session, the next scan can show **Unconfirmed activity**. That places the item on hold without assigning it to the agent. The window retains up to eight pending time ranges per project. Labels also appear in the existing Git pickers. Storage totals count scanned files once. No automatic deletion.
- One session runs per window. The outermost worktree or artifact batch gets one record. A second session touching it, overlapping VS Code tasks (including parent and nested scopes), pre-existing items, deletions, later metadata changes or incomplete work can place it on hold. Review these separately. Tracking blocks cleanup in this window while active.
- Events show timing. They cannot prove authorship, detect concurrent agents outside VS Code or coordinate separate windows. Watch exclusions, missed events and edits before the first rescan can leave gaps. Keep a single window per project. This does not connect to Multica or change agent prompts.
- Observations stay in memory until tracking stops. VS Code workspace state stores up to 1,000 hashed targets with labels, timestamps, session IDs, status and metadata fingerprints. No document contents or raw paths are stored by this feature. Use **Manage task tracking → Clear local task observations** to forget all observations for this workspace. Clearing removes activity holds. Existing Git checks and confirmation still apply.

## Check work against Superpowers documents

1. Use **Scan Folder** on a project root that contains both the work folders and `docs/superpowers/plans` or `docs/superpowers/specs`.
2. Choose **Agents & Worktrees → Check Superpowers plans and specs**. Confirm to read local Markdown. Normal scans still use metadata only.
3. Open **Finished plans** under **Agents & Worktrees** or **Cleanup**. Choose the worktree or artifact check to review only those matches. Expand each path for plan names and checked step counts. Nothing is preselected.
4. Expand **Possible worktrees** or **Report → Local artifact folders**. Expand a folder to see matching document names, open and checked steps, and the reason for the match. Select a document name to reveal its folder.

The shortlist requires an explicit project-relative path, at least one checked step in every linked plan, no open steps or linked specs, and no newer observed changes to the item. Skipped documents suppress recommendations, including Markdown files below the minimum scan size or excluded by name. The Git checks below still apply. A changed linked plan stops the action. Recheck after adding documents.

A project-relative path in a spec or a plan with open tasks is a reason to keep the folder. A similar feature name is a weaker clue. Counts cover the whole plan. Checked steps do not prove that a branch was merged or that files can be recreated. If no document matches, the folder remains unknown. Recheck after editing plans and rescan after changes to folders.

The check reads at most 128 Markdown files of up to 256 KiB each and 4 MiB overall. Changed, linked, unreadable or oversized documents can leave gaps. It never executes instructions or follows links from the documents. Results stay in memory with the scan, outside diagnostics, exports and trend history. They never authorize cleanup.

## Find leftover output without a plan

Open **Cleanup → Likely generated leftovers**. This appears when a local artifact file or batch is older than the configured age threshold and every file matches a log, test report, numbered screenshot or compiled output pattern. Review the largest batches first. Mixed folders, holds and incomplete folders stay out. After a document check, directly referenced items leave this list and skipped documents suppress it. The scanner cannot identify who created a file. An old log can still be valuable.

Choose **Check generated artifacts with Git** to narrow the existing artifact picker to those matches. Verify that you can recreate each selected item before confirming.

## Local cleanup

Use **Scan Folder** in a trusted local desktop window. Remote windows, agent storage scans and imported reports cannot authorize cleanup. Close editors, terminals and other tools using the targets. If VS Code cannot determine a running terminal’s current directory, close that terminal before continuing.

- On Linux and macOS, choose private folders under your account’s home directory. The target and its path back to your home must belong to you and stay on the home filesystem. Links and paths writable by the group or other users are blocked. The extension excludes known shared, synced, Trash and application data locations, including macOS `~/Library` and Linux XDG data, config and state directories.
- On Windows, choose folders under your Windows profile on the system drive. Keep them outside AppData and OneDrive.

### Git cleanup

Scan the main checkout of a trusted local repository. The extension uses `/usr/bin/git` on Linux and macOS and a standard Git for Windows installation on Windows. Only items inside the scan are considered. Run **Check Superpowers plans and specs** first if you want document checks.

- **Cleanup → Check and remove merged worktrees** checks registration, local branch history, locks, pending Git operations and working files. Select a local base if prompted. Only a clean linked checkout with a commit already reachable from that base can proceed. Staged, unstaged, untracked and ignored files block the action. Squash or rebase merges can remain unproven. The extension does not fetch or contact a hosting provider.
- **Cleanup → Check and recycle local artifacts** checks immediate files and subfolders in recognized artifact folders, including `local_artifacts`. Tracked files, staged changes, unignored files and detected sensitive material block the action. A hidden file, Markdown, reStructuredText, Word, Excel, PowerPoint or PDF document anywhere in the selected folder also blocks cleanup. A Git ignore rule cannot prove something is disposable. Only choose items you can recreate. The picker includes up to 1,000 direct artifact files.

Choose up to ten items to check. Review the reasons for any exclusions. Select again from the eligible items and confirm the full paths. The extension checks each target again before acting. A failure stops the batch. Previous operations may already have completed.

**Worktree removal is permanent.** Git removes the selected checkout and its registration using `git worktree remove` without force. The branch stays. Git cannot recover ignored or unsaved files that changed after the checks. Artifact cleanup requests Trash or the Recycle Bin separately. Never use these actions on a shared, synced or changing folder. The checks cannot prove exclusive access, identify all running tools, or make inspection and removal atomic.

### Trash and Recycle Bin

1. Scan a local folder. Choose **Cleanup → Select items for preview**. Pick up to ten older dependency, build or cache folders you know how to recreate.
2. Close applications using the folders. Under **Selected for review**, choose **Move selected folders to Trash** on Linux or macOS, or **Move selected folders to Recycle Bin** on Windows. Read every path. Cancel if you see anything you need or share.
3. After confirmation, each folder is rescanned and checked before VS Code receives a trash request. A refusal stops the batch. Earlier moves may already have completed. Check Trash or the Recycle Bin and rescan for current totals.

Folder and artifact moves require VS Code’s `files.enableTrash` setting. There is no permanent-delete retry. Your system controls retention and recovery. The extension cannot guarantee recovery, exclusive access or detection of every mount, sync location or alternate stream. Use only stable, private folders. Keep backups. Avoid changing files while the operation runs.

The ordinary folder preview excludes Git trees and local artifact collections. Use the separate commands above for those. Agent history and shared storage remain protected. **Other** is for inspection only. The extension never selects files for removal based solely on age.

## Installation

Install **Agent Custodian** by **Finch13** in desktop VS Code 1.85 or later, or use **Extensions → … → Install from VSIX** with a verified GitHub release. If you used the old `agent-custodian-local.agent-custodian` preview, disable that copy first to avoid duplicate command registrations. The new publisher ID gives the extension its own storage. Keep any history or reports you need. Run **Developer: Reload Window** after upgrading. The TypeScript scanner runs inside VS Code without Python or external executables. Only the separate Git cleanup commands call installed Git.

## Explorer → Agent Custodian

Choose **Scan Folder** for a local project, or **Scan Agent Storage** to pick a single Codex, Claude Code, Copilot, Cursor, VS Code, Gemini CLI, OpenCode, Conductor or Multica location. These are suggested paths and may not exist on your computer. For a custom location use Scan Folder. Selection starts a read-only scan immediately. No background discovery runs.

- **Report** shows measured totals and expandable categories. Open **Other** to browse its folder sizes, file types and 20 largest files. File types are inferred from extensions. The largest-file list also appears in the other totals, so do not add these numbers together.
- **Report → Largest Folders** ranks folders by total logical size within their parent. Expand a folder to drill down, with 50 entries per page. Use the folder action to reveal it in VS Code or the system file manager. A file row reveals its containing folder.
- **Agents & Worktrees** shows known folder conventions, possible worktrees and session storage inside your selection. Names are hints. Only the separate Git commands check registration and merge state. Ownership and active sessions still require your review.
- **Cleanup** groups dependency, build and cache folders unchanged for at least the configured age (14 days by default). It excludes recent, incomplete and marked trees, detected agent and session locations and certain sensitive or hard-linked files. Expand exclusions to see the reason. The size is the logical total to review. It is neither guaranteed savings nor a deletion recommendation. Git tracking, process usage, holds and recovery have not been checked. Selecting folders only prepares a preview.

- **Report → Overview** opens the editor dashboard. Use Name and Size to sort. Report also ranks the largest 20 files and file types across all categories.
- **Recovery & History** lets you review a saved history file, verify a recovery payload and inspect scan diagnostics.
- **Runs & Inventory** lets you inspect generated runs, review archive receipts and open offline inventory. It does not connect to a live Multica workspace.
- **Storage Trends** compares completed scans of the same location, directory identity and scan mode. It shows changes in logical size by category and detected agent. Agent totals overlap categories and count only the outermost recognized location. Skips can affect comparisons. VS Code workspace state keeps up to 30 samples per location and 120 overall, including a hashed location identifier, timestamps, skipped counts and aggregates. No file names or raw paths are stored in trends. Clear Workspace Trends removes the stored history for this workspace. The current scan remains visible.

Folder paths and up to 20 large file names per list are kept in the local view until another scan, a workspace change or a reload. **Show Report** displays a saved Agent Custodian JSON report from the active editor under Report. It asks before replacing a live scan. An invalid report leaves your scan intact. Saved summaries do not contain a live folder index.

## What gets counted

The scan reads directory metadata only. Each file name counts once, including hard links. The outermost matching directory determines the group. Dependencies include node_modules, vendor and virtual environments. Build output includes build, dist, target, out and .next. Caches include .cache, __pycache__, .pytest_cache and .turbo. Totals do not indicate reclaimable space. Scanning never triggers cleanup, recovery, uploads or scheduled scans.

## Scope and limits

Use trusted, stable local folders. Avoid network or mapped drives, cloud placeholders and folders that other processes are changing. The scanner rejects drive roots and UNC paths. It skips .git, detected symbolic links and junctions, device changes below the selection and subfolders beyond depth 64. It rechecks paths and directory identity and discards results on detected changes. VS Code's filesystem APIs cannot identify every Windows reparse point, mapped drive or mount, or make path checks atomic with directory access. Do not use this preview on untrusted trees.

There is no total time or entry limit. The scanner stops after 30 seconds without filesystem progress. The average counts files, folders and skipped entries. Size counts measured file bytes only. Cancellation discards the scan. An in-flight filesystem call can take longer to return.

## Scan diagnostics

Choose **Show Diagnostics** to review the local report or **Copy Diagnostics** to copy it. Both actions are also available under Agent Custodian in the Command Palette. The last completed or failed measurement is available until another result or window reload. The report includes versions, platform, timing, scan stage, counts and available error codes. It excludes names, paths, file contents and raw error text. Review it before sharing. Nothing is emailed automatically.

## Multiple folders and scan settings

Select one or more local project folders in Scan Folder. Duplicate and nested selections are collapsed so the parent is measured once. Review each remaining folder separately under Report → Switch folder. A failed or cancelled batch contributes no trend points. Each location has its own history. Changes to depth, minimum bytes or excluded names start a separate comparison series.

Under User Settings search for Agent Custodian. Set maximum depth (0 to 64), minimum file size in bytes, exact excluded names (case insensitive), review age in days or additional agent locations. Excluded entries count as skipped. The agent picker also includes VS Code Insiders, chat locations and Vibe Kanban on Linux. Locations are suggestions and are never scanned without selection.

Agents & Worktrees → Repository review lists directories with a .git marker and possible worktrees. This metadata view never follows a gitfile or inspects Git internals. Unknown registration, ownership, activity, change, merge and lock status block cleanup. Checkpoint folders and possible database sidecars are metadata hints.

Report → Export summary as JSON opens an unsaved plain-text editor containing JSON with aggregate counts and filter parameters. Use Save As with a .json extension to keep the report privately. Show Report reads this summary in the active editor. The folder-summary-v1 format is specific to VS Code and carries no recovery state or cleanup authorization.

## Read-only plans and imported evidence

Expand Cleanup and choose Select items for preview. Each numbered item represents an outer dependency, build or cache folder. Select one or more and press Enter to see the combined logical size. Switching folders or rescanning clears the selection. Active, shared, protected, recent and incomplete items are excluded. An age threshold alone cannot establish safety. Archive and backup totals may overlap other categories.

To inspect local history, open an Agent Custodian history JSON or JSONL file in a saved editor, then run Review Active History File. Filter by a project, ID, date, status or client. Leave the filter empty for all rows. The command accepts up to 2 MiB. Claims and incomplete operations require manual review. Reported hold and expiry data cannot establish eligibility for purge.

For a single recovery manifest, select its local JSON editor and run **Review Active History File**. Matching records show historical guidance on interruptions, destinations, holds and retention. The command reads only the active buffer. It never follows a recorded path or verifies a payload. Lists and JSONL keep their history view. Restore, hold changes and purge stay blocked.

For an offline Multica projection, runner report or advisory inventory JSON file, use Review Offline Inventory with the local file active. The limit is 256 KiB. Reports may be stale, incomplete or unsigned. This extension does not connect to Multica, read conversations, move runs or restore files. Changing, closing or switching away from the source document clears imported rows.

Under Runs & Inventory → Generated runs, inspect folders under agent-runs grouped by effort. The preview shows missing markers, recent runs, shared or active data and the two newest observed qualifying runs including timestamp ties. Eligibility and destination checks remain unverified. This view cannot transfer data.

### Verify Recovery Payload

In a trusted local desktop window, run **Agent Custodian · Verify Recovery Payload** from the Command Palette or Recovery & History. Each run replaces the current view. Choose one trusted, stable local 32-character recovery ID folder containing only manifest.json and a single payload file. On Windows use the system drive. Avoid shares, mounts, links and folders that could change during verification. Path checks cannot prevent concurrent swaps.

Cancel from the progress notification and run the command again to retry. A SHA-256 match covers file content only. Host identity, permissions and restore conflicts remain unverified. Restore stays blocked for every result. No path in the manifest is opened.

## Archive receipts

Open a local generated-run receipt in a trusted desktop editor, then choose Agent Custodian · Review Archive Receipt. Explorer → Runs & Inventory shows the declared run, file and directory counts, logical size and archive SHA-256. The viewer accepts up to 2 MiB of receipt JSON. Switching editors, closing the file or changing its contents clears the result.

These checks cover receipt structure and metadata only. No archive is opened, extracted, moved or restored. A valid receipt cannot establish that the archive still exists or that its bytes match.

## Limits of automatic cleanup

Expand a selected item to see which checks block automated cleanup. Imported reports and matching hashes cannot authorize changes. Quarantine, automatic cleanup, restore, hold changes, archive transfers, purge and shared mutations are unavailable.

Scan diagnostics use fixed reason codes to distinguish directory activity, missing entries, access denial, identity changes, redirected paths, I/O errors, and scan limits. Copied diagnostics include counts and omit private paths.

### Pause and resume a folder review

Use **Pause scan** in the Agent Custodian Explorer while **Scan Folder** is
running. The review keeps measurements from completed projects in the current
trusted desktop window. **Resume scan** continues the review, and **Retry
skipped projects** lets you retry all listed gaps or select an individual gap.
Each measurement shows when it was taken. Earlier observations may have changed.

After an entry or retention limit, use **Choose smaller folders**. **Show
diagnostics** reports the attempted entry count and failure reasons without local
paths. A reload, a new scan, changed scan settings or loss of workspace trust
discards the review. For cleanup or trend samples, run a fresh complete scan.
