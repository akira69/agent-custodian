"""Read-only Multica snapshots. Never infer lifecycle flags from the CLI version."""

import json
import os
import re
import stat
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

import queue_core
import worker_roots

ISSUE_FIELDS = "id,identifier,status,status_category,assignee_id,title,updated_at"
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
MORE = re.compile(
    rf'More runs available; use --before "([0-9][0-9T:.+Z-]{{1,63}}\|{UUID})" to fetch the next page\.'
)
FLAGS = {
    "pending": (True, "pending"),
    "retry": (True, "retry"),
    "handoff": (True, "handoff"),
    "review_open": (True, "review_open"),
    "delivered": (False, "undelivered"),
    "ownership_released": (False, "app_owned"),
}
ISSUE_PROJECT = ISSUE_FIELDS + ",project_id"
ISSUE_LIFECYCLE = ISSUE_PROJECT + "," + ",".join(FLAGS)
MAX_CAPTURE_SECONDS = 300


class _Rejected(ValueError):
    """Unsuccessful CLI invocation, without potentially private stderr."""


def _id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(UUID, value)
        and value != "00000000-0000-0000-0000-000000000000"
    )


def _request(client, args):
    result = client(["multica", *args], timeout=30, cwd="/")
    if result.returncode:
        raise _Rejected
    data = json.loads(result.stdout, object_pairs_hook=queue_core._unique)
    return data, result.stderr.decode("utf-8").strip()


def _observe(data, observations, errors):
    for field in ("observed_at", "captured_at"):
        if field in data:
            observations.append(data.pop(field))
    if "fresh" in data and data["fresh"] is not True:
        errors.add("stale_evidence")


def _pages(client, kind, agent, cursors, observations, errors):
    """Use only supported list operations. Inspect actual responses for pagination."""
    offset, total, before = 0, None, None
    projection = ISSUE_LIFECYCLE
    seen = set()
    for _ in range(1000):
        if kind == "runs":
            args = ["agent", "tasks", agent, "--limit", "200", "--output", "json"]
            if before:
                args.extend(["--before", before])
        else:
            args = ["agent" if kind == "agents" else "issue", "list"]
            if kind == "issues" or offset:
                args.extend(["--limit", "100", "--offset", str(offset)])
            args.extend(["--output", "json"])
        if kind == "issues":
            # Probe on the first page only. Never silently downgrade coverage
            # or change the projection midway through a paginated result.
            while True:
                try:
                    data, warning = _request(client, [*args, "--fields", projection])
                    break
                except _Rejected:
                    if offset or projection == ISSUE_FIELDS:
                        raise
                    errors.add("incomplete_issue_fields")
                    projection = ISSUE_PROJECT if projection == ISSUE_LIFECYCLE else ISSUE_FIELDS
        else:
            data, warning = _request(client, args)
        if kind == "runs":
            match = MORE.fullmatch(warning)
            cursor = match[1] if match else None
            if (
                not isinstance(data, list)
                or len(data) > 200
                or (before and not data)
                or (warning and not match)
                or (not cursor and len(data) == 200)
            ):
                raise ValueError
            page = data
        elif kind == "agents" and isinstance(data, list) and not offset and not warning:
            page, cursor = data, None
        else:
            if not isinstance(data, dict) or warning:
                raise ValueError
            _observe(data, observations, errors)
            if "offset" in data and (type(data["offset"]) is not int or data["offset"] != offset):
                raise ValueError
            page = data.get(kind)
            if (
                not isinstance(page, list)
                or len(page) > 100
                or type(data.get("total")) is not int
                or (total is not None and total != data["total"])
            ):
                raise ValueError
            total = data["total"]
            offset += len(page)
            if (
                offset > total
                or data.get("has_more") is not (offset < total)
                or (not page and offset < total)
            ):
                raise ValueError
            cursor = offset if offset < total else None
        cursors.append(cursor)
        if cursor in seen or (not page and cursor):
            raise ValueError
        seen.add(cursor)
        yield from page
        if cursor is None:
            return
        if kind == "runs":
            before = cursor
    raise ValueError


