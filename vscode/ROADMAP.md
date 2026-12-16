# Agent Custodian in VS Code

Multica IT-433 tracks the extension through 1.0. Windows x64 leads each milestone. Repeat acceptance on macOS and Linux with the same VSIX. Keep prerelease publication separate from implementation and testing.

| Milestone | Multica | Acceptance |
| --- | --- | --- |
| 0.6.0 | IT-439, IT-440 | Explorer, editor dashboard, category and file rankings, read-only review and Storage Trends |
| 0.7.0 | IT-434, IT-441 | Multi-root inventory, clients and settings, repository, branch, worktree and session evidence |
| 0.8.0 | IT-442 | Explain classifications, review individual picks, de-duplicate totals, preview a numbered plan |
| 0.9.0 | IT-435 | Recovery records, restore verification, holds, retention, history, interrupted claims and purge preview |
| 0.10.0 | IT-436, IT-443 | Generated run previews, verified archives, offline Multica projections and advisory inventory comparison |
| 0.11.0 | IT-437 | Explicitly approved local actions after fresh checks, with recovery and separate purge decisions |
| 1.0 | IT-444 | Document capability gaps, test installation, upgrade, accessibility, isolation, recovery drills and obtain release approval |

## Explorer

- **Report** opens after a completed scan. Overview opens a sortable dashboard. Inspect categories, largest folders, largest files, types and skipped counts. Saved JSON summaries cannot populate a live directory index.
- **Agents & Worktrees** groups storage, sessions and possible worktrees. Folder conventions alone cannot establish ownership or activity.
- **Cleanup** shows candidates for investigation, skipped groups and reasons. No changes in 0.6.0.
- **Recovery & History** surfaces unavailable recovery checks and diagnostics until the local recovery workflow is implemented.
- **Runs & Inventory** provides access to saved reports. Offline projections and shared reports must remain advisory.
- **Storage Trends** compares successful same-location measurements. Never infer deletion, ownership or reclaimable space from a size change.

Keep the scanner self-contained in TypeScript. No external executables or runtime downloads. Explicitly identify unsupported Git, process or tool checks. Unknown state blocks an action. Preserve conversation data. Never enable shared mutations or remote branch deletion.
