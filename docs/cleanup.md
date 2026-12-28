# Scan and review a project

[All guides](README.md) · [Agent Custodian](../README.md)

For a single read-only view of branch history, checkouts, output and duplicate files, start with the [combined review](queue.md#combined-review). For the separate generated-run workflow, see [NAS archiving](archives.md#archive-generated-agent-runs). The steps below cover ordinary cleanup.

In your coding agent, type `/cleanup` or ask it to review merged worktrees.

1. **Scan.** By default the skill checks the current repository, agent worktree folders, package caches, agent logs and Trash. A wider scan can include your project directories.
2. **Review.** The skill recommends REMOVE items and explains what is unique about each NEEDS-DECISION item. It excludes KEEP-ACTIVE and SKIP items.
3. **Confirm.** Choose the items you want to remove. The CLI rechecks each item and skips anything that changed since the scan.
4. **Check the result.** The skill reports space freed, what it kept and why. For growing logs, it points you to the agent's retention setting.

**Ordinary apply can permanently delete files.** Use [quarantine and restore](recovery.md#quarantine-and-restore) for supported local files and clean linked Git worktrees. [Interactive review](#review-in-a-terminal) previews specific IDs before confirmation.

![Scan results for a sample project](../assets/demo.svg)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/flow-dark.svg">
  <img src="../assets/flow-light.svg" alt="Scan, classify, confirm and recheck each item before cleanup" width="820">
</picture>

## Without an agent

Run these commands from the cloned repository on macOS, Linux or WSL. For PowerShell, see [Native Windows](install.md#native-windows-experimental). Each scan prints a plan ID (`plan_id` in JSON). Every apply requires that ID, including a dry run. Plans expire after 24 hours. Agent Custodian checks the product, format, release, platform and local installation ID. Rescan after an upgrade. Older clients cannot use new plan IDs.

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

## Review in a terminal

Run `python3 "$S" review --plan "$PLAN"` or `python $scriptPath review --plan $plan` in PowerShell. The scan determines the action. Start with `scan --quarantine` for verified recovery copies. **An ordinary scan offers permanent deletion.**

Nothing starts selected. The picker groups rows by project, agent and kind. It lists protected items separately with their reasons.

- Use `filter TEXT` to narrow the list and `filter` to clear it. Use `sort size` for largest first and `sort group` to return to groups.
- Type `diagnose` for a separate read-only report on the scan's absolute roots and repositories. For relative roots, run `diagnose --root DIR` separately. Diagnostic rows have no cleanup IDs.
- Enter visible IDs together, such as `12 3`. Sorting and filtering preserve original IDs. Duplicate IDs count once. Check the exact targets and dry run. Logical size can exceed actual savings. A local quarantine can use additional space.
- Press Enter to cancel. To proceed, type exactly `QUARANTINE` or `DELETE` as prompted. Review rechecks the plan and targets before acting. It never enables force or remote deletion.

Review requires a terminal for both input and output. Use `scan --json` and `apply --dry-run` for scripts.

## Limit a scan to selected clients

Installation controls which clients can find the skill. **Scan scope is separate.** Without `--agent`, the CLI scans the usual categories and skips missing client folders. Repeat `--agent` to combine clients.

```sh
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent claude --all --min-size 0
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent codex --only git --all
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent claude --agent copilot --only agents --min-size 0 --all
python3 skills/cleanup/scripts/agent_cleanup.py scan --agent all --all
```

Client scans include local Git worktrees, their artifacts and client storage where supported. Codex, Cursor, Conductor and Vibe Kanban use their configured worktree locations. Claude Code uses the repository's `.claude/worktrees` folder. Copilot worktrees require verified VS Code session metadata. Generic VS Code chat storage is included for review only. Gemini and OpenCode cover storage. Worktree location defines scope and does not prove who created a checkout.

`--agent all` selects all eight known scan sources, including the Conductor and Vibe Kanban worktree locations. The separate `--all` flag shows protected and skipped entries. Client scans exclude standalone branches, unknown worktrees, general archives, caches and trash. Omit `--fetch` and `--remote`. Manual pins and other clients' active sessions remain protected. For unverified Copilot CLI worktrees use an unfiltered `scan --repo PATH --only git --all` and review ownership manually.

## Worktrees and session history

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

---

[What the results mean](reference.md) · [Quarantine and restore](recovery.md)
