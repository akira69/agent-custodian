"""Install cleanup for one, several or all clients. Default to existing client homes."""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "skills/cleanup"
FILES = ("SKILL.md", "scripts/storage_space.py", "scripts/run_archive.py", "scripts/recovery.py",
         "scripts/storage_cli.py", "scripts/storage_dependencies.py", "scripts/storage_transfer.py",
         "scripts/storage_qcow.py", "scripts/storage_unreal.py",
         "scripts/diagnostics.py", "scripts/inventory.py", "scripts/multica_inventory.py", "scripts/reporting.py",
         "scripts/review.py", "scripts/agent_cleanup.py", "scripts/worker_roots.py",
         "scripts/multica_setup.py", "scripts/multica_live.py", "scripts/worker_review.py", "scripts/worker_release.py", "scripts/worker_confirmation.py", "scripts/queue_worker.py", "scripts/checkout_evidence.py",
         "scripts/checkout_archive.py", "scripts/cache_evidence.py", "scripts/package_evidence.py",
         "scripts/directory_evidence.py", "scripts/directory_verify.py", "scripts/directory_archive.py",
         "scripts/queue_cli.py", "scripts/queue_core.py", "scripts/queue_batch.py", "scripts/queue_receipts.py", "scripts/queue_accounting.py",
         "scripts/storage_review.py", "scripts/dependency_evidence.py", "scripts/dependency_rebuild.py", "scripts/build_evidence.py",
         "scripts/build_retention.py", "scripts/completed_retention.py", "scripts/storage_trends.py", "scripts/scheduled_review.py",
         "scripts/nas_copy.py", "scripts/codex_check.py", "scripts/mac_prebuild.py", "scripts/mac_prebuild_fs.py",
         "scripts/queue_capacity.py", "scripts/queue_git.py", "scripts/queue_git_actions.py",
         "scripts/queue_github.py", "scripts/queue_disk.py", "scripts/queue_orbit.py", "scripts/queue_space.py", "scripts/queue_pressure.py", "scripts/ticket_review.py", "scripts/queue_disk_actions.py",
         "scripts/queue_disk_policy.py", "scripts/queue_archive.py", "scripts/queue_archive_io.py",
         "scripts/queue_html.py", "scripts/dashboard.html", "scripts/queue.html", "scripts/queue.css",
         "scripts/queue.js", "scripts/icon.png")
HOMES = {
    "codex": Path(os.getenv("CODEX_HOME") or "~/.codex").expanduser().absolute(),
    "copilot": Path(os.getenv("COPILOT_HOME") or "~/.copilot").expanduser().absolute(),
    "claude": Path(os.getenv("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser().absolute(),
    "cursor": Path.home() / ".cursor",
    "gemini": Path.home() / ".gemini",
    "opencode": Path(os.getenv("XDG_CONFIG_HOME") or "~/.config").expanduser().absolute() / "opencode",
    "agents": Path.home() / ".agents",
}
CLIENTS = HOMES.keys() - {"agents"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def linked(path):
    return path.is_symlink() or (os.name == "nt" and path.is_junction())


def prepare(root, wanted):
    record = root.parent / ".cleanup-install.json"
    for path in (root.parent, root, root / "scripts", record):
        if linked(path):
            raise SystemExit(f"Review linked installation manually at {path}")
    previous = json.loads(record.read_text()) if record.exists() else {}
    updates = []
    for name in FILES:
        target = root / name
        if linked(target):
            raise SystemExit(f"Refusing linked file {target}")
        if target.exists():
            current = digest(target)
            if current == wanted[name]:
                continue
            if current != previous.get(name):
                raise SystemExit(f"Local changes at {target}, reconcile before installing")
        updates.append(name)
    return root, updates, record, previous


def update_files(root, updates, record, previous, wanted):
    """Stage a complete client update and keep rollback copies until its receipt lands."""
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        pending = []
        for name in updates:
            staged = Path(tmp) / Path(name).name
            shutil.copy2(SOURCE / name, staged)
            if digest(staged) != wanted[name]:
                raise SystemExit(f"Source changed while staging {name}")
            pending.append((staged, root / name))
        if previous != wanted:
            staged = Path(tmp) / "record"
            staged.write_text(json.dumps(wanted))
            pending.append((staged, record))
        ready = []
        for staged, target in pending:
            backup = None
            if target.exists():
                backup = staged.with_name(staged.name + ".old")
                shutil.copy2(target, backup)
            ready.append((staged, target, backup))
        if prepare(root, wanted) != (root, updates, record, previous):
            raise SystemExit(f"Installation changed while staging {root}")
        replaced = []
        try:
            for staged, target, backup in ready:
                staged.replace(target)
                replaced.append((target, backup))
        except OSError:
            for target, backup in reversed(replaced):
                if backup is None:
                    target.unlink()
                else:
                    backup.replace(target)
            raise


def install(agents, unlink):
    selected = set(agents or ())
    if "all" in selected:
        selected.remove("all")
        selected.update(CLIENTS)
    if "both" in selected:
        selected.remove("both")
        selected.update(("codex", "copilot"))
    if not selected and not unlink:
        selected = {name for name in CLIENTS if HOMES[name].is_dir()}
        if not selected:
            raise SystemExit("No client home found. Choose --agent explicitly.")
    codex = HOMES["codex"] / "skills/cleanup"
    copilot = HOMES["copilot"] / "skills/cleanup"
    if (unlink or "copilot" in selected) and linked(copilot.parent):
        raise SystemExit(f"Review linked installation manually at {copilot.parent}")
    shared = copilot.is_symlink() and copilot.readlink() == codex
    if unlink:
        if shared:
            copilot.unlink()
        elif os.path.lexists(copilot):
            raise SystemExit(f"Leaving independent Copilot installation at {copilot} alone")
        return
    roots = {HOMES[name] / "skills/cleanup" for name in selected}
    make_link = False
    if {"codex", "copilot"} <= selected and codex != copilot:
        if shared:
            roots.remove(copilot)
        elif os.name != "nt" and not (copilot.parent / ".cleanup-install.json").is_file():
            if os.path.lexists(copilot):
                raise SystemExit(f"Existing Copilot customization at {copilot}, leaving it alone")
            roots.remove(copilot)
            make_link = True
    wanted = {name: digest(SOURCE / name) for name in FILES}
    # Check every destination for local edits before updating any.
    plans = [prepare(root, wanted) for root in sorted(roots)]
    for root, updates, record, previous in plans:
        update_files(root, updates, record, previous, wanted)
        print(f"{root} ({len(updates)} updated)")
    if make_link:
        copilot.parent.mkdir(parents=True, exist_ok=True)
        copilot.symlink_to(codex, target_is_directory=True)
        print(f"{copilot} -> {codex}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--agent", action="append", choices=[*HOMES, "both", "all"],
                      help="repeat to combine clients, both selects Codex and Copilot, all selects six clients")
    mode.add_argument("--unlink", action="store_true", help="remove only our Copilot link")
    args = parser.parse_args()
    install(args.agent, args.unlink)
