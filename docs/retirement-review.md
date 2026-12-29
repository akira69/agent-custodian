# From disk findings to verified retirement

**Product requirements · proposed · 1.2.0 baseline**

Start with a short ranked list of exact batches. For each batch, answer four questions. Who can still write here? What would disappear? Which independent copy was actually restored? How much space can this volume gain? Show held items separately with the missing evidence and the next check. A report, test result or closed issue grants no authority to change files.

## What exists and what is missing

| Area | Current behavior | Required next step |
| --- | --- | --- |
| Discovery | `queue space` hashes large files within a budget. The [offline inventory](multica-inventory.md) accepts fixture projections and holds nonempty workspaces. | Join live lifecycle evidence to checkout and file identities across volumes. Keep the offline input contract intact. |
| Git | The combined queue reviews branches and worktrees. The offline inventory recognizes repository markers. | Prove whether a complete clone and its dependents can be recovered. Show unique objects, refs, edits and missing evidence. |
| Cache | The disk provider can bind completion to generated cache content and recheck quarantine. | Add file-specific evidence for backed-up model caches and extension installers. Never select a containing directory by implication. |
| Recovery | The archive provider verifies supported generated trees and checks for an independent copy or verified rebuild. | Add dedicated checkout and runnable-package verifiers. An unsupported package remains held. |
| Approval | Queue previews already bind an action and ordered IDs to an expiring digest. CLI HTML and the VS Code viewer share a read-only snapshot. | Reuse that contract for exact homogeneous batches. Display the same exclusions, bytes and receipt IDs in every view. Keep exported reports inert. |

## P0 · Read-only eligibility review

1. **Enroll each worker root explicitly.** Record host, canonical root, filesystem identity and allowed volume. A data volume can be a separate trust boundary. Validate that boundary before traversal. Reject a missing mount, a replaced device, an unexpected nested mount or a redirect. Do not relax the fixture scanner's ancestor checks to accept arbitrary mounts.
2. **Join live Multica evidence.** Detect available CLI fields and pagination capabilities. Read the agent roster, issue state, every run page, runtime, attempts, queued writers, open reviews, handoffs and ownership. Record capture time and cursors. Refresh at preview and apply. Map one run to multiple roots by stable IDs and verified paths. A folder name, short ID or completed run alone cannot establish that an issue is closed. Hold conflicting, stale, unmatched or incomplete results. Show the precise gap.
3. **Build a dependency view.** Group by project, issue, run, checkout and volume. Resolve nested clones, registered worktrees, common Git directories, alternate object stores, local remotes and incoming references from other roots. Check processes, open handles, active locks, retries, holds, shared outputs, sibling evidence and markers including `.keep`. A clean consumer can still depend on a provider. Show the direction and affected path for each dependency.
4. **Compare whole checkouts.** Equal HEAD is a grouping hint. Compare tracked contents and executable bits, index, staged and unstaged edits, untracked and ignored files, submodules, stashes, reflogs, all refs including custom namespaces, and required object IDs. Report local-only or dangling work. Verify object connectivity without borrowing from a candidate. Unknown HEAD, unexplained differences or incomplete object coverage block retirement.
5. **Keep recovery sources distinct.** Show local Git, restored archive or bundle, and current remote refs in separate columns. Check reachability at each recorded tip. Distinguish the default branch from checkpoints and show missing commits. Test every part of a split bundle together in an empty, independent destination. Compare the complete file inventory, refs and object sets. Retain at least one verified independent recovery source outside the batch and respect existing stricter retirement policies. A hard link, a dependent clone or an untested build recipe cannot serve as that source.

Rank eligible batches by conservative incremental bytes on the selected volume. Prefer stronger recovery evidence when estimates tie. Roll up nested findings once. Display a separate investigation queue for potential savings with unknown coverage. A duplicate asset inside a tracked checkout must never become a separate file removal.

### Example review using synthetic data

