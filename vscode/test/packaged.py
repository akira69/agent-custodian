"""From the source root run python3 -I -B vscode/test/packaged.py (Node 20+).

Use --legacy-only to test the original ten-field report format alone.
Run only in a disposable local extraction.
"""

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.parsers import expat
from zipfile import ZipFile

TEST = Path(__file__).resolve().parent
ROOT = TEST.parents[1]
CASES = ("recovery", "empty", "excluded", "missing", "positive", "protected")


def produce(case, mode):
    # One interpreter per home. The producer captures home and limits at import.
    home = Path.cwd()
    root = home / "dev" / "selected"
    args = ["report", "--json"]
    if mode == "scoped":
        args.append("--scoped")
    if case == "excluded":
        root /= ".git"
    if case != "missing":
        root.mkdir(parents=True)
    if case != "recovery":
        args.extend(["--root", str(root)])
    if case == "positive":
        (root / "item").write_bytes(b"data")
    if case == "protected":
        (root.parent / ".keep").touch()
        for name in ("one", "two", "three"):
            (root / name).write_bytes(b"data")
        os.environ["AGENT_CLEANUP_TREE_LIMIT"] = "2"

    sys.path.insert(0, str(ROOT / "skills/cleanup/scripts"))
    import agent_cleanup as cli

    cli.AGENT_WORKTREE_ROOTS["vibe-kanban"] = str(home / "vibe")
    if case == "recovery":
        cli.recovery.write_record(cli.STATE_DIR / "recovery", {
            "id": "a" * 32, "host_id": "b" * 32, "plan_id": "c" * 24,
            "kind": "archive", "state": "quarantined", "hold": False,
            "at": "2020-01-01T00:00:00+00:00", "expires": "2020-01-31T00:00:00+00:00",
            "path": "synthetic",
        })
    return cli.main(args)


def produce_monitor(clock_reversal=False):
    home = Path.cwd()
    root = home / "builds"
    root.mkdir()
    (root / "artifact").write_bytes(b"synthetic monitor fixture")
    profile = home / "monitor-profile.json"
    profile.write_text(json.dumps({"version": 1, "roots": [str(root)],
                                   "monitor": {"min_free_bytes": {str(root): 0}}}))
    profile.chmod(0o600)
    sys.path.insert(0, str(ROOT / "skills/cleanup/scripts"))
    import agent_cleanup as cli

    command = ["queue", "monitor", "--profile", str(profile), "--json"]
    if not clock_reversal:
        return cli.main(command)
    first = io.StringIO()
    with redirect_stdout(first):
        code = cli.main(command)
    if code:
        return 77 if code == 1 else code
    previous = json.loads(first.getvalue())["monitor"]["last_observation"]
    with patch("scheduled_review.time.time", return_value=previous - 60):
        return cli.main(command)


def run(folder, *args, output=None, allowed=(0,)):
    env = {
        key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SystemDrive") if key in os.environ
    }
    for key in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "TMP",
        "TEMP",
        "TMPDIR",
    ):
        env[key] = str(folder)
    env["PATH"] = str(folder)
    result = subprocess.run(args, cwd=folder, env=env, stdout=output, check=False, timeout=30)  # noqa: S603
    if result.returncode not in allowed:
        result.check_returncode()
    return result.returncode


