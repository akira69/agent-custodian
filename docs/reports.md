# Diagnostics and inventory reports

[All guides](README.md) · [Agent Custodian](../README.md)

## Inspect storage

Use `diagnose` for an inventory without an apply plan. Choose one or more directories explicitly. Use `python` on Windows.

```sh
S=skills/cleanup/scripts/agent_cleanup.py
python3 "$S" diagnose --root "$HOME/code" --root "$HOME/.codex" --min-size 100M
python3 "$S" diagnose --root "$HOME/code" --agent codex --agent claude --json
```

Rows separate worktrees, build outputs, dependencies, client storage and database files, including SQLite write-ahead logs and sidecars. Directories under `agent-runs/<effort>/<run>` have their own protected rows. Only the archive command checks transfer eligibility.

The report uses file metadata for database sizes. It checks selected VS Code session metadata for ownership without reading conversations. Busy or inaccessible session databases can make the protection check incomplete. An incomplete size is a lower bound. A stale dependency label indicates age alone.

The JSON field `logical_bytes` sums visible file sizes after filtering. Nested groups and overlapping roots count once. Git internals, linked children and the cleanup state directory are excluded. Codex checkpoint refs under `refs/codex/turn-diffs/checkpoints/` may share objects, so their reclaimable bytes are unknown. Partial clones can omit commit dates to avoid downloading objects. No row supplies an apply ID. Use a fresh `scan` to assess removal.

## Manual JSON reports

```sh
S=skills/cleanup/scripts/agent_cleanup.py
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

### Optional weekly examples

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

## Offline Multica inventory

The [Multica preview](multica-inventory.md) checks disposable workspace roots against a supplied offline task snapshot. It produces an advisory report without connecting to Multica. Selecting a root for inventory does not enroll it for cleanup protection.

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

---

[Find disk space](space.md) · [Review cleanup history](recovery.md#search-cleanup-history)
