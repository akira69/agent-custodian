# Cleanup reference

[All guides](README.md) · [Agent Custodian](../README.md)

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

These rules cover `scan` and `apply`. The [archive workflow](archives.md#archive-generated-agent-runs) records a separate receipt for each transfer.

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

Run `/cleanup` in your agent, or run the script by hand with `python3 ~/.claude/skills/cleanup/scripts/agent_cleanup.py scan --only git` (adjust the path to wherever you installed the skill; see [Without an agent](cleanup.md#without-an-agent)). A worktree counts as merged when its PR was merged on GitHub or when merging its branch would change nothing on the base branch, so squash and rebase merges are caught too. `apply` then runs `git worktree remove` for the ids you pick and keeps any branch that still has unmerged work.

### How do I free up disk space used by Claude Code?

Claude Code keeps task worktrees in `<repo>/.claude/worktrees/` and logs in `~/.claude/projects`, `file-history`, `debug`, `shell-snapshots` and `paste-cache`. Agent Custodian offers merged worktrees for removal and logs older than `--keep-days` (30 by default) for a decision. Project transcripts and memory are review-only. To stop logs piling up again, lower `cleanupPeriodDays` in Claude Code's settings.

### Where do Codex, Cursor and other agents keep their worktrees?

See [Agent folders it knows](#agent-folders-it-knows). Codex uses `$CODEX_HOME/worktrees` and keeps sessions under `$CODEX_HOME/sessions` with no built-in retention, so they grow until something deletes them. Cursor appears to use `~/.cursor/worktrees`, though its docs don't say so; the folder is skipped if it doesn't exist. Worktrees anywhere else are still found through their repository.

### Will it delete `node_modules` in a project I'm working on?

No. Build artifacts are only offered in projects where no file was touched for `--stale-days` (14 by default) and no process is running inside. In a git repo, only folders git ignores and tracks nothing in qualify. They come back with the next install or build.

### Is it safe to run?

`scan` doesn't change your files; with `--fetch` it updates remote-tracking refs. `apply` acts on the ids you pick, re-checks each one first, and skips anything that changed since the scan. Worktrees are removed by git without `--force`, unmerged commits are kept, and every action is logged. See [Safety](#safety).

### Can I use it without an AI agent?

Yes. Keep the entire `skills/cleanup/scripts` directory together. The CLI uses Python 3.9+ and Git. Archive moves also require `lsof` outside native Windows. See [Without an agent](cleanup.md#without-an-agent).

### Does it delete branches on GitHub?

The combined queue requires `--github --remote` throughout and separate preview approval, including for remote-only branches. The standalone cleanup command deletes remote branches only when you pass `--remote` to both `scan` and `apply`, and only branches whose local copy and remote tip are both merged. The push uses a lease, so it fails if anyone pushed to the branch after the scan.

---

[Scan a project](cleanup.md) · [VS Code cleanup checks](../vscode/README.md#local-cleanup)
