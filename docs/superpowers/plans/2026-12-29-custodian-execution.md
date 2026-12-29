# Agent Custodian execution roadmap · 1.5–1.7

[Design for review](../specs/2026-12-29-custodian-1.5-to-1.7-design.md) · Baseline v1.4.4, local commit `533b4ee`

**Decision sought** — Approve the design and the execution method before starting implementation. Each release can ship on its own. Stop at a failed safety check. This plan grants no permission to change live workloads, clean data or publish a release.

| Order | Plan | User-visible milestone | Go/no-go demonstration |
|---|---|---|---|
| 1 | [1.5.0 · Intelligent storage review](2026-12-29-custodian-1.5.md) | One project and volume ranking in the CLI, offline HTML and VS Code | Separate rebuildable test installs from custom art in dependencies. Reconcile shared files and closed worker runs without inventing savings. |
| 2 | [1.6.0 · Archive and recovery](2026-12-29-custodian-1.6.md) | A private, individually restorable directory with a signed receipt | Recover with the original absent. Refuse a changed mount, broken dependency, interrupted receipt or stale approval. A runnable release remains protected. |
| 3 | [1.7.0 · Preventative maintenance](2026-12-29-custodian-1.7.md) | Repeatable growth reports, last-working-build protection and local alerts | Simulate a failed newer build, volume replacement and missed schedule. Prove that unattended runs cannot mutate source data or create approvals. |

## Sequence and ownership

One release owner integrates each version. A second reviewer checks filesystem changes and failure recovery before a release candidate. The Python queue owns policy. CLI and extension maintainers render its results. A release owner may cover multiple roles. These are proposed responsibilities, not assignments to specific people.

- [ ] **Start** — Review the design, confirm scope, inspect the working tree and identify the integration branch. Reuse one suitable idle checkout. Use synthetic data and private scratch. Never copy a production report into a fixture.
- [ ] **1.5** — Complete task 1 first. Tasks 2–4 can proceed independently against that schema. Integrate in task 5. Validate read-only review on a representative profile. Record false positives, unknowns, runtime and bytes hashed.
- [ ] **1.6** — Freeze 1.5 row IDs and evidence fields. Tasks 1–4 form the restore path. Task 5 can proceed from 1.5 dependency evidence independently. Join at task 6. Allow additional review time here for interrupted transfers, hard links and cross-version recovery.
- [ ] **1.7** — Require stable 1.6 receipt readers. Tasks 1 and 2 can proceed together. Task 3 consumes both. Task 4 validates scheduling and handoff. Observe two comparable successful samples and one simulated failure before recommending any schedule.
- [ ] **Per release** — Run the gate below. Record a candidate commit, exact artifact checksums, CI results, rollback exercise and known limitations. Leave release tags, external publishing, operator schedule installation and live actions for separate authorization.

## How to execute a task

Read the design and the applicable plan together. Paths starting with `S/` mean `skills/cleanup/scripts/` from the repository root. New Python modules must be enrolled in `scripts/install_shared.py` in the task that creates them. Update `tests/test_install.py` for the payload and run it before committing. Keep the extension's current packaging boundary. Only add a Python file to the VSIX when a shipped bridge actually imports it.

Each task names its focused unittest file. Replace `FILE` in `python3 -B -m unittest discover -s tests -p 'FILE' -v` with that basename. Run once after adding the named cases and again after implementation. Expect the missing behavior to fail first, then all cases to pass. For JS use `node --test vscode/test/FILE`. Stage only that task's files, inspect the diff and commit with the suggested subject. Never commit real job identifiers, profiles, keys, reports or package downloads.

## Shared release gate

- [ ] Compare to the prior release on identical synthetic inputs. Record complete and partial scan results, cold scan wall time, files visited and bytes hashed. Enforce the existing configured read budget. Block a second unbounded walk, implied network calls, double-counted savings or any increase in destructive authority without explicit design review.
- [ ] Run the focused suites first, then the following from the repository root. All commands must succeed. Use an isolated build environment and a fresh VSIX output path. The packager writes exclusively.

```sh
ruff check --config skills/ruff.toml skills scripts
python3 -B -m unittest discover -s tests -v
npm ci --prefix vscode/build --ignore-scripts --no-audit --no-fund
vscode/build/node_modules/.bin/tsc -p vscode/build
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
python3 -I -B vscode/package_vsix.py
git diff --check
```

- [ ] Run [the CI matrix](../../../.github/workflows/test.yml) including Python 3.9 and 3.13 on Linux and macOS, Windows coverage and the packaged extension checks. Require a real disposable mounted round trip for 1.6 and 1.7. Record skipped tests and run platform-specific gates on supported hosts. A skipped mount test gives no recovery assurance.
- [ ] Check the [desktop acceptance guide](../../../vscode/TESTING.md), [development guide](../../development.md), historical report loading and the release-specific rollback below. Verify no new default runtime dependency and no customer data in artifacts.
- [ ] For each target version, synchronize `S/agent_cleanup.py`, `skills/cleanup/SKILL.md`, `vscode/package.json`, `vscode/TESTING.md`, `.github/workflows/publish.yml` and `CHANGELOG.md`. Check other current-version pins with `orbit grep`. Preserve historical changelog entries. Verify the installed CLI version and packaged extension manifest agree.
- [ ] Document limitations, recovery commands, migration and downgrade steps in the linked guides. For a regression, disable the new feature, stop the affected rollout and keep private state and receipts. Reconcile any uncertain action before retry. Never downgrade past the only reader that can recover a retained archive.

## Decisions to revisit only with new evidence

1. A complete inventory can still lack independent recovery. Human review may discover more reclaimable bytes than the ranked totals. Treat this as useful missing evidence.
2. A same-volume quarantine does not immediately free space. Display the future purge opportunity separately. Retain the existing manual purge policy.
3. The first scheduled release is local and read-only. Cross-host orchestration, background publishing and automatic retirement are outside this roadmap.
