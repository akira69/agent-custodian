# Verified storage maintenance implementation plan

**Goal** — Recover local storage while preserving the ability to restore historical work.

**Architecture** — Add opt-in storage commands beside the existing queue. Reuse its conservative space accounting and keep VM images protected in regular cleanup. A dedicated single-file archive avoids raising the expansion limit for existing tar imports.

**Stack** — Python 3.9+, unittest, macOS getattrlist, optional OpenSSH and qemu-img.

- [x] Measure physical ownership in storage_space.py and feed the disk queue. Test sparse files, clones, unknown measurements and hard links.
- [x] Exercise interruptions, corrupt transfers and bounded restoration in test_storage_transfer.py. Implement resumable single-file archives and a trusted NAS verification option.
- [x] Detect pinned and active development inputs. Exercise Unreal preview and approval on disposable projects including changed and mixed cache trees.
- [x] Build the explicit QCOW2 workflow around archive and restore tests, content comparisons, staging, rollback and restart recovery. Use small synthetic images.
- [x] Register commands and installer payloads, document recovery, then verify lint, full CLI suite, packaging and representative round trips. Review changes for data loss, approval drift and unbounded operations before publication.

Success requires separate approval for destructive operations, no automatic retirement from size or matching contents, and reporting free-space changes separately from estimates. Keep NAS identity, project names and active roots outside the code.
