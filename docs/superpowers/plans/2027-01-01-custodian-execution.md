# Agent Custodian 1.8.2 through 1.11 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep busy scans useful and prevent repeated storage exhaustion without expanding cleanup authority.

**Architecture:** Separate advisory observations from verified evidence at the scanner boundary. Extend the current queue, archive verifier and monitor. Keep policy decisions out of the UI.

**Tech Stack:** VS Code desktop, TypeScript, Node 22 in CI, Python 3.9+, Git and existing archive tools.

**Spec:** [Design and acceptance requirements](../specs/2027-01-01-custodian-1.8.2-to-1.11-design.md)

## Global Constraints

Start at v1.8.1. Treat retry delays, memory caps, forecast windows and performance thresholds as proposed defaults to validate with fixtures. Keep compatibility with historical reports, profiles and recovery receipts. Use existing private state and opt-in scopes. No new runtime dependencies, default background jobs, automatic cleanup, service changes or external uploads.

## Review Focus

- Ordinary churn must leave useful results. A redirected path must stop traversal.
- Interrupted and resumed scans must never create actionable evidence.
- Ticket association must preserve conflicts, shared storage and pins.
- Archive proof must cover the entire selected tree independently.
- A growth signal must apply to the right app, worker and volume.

## Release order

| Order | Deliverable | Exit evidence |
| --- | --- | --- |
| 1 | [1.8.2 · Changing folders](2027-01-01-custodian-1.8.2.md) | A log appears mid-scan on Windows. Stable results survive. Unsafe substitution stops. |
| 2 | [1.9.0 · Partial results and resume](2027-01-01-custodian-1.9.md) | Retry one project without rescanning completed peers or enabling cleanup. |
| 3 | [1.10.0 · Completed work and restore coverage](2027-01-01-custodian-1.10.md) | Identify owner evidence and external dependencies. Independently recover each eligible member. |
| 4 | [1.11.0 · Prevention](2027-01-01-custodian-1.11.md) | Warn before another redundant build or a volume crosses a worker minimum. |

## Execution rules

- [ ] Read the design and relevant release plan together. Check status, existing worktrees and applicable instructions. Use a clean isolated implementation branch based on the prior accepted release. Use Orbit for source reads and searches. Protect user changes. No live worker, production share or customer data in fixtures.
- [ ] Give each task one implementer. Run the named failing case first, then the focused suite after implementation. Each task has one commit. Review the diff for scope and correctness independently before taking the next dependency. Save evidence outside the source tree.
- [ ] In release plans, `S` means `skills/cleanup/scripts`, `V` means `vscode`, and paths are repository-relative. New helper and test names are proposed. Assertion blocks specify the expected observations inside tests. Named scenario variables and short adapters are local test fixtures, not additional production APIs. In shell commands use the repository root. Use existing package and installer allowlists, including `scripts/install_shared.py` and `vscode/package_vsix.py` where applicable. Keep distribution and installed-copy tests synchronized.
- [ ] Preserve the strict 900-second single-use approval paths, explicit enrollment, source and volume revalidation, offline operation and all existing owner holds. No inferred approvals from reviews, stable scans, retention policies, ticket states or successful restores.

## Shared release gate

Run for **each** of the four releases. Never defer the Windows regression to the final release.

- [ ] Record candidate SHA, versions, test matrix, skips and previous packaged baseline. Review spec coverage and implementation in two independent passes. Include a filesystem and recovery reviewer for 1.10. Resolve findings and rerun affected tests. Review the complete branch after integration.
- [ ] Run from a clean checkout with a fresh package output location. Update the CLI version, skill, extension manifest, changelog, relevant guides, package pins and workflow checks for this candidate. Preserve historical version references.

```sh
set -eu
ruff check --config skills/ruff.toml skills scripts
python3 -B -m unittest discover -s tests -v
npm ci --prefix vscode/build --ignore-scripts --no-audit --no-fund
vscode/build/node_modules/.bin/tsc -p vscode/build
node --test vscode/test/*.test.js
python3 -I -B vscode/test/packaged.py
python3 -I -B vscode/package_vsix.py
git diff --check
```

