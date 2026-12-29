"""Bounded private aggregates for comparable observations on one local host."""
import math

DAY = 86400
MAX_AGE = 90 * DAY
MAX_SAMPLES = 90
MAX_GAP = 7 * DAY
COVERAGE = 1
BASIS = "regular_file_allocated_bytes"


def _bytes(value):
    return type(value) is int and 0 <= value < 2**63


def sample(report, scope, now):
    if report.get("partial") or not report.get("host") or not scope:
        return None
    current = {
        "host": report["host"], "scope": scope, "at": now, "coverage": COVERAGE, "basis": BASIS,
        "projects": {
            project: {key: row[key] for key in ("filesystem_id", "directory_id", "allocated_bytes")}
            for project, row in report["projects"].items()
        },
        "volumes": {volume: {"free_bytes": row["free_bytes"]} for volume, row in report["volumes"].items()},
    }
    return current if valid(current) else None


def valid(row):
    return (isinstance(row, dict) and row.keys() == {"host", "scope", "at", "coverage", "basis", "projects", "volumes"}
            and all(isinstance(row[k], str) and row[k] for k in ("host", "scope", "basis"))
            and type(row["coverage"]) is int and type(row["at"]) in (int, float)
            and math.isfinite(row["at"]) and row["at"] > 0
            and isinstance(row["volumes"], dict) and isinstance(row["projects"], dict)
            and all(isinstance(k, str) and k and isinstance(v, dict) and v.keys() == {"free_bytes"}
                    and _bytes(v["free_bytes"]) for k, v in row["volumes"].items())
            and all(isinstance(k, str) and k and isinstance(v, dict)
                    and v.keys() in ({"filesystem_id", "allocated_bytes"},
                                     {"filesystem_id", "allocated_bytes", "directory_id"})
                    and isinstance(v["filesystem_id"], str) and v["filesystem_id"] in row["volumes"]
                    and ("directory_id" not in v or isinstance(v["directory_id"], str) and v["directory_id"])
                    and _bytes(v["allocated_bytes"]) for k, v in row["projects"].items()))


def compare(previous, current):
    if not current:
        return {"projects": {}, "volumes": {}}
    elapsed = current["at"] - previous["at"] if previous else None
    reason = ""
    if not previous:
        reason = "first_observation"
    elif previous["host"] != current["host"]:
        reason = "host_changed"
    elif previous["scope"] != current["scope"]:
        reason = "scope_changed"
    elif any(previous[key] != current[key] for key in ("coverage", "basis")):
        reason = "coverage_changed"
    elif elapsed <= 0:
        reason = "clock_reversed"
    elif elapsed > MAX_GAP:
        reason = "sample_gap"

    projects, volumes = {}, {}
    for name, project in current["projects"].items():
        old = previous["projects"].get(name) if previous else None
        problem = reason or ("new_project" if not old else "")
        if not problem:
            if old["filesystem_id"] != project["filesystem_id"]:
                problem = "filesystem_changed"
            elif not old.get("directory_id") or not project.get("directory_id"):
                problem = "directory_identity_unavailable"
            elif old["directory_id"] != project["directory_id"]:
                problem = "directory_changed"
        projects[name] = {
            "growth_bytes": None if problem else project["allocated_bytes"] - old["allocated_bytes"],
            "elapsed_seconds": elapsed if elapsed is not None and elapsed > 0 else None, "reason": problem,
        }
    for name, volume in current["volumes"].items():
        old = previous["volumes"].get(name) if previous else None
        problem = reason or ("filesystem_changed" if not old else "")
        volumes[name] = {
            "free_delta_bytes": None if problem else volume["free_bytes"] - old["free_bytes"],
            "elapsed_seconds": elapsed if elapsed is not None and elapsed > 0 else None, "reason": problem,
        }
    return {"projects": projects, "volumes": volumes}


def record(history, current):
    if not current or history and current["at"] <= history[-1]["at"]:
        return history
    return [row for row in [*history, current] if current["at"] - row["at"] <= MAX_AGE][-MAX_SAMPLES:]
