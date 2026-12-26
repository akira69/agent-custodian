"""One bounded request from the trusted desktop command, never from a report."""

import json
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
setup = here / "setup"
sys.path.insert(
    0, str(setup if setup.is_dir() else here.parent / "skills/cleanup/scripts")
)
import multica_setup as wizard  # noqa: E402


def client(args, *, cwd, timeout):
    binary = Path(sys.argv[1])
    if not binary.is_absolute() or binary.name.lower() not in {
        "multica",
        "multica.exe",
    }:
        raise FileNotFoundError
    return subprocess.run(
        [binary, *args[1:]],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=cwd,
        timeout=timeout,
        shell=False,
    )


def dispatch(data):
    action = data["action"]
    if action == "discover":
        return wizard.discover(client)
    if action == "runtimes":
        return wizard.runtimes(client, data["account"], data["workspace"])
    if action == "folder":
        return wizard.folder(data["path"], data["role"])
    if action == "save":
        return wizard.save(client, data["pin"], data["roots"], Path(data["path"]))
    raise ValueError("Unknown setup step.")


if __name__ == "__main__":
    if sys.version_info < (3, 9):
        raise SystemExit(1)
    try:
        request = json.loads(sys.stdin.buffer.read(262145))
        result = {"value": dispatch(request)}
    except ValueError as error:
        result = {"error": str(error)}
    except OSError:
        result = {"error": "Cannot write this profile. Choose a private local folder."}
    print(json.dumps(result))