def check(base, modes, checked_output=None):
    node = shutil.which("node")
    if not node:
        raise SystemExit("Requires Node 20+")
    python = (sys.executable, "-I", "-B")
    run(base, *python, TEST.parent / "package_vsix.py")
    (package,) = base.glob("*.vsix")
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    print(package.name, digest, flush=True)
    with ZipFile(package) as archive:
        expected = {"extension.vsixmanifest", "[Content_Types].xml"}
        for xml in expected:
            data = archive.read(xml)
            if b"<!DOCTYPE" in data or b"\0" in data:
                raise AssertionError("Unexpected DTD or non-UTF-8 XML")
            expat.ParserCreate("UTF-8").Parse(data, True)
        manifest = archive.read("extension.vsixmanifest")
        metadata = json.loads(archive.read("extension/package.json"))
        if (metadata["publisher"] != "Finch13" or metadata["name"] != "agent-custodian"
                or metadata.get("private") or b"<GalleryFlags>Public</GalleryFlags>" not in manifest
                or b'Publisher="Finch13"' not in manifest
                or f'Version="{metadata["version"]}"'.encode() not in manifest):
            raise AssertionError("Unexpected Marketplace identity")
        expected.update("extension/" + name for name in (
            "LICENSE.txt", "README.md", "CHANGELOG.md", "dashboard.html", "queue.html", "queue.css", "queue.js",
            "icon.png", "package.json", "extension.js", "multica.js", "multica_bridge.py",
            "setup/worker_roots.py", "setup/multica_setup.py",
            "activity.js", "gitChecks.js", "gitCleanup.js", "evidence.js", "artifacts.js", "recycle.js", "approval.js", "receipt.js", "runs.js", "offline.js", "plan.js", "recovery.js", "restoreReview.js", "verifyRecovery.js", "dist/recoverySelection.js", "report.js", "diagnostics.js", "folder.js", "explorer.js", "dashboard.js", "discovery.js", "dist/inventory.js", "dist/repositories.js", "dist/scanner.js", "dist/scanSession.js",
        ))
        if sorted(archive.namelist()) != sorted(expected):
            raise AssertionError("Unexpected VSIX payload")
        for entry in archive.infolist():
            if (entry.external_attr >> 16) & 0o111:
                raise AssertionError("Executable in VSIX")
            if entry.filename.endswith(".js"):
                source = archive.read(entry)
                if entry.filename == "extension/gitChecks.js":
                    if source.count(b"require('node:child_process').execFile") != 1 or b"shell:false" not in source:
                        raise AssertionError("Unexpected Git process boundary")
                elif entry.filename == "extension/multica.js":
                    if source.count(b"require('node:child_process').execFile") != 1 or not all(
                        flag in source for flag in (b"shell:false", b"'-I', '-B', '-S'", b"'multica_bridge.py'")
                    ):
                        raise AssertionError("Unexpected setup process boundary")
                elif b"child_process" in source:
                    raise AssertionError("Only the explicit Git cleanup check may launch Git")
                if any(marker in source for marker in ( b"list.exe", b"process.dlopen", b".node'")):
                    raise AssertionError("External process or native dependency in VSIX")
        archive.extractall(base)
    # Run the recovery host double against the extracted modules with an empty tool path.
    harness = base / "extension" / "test"
    harness.mkdir()
    suites = ("multica.test.js", "dashboard.test.js", "queueView.test.js", "approval.test.js", "receipt.test.js",
              "verifyRecovery.test.js", "restoreReview.test.js", "historyImport.test.js", "scanSession.test.js")
    with tempfile.TemporaryDirectory() as home, (base / "monitor.json").open("xb") as output:
        run(Path(home), *python, TEST / "packaged.py", "--monitor-fixture", output=output, allowed=(0, 1))
    reversed_monitor = base / "monitor-clock.json"
    with tempfile.TemporaryDirectory() as home, reversed_monitor.open("xb") as output:
        code = run(Path(home), *python, TEST / "packaged.py", "--monitor-clock-fixture", output=output, allowed=(1, 77))
    if code == 77:
        reversed_monitor.unlink()
    for name in ("host.js", "sample.json", *suites):
        shutil.copyfile(TEST / name, harness / name)
    run(base, node, "--test", *(harness / name for name in suites))
    for mode in modes:
        for case in CASES:
            folder = base / mode / case
            folder.mkdir(parents=True)
            with folder.with_suffix(".json").open("xb") as output:
                run(folder, *python, TEST / "packaged.py", case, mode, output=output)
        flags = ("--legacy-only",) if modes == ("legacy",) else ()
        run(base, node, TEST / "packaged.js", mode, *flags)
    if checked_output:
        checked_output.mkdir()
        with package.open("rb") as source, (checked_output / package.name).open("xb") as target:
            shutil.copyfileobj(source, target)
        with (checked_output / "SHA256SUMS").open("x", encoding="ascii") as manifest:
            manifest.write(f"{digest}  {package.name}\n")


if __name__ == "__main__":
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        raise SystemExit("Use python3 -I -B")
    modes = ("legacy", "scoped")
    if len(sys.argv) == 3 and sys.argv[1] in CASES and sys.argv[2] in modes:
        if Path.cwd() != Path(os.environ["HOME"]) or any(Path.cwd().iterdir()):
            raise SystemExit("Expected empty fixture home")
        raise SystemExit(produce(*sys.argv[1:]))
    if sys.argv[1:] in (["--monitor-fixture"], ["--monitor-clock-fixture"]):
        if Path.cwd() != Path(os.environ["HOME"]) or any(Path.cwd().iterdir()):
            raise SystemExit("Expected empty monitor fixture home")
        raise SystemExit(produce_monitor(clock_reversal=sys.argv[1] == "--monitor-clock-fixture"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-only", action="store_true")
    parser.add_argument("--checked-output", type=Path)
    args = parser.parse_args()
    if args.legacy_only:
        modes = ("legacy",)
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        check(Path(directory), modes, args.checked_output)