def _snapshot(client, errors, observations):
    cursors = {}
    revision = []

    def read(kind, agent=""):
        rows = {}
        trail = cursors[agent or kind] = []
        try:
            for row in _pages(client, kind, agent, trail, observations, errors):
                key = row.get("id") if isinstance(row, dict) else None
                if not _id(key):
                    errors.add("invalid_" + kind[:-1] + "_id")
                    continue
                if key in rows:
                    errors.add("ambiguous_" + kind[:-1])
                    continue
                _observe(row, observations, errors)
                rows[key] = row
            revision.append(queue_core._digest(rows))
        except (ValueError, OSError, subprocess.SubprocessError, RecursionError):
            errors.add("incomplete_" + kind)
        return rows

    agents, issues = read("agents"), read("issues")
    runs = {}
    for agent in sorted(agents):
        if not agents[agent].get("status"):
            errors.add("missing_agent_status")
        for key, run in read("runs", agent).items():
            if key in runs:
                errors.add("ambiguous_run")
            if run.get("agent_id") != agent:
                errors.add("agent_mismatch")
            runs[key] = run
    return runs, issues, cursors, queue_core._digest([revision, cursors])


def _bind(value, roots):
    """Only inspect directory identities underneath a pin. Never read their contents."""
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError
    path = Path(value)
    matches = [r for r in roots if Path(r["root"]) in path.parents]
    if len(matches) != 1 or str(path) != value or ".." in path.parts:
        raise ValueError
    (root,) = matches
    mount, device, inode = root["identity"]
    probe = worker_roots.LinuxProbe()
    fd = os.dup(root["fd"])
    try:
        lineage = []
        for part in ("", *path.relative_to(root["root"]).parts):
            if part:
                child = os.open(part, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            st = os.fstat(fd)
            if (
                probe.mount_id(fd) != mount
                or st.st_dev != device
                or not st.st_ino
                or (not part and st.st_ino != inode)
            ):
                raise ValueError
            lineage.append(st.st_ino)
        return {
            "path": value,
            "root": root["root"],
            "volume": root["volume"],
            "role": root["role"],
            "filesystem_id": root["filesystem_id"],
            "identity": [device, st.st_ino],
            "lineage": lineage,
        }
    finally:
        os.close(fd)


def _job(run, issues, roots, errors):
    reasons = set()
    job = {"run_id": run["id"], "paths": [], "lifecycle": {}}
    for key in ("issue_id", "runtime_id", "agent_id", "project_id"):
        job[key] = run.get(key) if _id(run.get(key)) else ""
        if not job[key]:
            errors.add("missing_" + key)
    job["workspace_id"] = run.get("workspace_id") if _id(run.get("workspace_id")) else ""
    # A successful run timestamp is advisory and never substitutes for issue state.
    completed_at = run.get("completed_at")
    if isinstance(completed_at, str) and re.fullmatch(r"[0-9][0-9T:.+Z-]{1,63}", completed_at):
        job["completed_at"] = completed_at
    issue = issues.get(job["issue_id"], {})
    label = issue.get("identifier")
    job["issue"] = label if isinstance(label, str) and label.isprintable() else ""
    job["issue_project_id"] = issue["project_id"] if _id(issue.get("project_id")) else ""
    if not issue:
        errors.add("unmatched_issue")
    if not _id(issue.get("project_id")):
        errors.add("missing_issue_project_id")
    elif job["project_id"] and issue["project_id"] != job["project_id"]:
        errors.add("project_mismatch")
    if not _id(issue.get("assignee_id")):
        errors.add("missing_assignee")
    elif issue["assignee_id"] != job["agent_id"]:
        reasons.add("assignment_changed")
    category = issue.get("status_category")
    # Some CLIs return the workflow state as status_category as well as status.
    # Require both to agree before recognizing a terminal state.
    if category == "done" and issue.get("status") == "done":
        category = "completed"
    if category in ("completed", "canceled", "cancelled") and issue.get("status") not in (
        "completed",
        "done",
        "closed",
        "canceled",
        "cancelled",
    ):
        errors.add("issue_state_mismatch")
    if category not in ("completed", "canceled", "cancelled"):
        if category in (
            "in_review", "blocked", "todo", "started",
            "unstarted",
            "backlog",
            "open",
            "active",
            "in_progress",
        ):
            reasons.add("issue_open")
        else:
            errors.add("unknown_issue_state")
    job["issue_state"] = category if isinstance(category, str) else ""
    status = run.get("status")
    if status in ("queued", "pending", "scheduled"):
        reasons.add("queued_writer")
    elif status in ("running", "started", "in_progress"):
        reasons.add("active_writer")
    elif status in ("failed", "canceled", "cancelled"):
        reasons.add("run_unfinished")
    elif status != "completed":
        errors.add("unknown_run_state")
    job["status"] = status if isinstance(status, str) else ""
    attempt, maximum = run.get("attempt"), run.get("max_attempts")
    if type(attempt) is not int or type(maximum) is not int or not 1 <= attempt <= maximum:
        errors.add("invalid_attempt")
    else:
        job.update(attempt=attempt, max_attempts=maximum)
    for flag, (blocking, reason) in FLAGS.items():
        value = run.get(flag)
        if type(issue.get(flag)) is not bool:
            errors.add("missing_issue_" + flag)
        elif issue[flag] is not value:
            errors.add("conflicting_" + flag)
            if issue[flag] is blocking:
                reasons.add(reason)
        if type(value) is not bool:
            errors.add("missing_" + flag)
        else:
            job["lifecycle"][flag] = value
            if value == blocking:
                reasons.add(reason)
    scratch = run.get("scratch_dirs")
    if not isinstance(scratch, list):
        errors.add("missing_scratch_dirs")
        scratch = []
    paths = [run.get("work_dir"), *scratch]
    # Unverified claims are private hints only. Never follow them on an unknown host.
    job["claims"] = [
        p
        for p in paths
        if isinstance(p, str)
        and p.isprintable()
        and any(Path(p).is_relative_to(root["root"]) for root in roots)
        and ".." not in Path(p).parts
    ]
    if not run.get("runtime_host"):
        errors.add("missing_runtime_host")
    elif any(r["host"] != run["runtime_host"] for r in roots):
        errors.add("runtime_host_mismatch")
    else:
        for value in paths:
            try:
                binding = _bind(value, roots)
                if binding not in job["paths"]:
                    job["paths"].append(binding)
            except (OSError, ValueError, IndexError, OverflowError):
                errors.add("unsafe_path")
    job["roots"] = sorted({p["volume"] for p in job["paths"]})
    job["reasons"] = reasons
    return job


def _issue_partition(run, runs, issues, reviews, roots):
    """Prove a separate namespace on an explicitly issue-partitioned worker."""
    system, = [r for r in roots if r["role"] == "system"]
    scratch, = [r for r in roots if r["role"] == "scratch"]
    if (len(roots) != 2 or run.get("status") != "running"
            or not all(_id(run.get(k)) for k in ("id", "workspace_id", "issue_id", "agent_id"))
            or run.get("runtime_host", system["host"]) != system["host"]
            or any(run.get(k) for k in ("retry", "pending", "handoff", "review_open"))):
        return False
    label = issues[run["issue_id"]]["identifier"]
    if not isinstance(label, str) or not re.fullmatch(r"[A-Z][A-Z0-9]*-[0-9]+", label):
        return False
    work = run["work_dir"]
    binding = _bind(work, [system])
    parent = Path(work).parent
    if parent == Path(system["root"]):
        return False
    # The marker may name the first task in a reused workspace. Match it to
    # the complete roster, never to a suffix in the directory name.
    fd = os.open(parent, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if (os.fstat(fd).st_ino != binding["lineage"][-2]
                or worker_roots.LinuxProbe().mount_id(fd) != system["identity"][0]):
            return False
        marker = os.open(".task_owner", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(marker, "rb") as stream:
            st = os.fstat(marker)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= 4096:
                return False
            owner = json.loads(stream.read(4097), object_pairs_hook=queue_core._unique)
    finally:
        os.close(fd)
    if not isinstance(owner, dict) or not _id(owner.get("task_id")):
        return False
    original = runs[owner["task_id"]]
    if (owner["workspace_id"] != run["workspace_id"] or _bind(work, [system]) != binding
            or any(original[k] != run[k] for k in ("issue_id", "runtime_id", "workspace_id", "work_dir"))):
        return False
    # Check every top-level partition through the pin. A stray file, alias
    # or nested mount makes this layout unsuitable for inferring claims.
    fd = os.open(".", os.O_DIRECTORY | os.O_RDONLY, dir_fd=scratch["fd"])
    try:
        names = os.listdir(fd)
    finally:
        os.close(fd)
    for name in names:
        if not re.fullmatch(r"[A-Z][A-Z0-9]*-[0-9]+\.[A-Za-z0-9_-]+", name):
            return False
        _bind(str(Path(scratch["root"]) / name), [scratch])
    for spec in reviews:
        target = issues[spec["issue_id"]]["identifier"]
        parts = Path(spec["path"]).relative_to(scratch["root"]).parts
        if (len(parts) < 2 or parts[0] not in names or parts[0].partition(".")[0] != target
                or target == label or runs[spec["run_id"]]["workspace_id"] != run["workspace_id"]):
            return False
    return True


def confirmation_scope(reviews, runs, issues, errors, *, issue_roots=None):
    """Fingerprint nominated histories and cross-issue claims on every complete roster."""
    issue_ids = {s["issue_id"] for s in reviews}
    runtime_ids = {s["runtime_id"] for s in reviews}
    target_runs = {s["run_id"] for s in reviews}
    paths = [Path(s["path"]) for s in reviews]
    relevant = {}
    for key, run in runs.items():
        selected = key in target_runs or run.get("issue_id") in issue_ids
        scratch = run.get("scratch_dirs")
        dirs = [run.get("work_dir"), *(scratch if isinstance(scratch, list) else [])]
        claims = [Path(x) for x in dirs if isinstance(x, str) and x.startswith("/")]
        shared = any(p.is_relative_to(q) or q.is_relative_to(p) for p in paths for q in claims)
        if selected or shared:
            relevant[key] = run
        if run.get("status") in {"completed", "cancelled", "canceled", "failed"} and not any(
            run.get(flag) is True for flag in ("retry", "pending", "handoff", "review_open")
        ):
            continue
        runtime = run.get("runtime_id")
        located = isinstance(scratch, list) and len(claims) == len(dirs)
        if issue_roots and runtime in runtime_ids and not selected and not shared:
            try:
                if "scratch_dirs" not in run:
                    located = _issue_partition(run, runs, issues, reviews, issue_roots)
                elif located:
                    for path in dirs:
                        _bind(path, issue_roots)
            except (KeyError, IndexError, TypeError, OSError, ValueError, RecursionError):
                located = False
        if (selected or shared or not _id(runtime)
                or run.get("status") not in {"queued", "pending", "scheduled", "running", "started", "in_progress"}
                or any(".." in q.parts for q in claims)
                or (runtime in runtime_ids and not located)):
            errors.add("unresolved_writer")
    scope = [relevant, {key: issues.get(key) for key in issue_ids}]
    if issue_roots:
        scope.append("issue-prefix-v1")
    return queue_core._digest(scope)


def collect(roots: list, client, clock, *, confirmations=None, issue_scratch=False) -> dict:
    """For confirmations the caller brackets hashing with two complete roster reads."""
    start = clock()
    errors = set()
    observations = [start]
    runs, issues, cursors, revision = _snapshot(client, errors, observations)
    jobs, holds = [], defaultdict(set)
    gaps = Counter()
    for key in sorted(runs):
        local = set()
        job = _job(runs[key], issues, roots, local)
        gaps.update(local)
        # Propagate writers and retry/handoff holds across the issue. A failed
        # past attempt or reassignment belongs to that attempt alone.
        holds[job["issue_id"] or key].update(job["reasons"] - {"run_unfinished", "assignment_changed"})
        if "unknown_run_state" in local:
            holds[job["issue_id"] or key].add("unknown_run_state")
        job["reasons"].update(local)
        jobs.append(job)
    if confirmations:
        revision = confirmation_scope(
            confirmations, runs, issues, errors, issue_roots=roots if issue_scratch else None
        )
    else:
        _, _, _, confirmed = _snapshot(client, errors, observations)
        if confirmed != revision:
            errors.add("changed_roster")
    for job in jobs:
        for binding in job["paths"]:
            try:
                if _bind(binding["path"], roots) != binding:
                    errors.add("changed_path")
            except (OSError, ValueError, IndexError, OverflowError):
                errors.add("changed_path")
    end = clock()
    if any(type(t) not in (int, float) or not end - MAX_CAPTURE_SECONDS <= t <= end for t in observations):
        errors.add("stale_evidence")
    for job in jobs:
        job["reasons"] = sorted(job["reasons"] | holds[job["issue_id"] or job["run_id"]] | errors)
    coverage = sorted(errors)
    errors.update(gaps)
    return {
        "jobs": jobs,
        "coverage": coverage,
        "summary": {
            "runs": len(jobs), "issues": len(issues),
            "statuses": dict(Counter(j["status"] for j in jobs)),
            "unverified_paths": len({p for j in jobs for p in j["claims"]
                                     if all(b["path"] != p for b in j["paths"])}),
            "field_gaps": dict(gaps),
        },
        "revision": revision if confirmations else queue_core._digest([revision, jobs, sorted(errors)]),
        "started_at": start,
        "captured_at": end,
        "cursors": cursors,
        "errors": sorted(errors),
    }