| Rank | Volume and exact selection | Decision | Eligible | Reclaimed |
| --- | --- | --- | ---: | ---: |
| 1 | Build volume · run A · checkout B | Preview local retirement. Independent checkout C and the complete restored archive both match. | 512 MiB | 0 |
| 2 | System volume · installer D | Preview cache retirement. Matching installed version and verified restore file. | 48 MiB | 0 |
| Hold | Build volume · run E · checkout F | Another checkout borrows its objects. Show the dependent. | 0 | 0 |
| Hold | Build volume · run G · package H | Archive verified, launch test pending. | 0 | 0 |

Expanding a row reveals exact paths, evidence time, remaining copies and recovery steps. If B and C are both selected, neither can supply the other's independent proof. The preview must recompute the selection before asking for approval.

## P1 · Exact-file and deliverable checks

| Type | Required proof and apply-time recheck |
| --- | --- |
| NAS-backed cache file | Match the enrolled marker, archive identity, safe relative restore path, size and fresh content digest. Restore and compare the exact bytes. Check the destination still resolves under the trusted root. |
| VS Code installer | Match publisher, extension ID, platform and version to the installed, selected extension in the relevant profile. Verify the installer contents and the recovery source. Leave unmatched installers, installed extensions and settings untouched. |
| Git checkout | Restore offline, compare the inventory and Git evidence above, run full integrity checks and confirm no other checkout loses a dependency. Preserve evidence outside the selected root. A linked worktree requires its own action. |
| Runnable package | Record the authoritative staged inventory before packaging. Restore every required file, relative path, mode, link target and digest. Verify the expected platform signature and signer on the restored artifact. Require a successful isolated launch, readiness check and clean exit on an authorized compatible runner. Missing runner, component, signature proof or smoke result keeps the package held. Never execute code during a scan. |

For every file, recheck device, identity, type, link count, symlink chain, marker, open handles, ownership, digest and recovery availability immediately before acting. Reject path traversal and aliases. Revalidate the entire batch before the first mutation. If it changed, expire approval and show the differences. Stop on a later race, preserve untouched members and record exactly which operations completed.

### Package evidence and current limits

On Linux, the build owner can run `queue package-stage --root STAGE --platform TARGET --signer PUBLISHER`
**before packaging**. Save stdout privately outside the staged tree and retain this authoritative
JSON separately from the archive. Set the target and signer from the release policy. The manifest
digest covers both expectations and the complete inventory, including directories, modes, regular
file hashes and direct relative link targets. External links, unresolved links, link chains,
hard-linked files, special files and nested mounts are unsupported. The generated-run archive
provider keeps its stricter policy and rejects all links.

Declare runnable output in a generated run with a `custodian-package.json` file outside the
application subtree. This can be a copy of the staged inventory. Its presence triggers a hold
even if its contents are invalid. The queue also holds legacy runs containing `package.json`,
`launcher.bin`, an `.app` entry or executable files. It recognizes common Windows programs,
scripts and installers by extension regardless of case or Linux execute permissions.
It cannot infer the contents of opaque archives. Include the declaration for packaged output, especially compressed deliverables.
A supported archive can still be copied and restored with separate approvals.

Run `queue package-check --staged PRIVATE_JSON --restored RESTORED_TREE` against a fresh
restore. The JSON result distinguishes inventory, signature, signer, runner, launch, readiness
and exit. A hold returns status 1. Only after inventory matches may a separately authorized
isolated runner verify the signature and expected signer, launch, observe readiness and check
for a clean exit. Supply its private offline receipt with `--attestation RECEIPT`. An installed
authenticator must independently verify the result and bind it to the restored manifest.
Self-reported success flags have no authority. **No production runner is enabled.** Scans never
launch applications. Package retirement stays disabled even after a successful archive check.

### Independent directory evidence

Standalone checkout verification runs Git offline using private staged administration files. It compares the
HEAD form, refs, index, working-tree status, local object inventory, shallow boundary and reflog evidence.
Detached HEAD and unborn branches can pass. Full Git fsck must succeed. Linked worktrees, alternate object
stores, partial clones, submodules and unresolved LFS pointers hold verification. Git reads use a trusted
local executable with repository hooks, custom filters and lazy fetching disabled.

