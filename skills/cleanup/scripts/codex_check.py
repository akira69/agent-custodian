"""Review one local Codex profile. Cached versions are evidence, never uninstall targets."""
import json
import os
import re
import stat
import subprocess
from collections import defaultdict
from pathlib import Path

import run_archive

TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}")
ERRORS = (TypeError, OSError, ValueError, RecursionError, subprocess.SubprocessError)


def folders(path):
    if not path.exists():
        return
    if path.is_symlink() or not path.is_dir():
        raise TypeError
    for item in sorted(path.iterdir()):
        if TOKEN.fullmatch(item.name) and not item.is_symlink() and item.is_dir():
            yield item


def metadata(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
        raise TypeError
    return path.read_text(encoding="utf-8")


def compare(current, offered):
    if current and current == offered:
        return "same"
    if not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", v or "") for v in (current, offered)):
        return "unknown"
    a, b = (tuple(map(int, v.split("."))) for v in (current, offered))
    return "newer_available" if b > a else "older_available" if b < a else "same"


def catalog(data):
    if not isinstance(data, dict) or not isinstance(data.get("installed"), list):
        raise TypeError
    result = {}
    for group, key in (("installed", "installed"), ("available", "available")):
        items = data.get(group, [])
        if not isinstance(items, list):
            raise TypeError
        for item in items:
            if not isinstance(item, dict):
                raise TypeError
            pid = item.get("pluginId")
            version = item.get("version")
            if (not isinstance(pid, str) or pid.count("@") != 1
                    or not all(TOKEN.fullmatch(t) for t in pid.split("@"))
                    or version is not None and (not isinstance(version, str) or not TOKEN.fullmatch(version))):
                raise TypeError
            row = result.setdefault(pid, {})
            if key in row:
                raise TypeError
            row[key] = version
            if group == "installed":
                if type(item.get("enabled")) is not bool:
                    raise TypeError
                row["enabled"] = item["enabled"]
    return result


def inspect(home, shared, plugins):
    issues = set()
    names = defaultdict(set)
    cached = defaultdict(list)

    def skills(root, origin):
        for folder in folders(root):
            try:
                raw = metadata(folder / "SKILL.md")
            except FileNotFoundError:
                continue
            header = raw.splitlines()
            if not header or header[0] != "---" or "---" not in header[1:]:
                issues.add("invalid_skill_metadata")
                continue
            fields = header[1:header.index("---", 1)]
            name = next((line[5:].strip().strip("'\"") for line in fields if line.startswith("name:")), "")
            if not TOKEN.fullmatch(name):
                issues.add("invalid_skill_name")
                continue
            names[name.casefold()].add((origin, folder.name))

    for root, label in ((home / "skills", "profile"), (home / "skills/.system", "system"), (shared, "shared")):
        skills(root, label)
    for market in folders(home / "plugins/cache"):
        for plugin in folders(market):
            pid = plugin.name + "@" + market.name
            for folder in folders(plugin):
                if folder.name == "latest":
                    continue
                version = folder.name
                manifest = folder / ".codex-plugin/plugin.json"
                if not manifest.parent.is_symlink() and manifest.exists():
                    try:
                        parsed = json.loads(metadata(manifest))
                        value = parsed.get("version") if isinstance(parsed, dict) else None
                        if isinstance(value, str) and TOKEN.fullmatch(value):
                            version = value
                    except ERRORS:
                        issues.add("invalid_plugin_metadata")
                cached[pid].append((folder, version))

    rows = []
    enabled = defaultdict(list)
    for pid in sorted(plugins.keys() | cached.keys()):
        row = plugins.get(pid, {})
        current = row.get("installed")
        candidates = cached[pid]
        if row.get("enabled") or row.get("configured_enabled"):
            enabled[pid.split("@")[0]].append(pid)
            matching = [p for p, v in candidates if p.name == current or v == current]
            if not matching and len(candidates) == 1:
                matching = [candidates[0][0]]
                if "installed" in row:
                    issues.add("unconfirmed_cache_version")
            if len(matching) == 1:
                skills(matching[0] / "skills", pid)
            else:
                issues.add("unresolved_enabled_plugin")
        if "enabled" in row or "configured_enabled" in row or candidates:
            rows.append({"id": pid, **row, "cached": [v for _, v in candidates],
                         "cache_comparisons": [compare(current, v) for _, v in candidates],
                         "comparison": compare(current, row.get("available"))})
    return {"plugins": rows, "issues": sorted(issues),
            "duplicate_plugins": {k: v for k, v in enabled.items() if len(v) > 1},
            "skill_name_overlaps": {k: sorted(v) for k, v in names.items() if len(v) > 1},
            "skill_count": sum(map(len, names.values()))}


def configured(home):
    """Only explicit profile declarations. Do not infer runtime activation from cache."""
    try:
        import tomllib
    except ImportError:
        return None
    try:
        entries = tomllib.loads(metadata(home / "config.toml")).get("plugins", {})
        if not isinstance(entries, dict):
            return None
        rows = {}
        for pid, settings in entries.items():
            if (pid.count("@") != 1 or not all(TOKEN.fullmatch(part) for part in pid.split("@"))
                    or not isinstance(settings, dict) or type(settings.get("enabled")) is not bool):
                continue
            rows[pid] = {"configured_enabled": settings["enabled"]}
        return rows
    except ERRORS:
        return None


def command(*, offline=False):
    result = {"version": None, "cli": "unavailable", "catalog": "unavailable", "authorizes_changes": False}
    plugins = {}
    try:
        raw = run_archive.run_tool(["codex", "--version"], text=True, timeout=10, check=True).stdout
        match = re.fullmatch(r"codex-cli ([0-9][A-Za-z0-9.+-]{0,100})", raw.strip())
        if match:
            result.update(version=match[1], cli="ok")
        if match and not offline:
            args = ["codex", "plugin", "list", "--json"]
            try:
                data = run_archive.run_tool([*args, "--available"], text=True, timeout=30, check=True)
            except subprocess.CalledProcessError:
                # Older CLI versions only list installed plugins.
                data = run_archive.run_tool(args, text=True, timeout=30, check=True)
            plugins = catalog(json.loads(data.stdout))
            result["catalog"] = "reported"
    except ERRORS:
        pass
    try:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
        if not home.is_absolute() or not home.is_dir():
            raise TypeError
        if result["catalog"] == "unavailable":
            local = configured(home)
            if local is not None:
                plugins = local
                result["catalog"] = "local_config_only"
        result.update(inspect(home, Path.home() / ".agents/skills", plugins))
    except ERRORS:
        result["issues"] = ["profile_unavailable"]
    print(json.dumps(result, sort_keys=True))
    expected = "local_config_only" if offline else "reported"
    return int(result["cli"] != "ok" or result["catalog"] != expected or bool(result["issues"]))