- [ ] Require green [CI](../../../.github/workflows/test.yml), including existing Linux, macOS and Windows Python jobs, desktop suites and new native Windows checks. Follow [desktop acceptance](../../../vscode/TESTING.md) on the extracted candidate. Run `node vscode/test/long-scan.js "$EXTRACTED_EXTENSION"` with the absolute extracted extension path. Verify productive scans beyond five minutes and a real 30-second stall. Exercise desktop scan, cancel, diagnostics, history, plan refusal and an unchanged strict verification control.
- [ ] Compare the prior VSIX and candidate on identical quiet, busy, deep and oversized synthetic trees. Record wall time, peak RSS, attempts, measured totals and cancellation latency over three runs. Require identical quiet totals, bounded growth, no stale actions and investigate any median time or peak memory regression over 20% before sign-off. This is a proposed review threshold.
- [ ] Check archive and report compatibility in both directions. Exercise the release-specific rollback. Retain a compatible reader for every receipt. Record SHA-256 of packages, platform evidence and known limitations. Missing required platform, mount or independent review evidence blocks release. Publication, production cleanup and scheduling are separate decisions.

## Completion record

For each version record the commit, tests and artifact hashes, reviewer disposition, remaining holds and rollback result. Independent development may proceed on separate worktrees. Integrate in order and keep all publication gates mandatory.

## Ponytail preflight and execution record

- 1.8.2 treats the complete inventory as disposable once any retry invalidates indexing. Never try to undo individual index writes. Strict verification never retries.
- 1.9 records unit boundaries during the original traversal. No second walk to construct checkpoints. Resume is an advisory view only.
- 1.10 extends trusted evidence providers. Keep unknowns explicit. Never promote a receipt lookup to proof of a restore.
- 1.11 reuses prior samples where possible. Preserve the strict legacy schema. Keep optional state isolated and bounded.
- Group tasks sharing a single mutable interface into one implementation unit per release. Review each task against its assertions within that unit. Independent units may develop concurrently. Stage each release separately for regression and independent review. Do not publish when evidence is missing.

## Local execution results · 1 January 2027

All four releases have implementation commits, independent reviews and local candidate packages. None has been published. The table counts passing tests after the isolated module reruns described below. Each Linux candidate skipped 13 Python tests and three source extension tests. Two of those extension cases run separately in the packaged harness.

| Candidate | Tested code | Python passed | Extension passed | Package and wall-clock checks |
| --- | --- | ---: | ---: | --- |
| 1.8.2 | 8a94c71b | 854 | 314 | Passed |
| 1.9.0 | ca157c18 | 854 | 325 | Passed |
| 1.10.0 | 1796f974 | 866 | 325 | Passed |
| 1.11.0 | d44c34f9 | 880 | 325 | Passed |

- [x] Reviewed each implementation unit with an independent GPT-6.2 Sol reviewer. Applied the fixes recorded in each release plan. The final Ponytail review caught cross-platform inventory selection, duplicate retention slots, missing pre-history policy, an overbroad scope warning, offline guidance and stale package pins. The reviewer rechecked the code and documentation. Each candidate branch now pins its own checked SHA-256.
- [x] Ran Ruff, TypeScript compilation, Python discovery by module, the extension suite, packaging and two real-time checks per VSIX. Continuous activity ran for over five minutes and stalled input timed out after 30 seconds. The session packages also exercised a synthetic 1,000,001-entry stream.
- [x] Recorded the initial failures. Legacy observations without capture time remain unverified. Earlier 1.9 and 1.10 parallel runs showed inconsistent allocated blocks on the build volume. All 16 prebuild cases for each affected version passed separately on ext4. The 1.11 suite passed both in the main run and on ext4. Do not infer deterministic block allocation on every filesystem.
- [x] Verified quiet scan counts on the same synthetic tree. An initial comparison exceeded the proposed timing threshold. Nine interleaved measurements per endpoint gave medians of 287 ms on 1.8.1 and 300 ms on 1.11 with identical totals. This measures the scanner on Linux, not interactive Windows latency.
- [ ] Before publishing, require hosted platform CI, native Windows and macOS acceptance, the separate-volume and disposable NFS drills, installed-client rollback and desktop acceptance. The original work PC remains untested. No external publication, merge into main or production cleanup is part of this handoff.

The candidate branches are `feature/custodian-182`, `feature/custodian-19`, `feature/custodian-110` and `feature/custodian-through-1.11`. Later commits on them update only plans or package pins. Preserve private regression records and rebuild with the shared gate if any package input changes.
