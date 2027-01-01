"""Bounded private aggregates for comparable observations on one local host."""
import math
from statistics import median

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

FORECAST_SAMPLES = 7
FORECAST_WINDOW = 2 * DAY


def _time(value):
    return type(value) in (int, float) and 0 < value < 2**63 and math.isfinite(value)


def valid_forecast_sample(sample):
    return (isinstance(sample, dict) and sample.keys() == {"at", "scope", "volumes"}
            and _time(sample["at"]) and isinstance(sample["scope"], str) and bool(sample["scope"])
            and isinstance(sample["volumes"], dict) and len(sample["volumes"]) <= 32
            and all(isinstance(fs, str) and fs and isinstance(v, dict)
                    and v.keys() == {"free_bytes", "capacity_bytes"}
                    and all(_bytes(value) for value in v.values())
                    and v["free_bytes"] <= v["capacity_bytes"] for fs, v in sample["volumes"].items()))


def forecast(samples, filesystem_id, minimum, target, now):
    """Estimate free-space drawdown from complete readings of one unchanged mount."""
    result = {"bytes_per_day": None, "seconds_to_minimum": None, "seconds_to_target": None,
              "confidence_reason": "insufficient_history", "sample_count": 0}
    comparable = []
    previous = None
    for reading in samples:
        if not valid_forecast_sample(reading) or reading["at"] > now:
            continue
        volume = reading["volumes"].get(filesystem_id)
        if not volume:
            comparable.clear()
            previous = None
            continue
        stamp = reading["at"]
        key = reading["scope"], volume["capacity_bytes"]
        if previous is not None and (previous != key or stamp < comparable[-1][0]
                                     or stamp - comparable[-1][0] > MAX_GAP):
            comparable.clear()
        if comparable and stamp == comparable[-1][0]:
            continue
        previous = key
        comparable.append((stamp, volume["free_bytes"]))
    comparable = comparable[-FORECAST_SAMPLES:]
    result["sample_count"] = len(comparable)
    if not comparable or now - comparable[-1][0] > DAY:
        return dict(result, confidence_reason="stale_or_missing_observation")
    latest, free = comparable[-1]
    thresholds = {"seconds_to_minimum": minimum, "seconds_to_target": target}
    policy = {name: limit for name, limit in thresholds.items() if _bytes(limit)}
    for name, limit in policy.items():
        if free <= limit:
            result[name] = 0
    if not policy:
        return dict(result, confidence_reason="missing_policy")
    if len(comparable) < 3 or latest - comparable[0][0] < DAY:
        return result
    if free > comparable[-2][1]:
        return dict(result, confidence_reason="latest_free_space_increased")
    drawdown = median((before - after) * DAY / (t2 - t1)
                      for (t1, before), (t2, after) in zip(comparable, comparable[1:]))
    if not math.isfinite(drawdown) or drawdown <= 0:
        return dict(result, confidence_reason="nonpositive_drawdown")
    result.update(bytes_per_day=drawdown, confidence_reason="comparable_observations")
    for name, limit in policy.items():
        if free > limit:
            seconds = (free - limit) * DAY / drawdown - (now - latest)
            if math.isfinite(seconds):
                result[name] = max(0, math.ceil(seconds))
    return result


def current_forecast(samples, filesystem_id, minimum, target, now, free):
    """Use recent history for the rate and an independent fresh reading for headroom."""
    result = forecast(samples, filesystem_id, minimum, target, now)
    rate = result["bytes_per_day"]
    if rate is not None and free > samples[-1]["volumes"][filesystem_id]["free_bytes"]:
        rate = None
        result.update(bytes_per_day=None, confidence_reason="latest_free_space_increased")
    for name, limit in (("seconds_to_minimum", minimum), ("seconds_to_target", target)):
        if not _bytes(limit):
            result[name] = None
        elif free <= limit:
            result[name] = 0
        elif rate:
            seconds = (free - limit) * DAY / rate
            result[name] = math.ceil(seconds) if math.isfinite(seconds) else None
        else:
            result[name] = None
    return result


def warning(estimate, free, minimum, target):
    return (any(_bytes(limit) and free < limit for limit in (minimum, target))
            or estimate["bytes_per_day"] is not None and any(
                estimate[key] is not None and estimate[key] <= FORECAST_WINDOW
                for key in ("seconds_to_minimum", "seconds_to_target")))
