# Agent Custodian execution roadmap · 1.5–1.7

[Design for review](../specs/2026-12-29-custodian-1.5-to-1.7-design.md) · Baseline v1.4.4, local commit `533b4ee`

**Execution approved** — Work on local release candidates with independent reviews. Each release can ship on its own. Stop at a failed safety check. This plan grants no permission to change live workloads, clean data or publish a release.

| Order | Plan | User-visible milestone | Go/no-go demonstration |
|---|---|---|---|
| 1 | [1.5.0 · Intelligent storage review](2026-12-29-custodian-1.5.md) | One project and volume ranking in the CLI, offline HTML and VS Code | Separate rebuildable test installs from custom art in dependencies. Reconcile shared files and closed worker runs without inventing savings. |
| 2 | [1.6.0 · Archive and recovery](2026-12-29-custodian-1.6.md) | A private, individually restorable directory with a signed receipt | Recover with the original absent. Refuse a changed mount, broken dependency, interrupted receipt or stale approval. A runnable release remains protected. |
| 3 | [1.7.0 · Preventative maintenance](2026-12-29-custodian-1.7.md) | Repeatable growth reports, last-working-build protection and local alerts | Simulate a failed newer build, volume replacement and missed schedule. Prove that unattended runs cannot mutate source data or create approvals. |

## Global Constraints

Use the linked design as authority. Follow Python 3.9+ and the existing no-new-runtime-dependencies contract. Preserve version 1 readers, 900-second single-use approvals, live revalidation, offline scans, existing holds and separate recovery requirements. Use disposable synthetic fixtures only. Never run real cleanup, access live jobs, write to production shares or publish. Keep unknowns on hold. Register each new script with the shared installer and test the installed payload. Use Orbit for code and search. Internal signatures and file lists can adapt to actual providers. Preserve all user-visible contracts and acceptance cases except the explicitly corrected worker assumption.

## Sequence and ownership

One release owner integrates each version. A second reviewer checks filesystem changes and failure recovery before a release candidate. The Python queue owns policy. CLI and extension maintainers render its results. A release owner may cover multiple roles. These are proposed responsibilities, not assignments to specific people.

- [ ] **Start** — Review the design, confirm scope, inspect the working tree and identify the integration branch. Reuse one suitable idle checkout. Use synthetic data and private scratch. Never copy a production report into a fixture.
- [ ] **1.5** — Complete task 1 first. Steps 2–4 share the same scan cache and are integrated sequentially. Integrate in task 5. Validate read-only review on a representative profile. Record false positives, unknowns, runtime and bytes hashed.
- [ ] **1.6** — Freeze 1.5 row IDs and evidence fields. Tasks 1–4 form the restore path. Task 5 can proceed from 1.5 dependency evidence independently. Join at task 6. Allow additional review time here for interrupted transfers, hard links and cross-version recovery.
- [ ] **1.7** — Require stable 1.6 receipt readers. Steps 1 and 2 share profile validation. Task 3 consumes both. Task 4 validates scheduling and handoff. Observe two comparable successful samples and one simulated failure before recommending any schedule.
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

- [ ] Record local results separately from external gates. No release may be published while platform checks, mount drills or desktop acceptance remain open. Run [the CI matrix](../../../.github/workflows/test.yml) including Python 3.9 and 3.13 on Linux and macOS, Windows coverage and the packaged extension checks. Require a real disposable mounted round trip for 1.6 and 1.7. Record skipped tests and run platform-specific gates on supported hosts. A skipped mount test gives no recovery assurance.
- [ ] Check the [desktop acceptance guide](../../../vscode/TESTING.md), [development guide](../../development.md), historical report loading and the release-specific rollback below. Verify no new default runtime dependency and no customer data in artifacts.
- [ ] For each target version, synchronize `S/agent_cleanup.py`, `skills/cleanup/SKILL.md`, `vscode/package.json`, `vscode/TESTING.md`, `.github/workflows/publish.yml` and `CHANGELOG.md`. Check other current-version pins with `orbit grep`. Preserve historical changelog entries. Verify the installed CLI version and packaged extension manifest agree.
- [ ] Document limitations, recovery commands, migration and downgrade steps in the linked guides. For a regression, disable the new feature, stop the affected rollout and keep private state and receipts. Reconcile any uncertain action before retry. Never downgrade past the only reader that can recover a retained archive.

## Decisions to revisit only with new evidence

1. A complete inventory can still lack independent recovery. Human review may discover more reclaimable bytes than the ranked totals. Treat this as useful missing evidence.
2. A same-volume quarantine does not immediately free space. Display the future purge opportunity separately. Retain the existing manual purge policy.
3. The first scheduled release is local and read-only. Cross-host orchestration, background publishing and automatic retirement are outside this roadmap.

## Implementation units

The detailed plans are acceptance checklists. Group tightly coupled steps into the following independently reviewed units so a producer, its real consumers and regression tests land together. Each unit requires test-first implementation, focused checks, installer tests, documentation, self-review and local commits. The controller runs the shared gate and independent release review before advancing. Release-ending units include the six version pins, changelog and migration notes. Use each linked plan's exact test cases and limits.

---

### Task 1: 1.5.0 advisory storage review

Complete all five steps of [1.5](2026-12-29-custodian-1.5.md), including both scan modes, comparison evidence, build recognition, worker holds, CLI and packaged viewers. Include 1.5.0 version changes. Demonstrate comparable measurements, protected data and zero additional authority.

### Task 2: 1.6 directory evidence

Complete steps 1 and 2 of [1.6](2026-12-29-custodian-1.6.md). Enroll sources, inventory linked data, implement offline repository and signed-release checks. Keep the evidence private and expose no action until Task 3.

### Task 3: 1.6 directory archive, restore and recovery drill

Complete steps 3, 4 and 6 of [1.6](2026-12-29-custodian-1.6.md). Connect Task 2 to the real CLI and queue, with separately approved restore choices, readback and compatibility tests. Include a gated mounted drill and deterministic disposable local coverage. No extended receipt authorizes deletion.

### Task 4: 1.6.0 dependency quarantine

Complete step 5 of [1.6](2026-12-29-custodian-1.6.md) using Task 1 evidence and the existing recovery workflow. Include 1.6.0 version changes covering all three units. Test an actual offline installation and separately approved quarantine and restore.

### Task 5: 1.7.0 retention, trends, monitoring and operator views

Complete all four steps of [1.7](2026-12-29-custodian-1.7.md). Include standalone purge protection, actual queue and monitor paths, private history, alert transitions, operator documentation, installed and packaged tests and 1.7.0 version changes. Keep scheduling off by default.