A release entry can request OpenPGP proof by setting the publisher's full primary-key fingerprint in the
private queue profile. Get the fingerprint independently from the publisher. The supported layout contains
`publisher.asc`, `release.tar`, `release.tar.sig`, `release-manifest.json` and
`release-manifest.json.sig` at the directory root. The manifest is a JSON object with integer `version` 1,
`archive` set to `release.tar` and `sha256` set to the lowercase hexadecimal SHA-256 of the archive.
Both detached signatures must verify under the pinned publisher. A missing trusted verifier, unsupported
layout or signer mismatch holds verification. The proof covers the signed archive bytes and manifest.
Launch, readiness and retirement eligibility remain separate facts for runnable packages.

## P1 · Approval, recovery and accounting

- One preview and one approval per exact action and ordered membership. Never silently expand a filter or substitute another candidate. Archive, local retirement, worktree removal, branch operations and restore are distinct actions. Recompute eligibility after each.
- Bind approval to host, volume, action, current lifecycle evidence, member identities, recovery proof, expiry and ordered IDs. Recheck shared stores and the retained copy after accounting for **all** selected items together.
- Write a private, machine-readable receipt per batch. Include schema version, scan and batch IDs, action, approval digest, timestamps, host and volume IDs, exact source and normalized restore paths, per-file hashes and metadata, retained-copy IDs, archive digest, verification results, exclusions, restore instructions and per-item outcomes. Include verifier versions and separate Git and launch evidence when applicable. Never embed credentials. Redact machine paths and private identifiers from shareable examples.
- Per volume, show allocated, shared, eligible, bytes written during staging, before and after free bytes, signed net change and confirmed reclaimed bytes. Count each file identity once. Flag unknown physical sharing or concurrent writers. Never add duplicate estimates to containing checkouts. An archive without retirement and a same-volume quarantine both reclaim **zero**. Show their actual storage cost separately.

## P2 · Prevent repeat growth

Before dispatch, estimate peak additional writes by volume for inputs, checkout, incremental output, scratch, archive staging and test restore. Account for concurrent reservations and configured headroom. Warn on unknown or insufficient capacity. Offer a verified read-only input store per revision, isolated writable checkouts per active owner and milestone, and incremental build directories outside source. Flag redundant clones and stale reservations. Offer completed outputs for archive review once delivery is confirmed and writers stop. No dispatch decision authorizes pruning.

## Synthetic release checks

Only use disposable repositories, generated bytes, fake lifecycle pages and isolated mock destinations. Keep real workspaces, runner names, private paths and signing material out of fixtures.

| Setup | Required observation |
| --- | --- |
| Two enrolled volumes, one run, scratch path outside the recorded work directory | Both roots map to the run. A replaced mount or missing page blocks the affected batch. |
| Completed run plus queued retry on a second runtime | Hold every affected path before inspecting its contents. |
| Same HEAD, one alternate borrower, one unique custom ref and one local edit | Explain each hold independently. Protect the object provider and show why the retained copy is or is not independent. |
| Complete local bundle, one commit missing remotely | Show archive recovery as verified and remote coverage as incomplete. Never label the commit merged. |
| Launcher and signature evidence survive, one staged asset missing | Fail inventory before launch. With all files present, require separate signature and smoke results. |
| Same-length cache substitution with restored modification time after preview | Reject the old approval. Keep the new file. Also reject an open handle, a link swap, a mismatched version or a missing marker. |
| A nested hard link, an archived checkout and a second volume | Count the shared identity once. Report zero reclaimed until retirement. A failed item gets no credit. |
| One changed member of a selected batch | Before execution, invalidate the entire preview. After partial execution, issue receipts for completed members and keep the rest. |
| Parallel builds exceed headroom only when combined | Show the limiting volume and the reuse option before dispatch. |

The current tests exercise conservative holds, cache invalidation and inventory completeness. Live joins, reason-specific Git proof, signed-package launch verification and cross-volume accounting remain acceptance targets. Keep retirement disabled for a new type until its complete proof and failure cases pass.
