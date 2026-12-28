# Install Agent Custodian

[All guides](README.md) · [Agent Custodian](../README.md)

## VS Code

[Follow the illustrated walkthrough](visual-guide.md) to scan a folder and preview cleanup.

1. Install [Agent Custodian by Finch13](https://marketplace.visualstudio.com/items?itemName=Finch13.agent-custodian) or download the VSIX from the [latest release](https://github.com/akira69/agent-custodian/releases/latest).
2. In a trusted local desktop window, open the Command Palette and run **Agent Custodian · Scan Folder**. Scanning is read-only.
3. Expand **Cleanup** to review candidates. Check the full paths before confirming an action. [See the safety checks](../vscode/README.md#local-cleanup).

## Python CLI and agent skill

Choose the setup for your operating system.

| Platform | Setup | Command |
|---|---|---|
| macOS | Python 3.9+ and Git | `python3` |
| Linux | Python 3.9+ and Git | `python3` |
| WSL | Python 3.9+ and Git inside the Linux distribution | `python3` |
| [Native Windows](#native-windows-experimental) (experimental) | Tested with CPython 3.13 and Git for Windows | `python` |

The optional [GitHub CLI](https://cli.github.com) lets cleanup check pull request status. Without it, cleanup uses local Git history and content comparisons.

**WSL performance tip.** Use Windows Python and Git for repositories on `C:\`. For Linux Git, keep the checkout and test fixtures in the Linux filesystem, such as `~/src`. Scanning a checkout under `/mnt/c` can trigger a warning about I/O-intensive operations. See [Microsoft’s WSL filesystem guidance](https://learn.microsoft.com/en-us/windows/wsl/filesystems).

Clone the repository for the [standalone CLI](cleanup.md#without-an-agent) or the built-in skill installer.

```sh
git clone https://github.com/akira69/agent-custodian
cd agent-custodian
```

If you already use the [`skills` installer](https://github.com/vercel-labs/skills), you can install directly with `npx skills add akira69/agent-custodian`.

## Choose a client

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

## Native Windows (experimental)

From PowerShell in the cloned repository, adjust the project folder and review the scan before previewing any removals.

```powershell
$scriptPath = ".\skills\cleanup\scripts\agent_cleanup.py"
python $scriptPath scan --root "$HOME\Code" --only git --all
$plan = Read-Host "Plan ID from the reviewed scan"
python $scriptPath apply --plan $plan --recommended --dry-run
```

Close editors and stop builds before applying. Exclusive access probes cannot detect unsaved buffers or prevent later writes. Missing worktrees, junctions and inaccessible targets are retained. Use semicolons between protection paths. The Windows Recycle Bin is outside the scan.

For [reversible cleanup](recovery.md#quarantine-and-restore), preview an individual file or worktree with the commands below. The final command prepares a separate [purge preview](recovery.md#retention-and-holds). These previews leave the originals and recovery copies in place.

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

## Upgrading from the previous fork

Use this repository for future updates. The skill remains `/cleanup` and the CLI remains `agent_cleanup.py`. Use the same installer destination, review any local changes and run a fresh scan. The two installations share the same skill name and state directory. Earlier 2.x version numbers belong to the original project.

---

[Run your first scan](cleanup.md) · [Take the visual tour](visual-guide.md)
