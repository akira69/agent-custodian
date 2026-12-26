"""Owner-reviewed agent replies for an exact, independently reconstructed batch."""

import hashlib
import re
import sys
from datetime import datetime
from pathlib import Path

import multica_live
import queue_core
import worker_review
import worker_roots

MAX_AGE = 86400
WINDOW = 900


def require(ok):
    if not ok:
        raise ValueError("Incomplete or changed confirmation evidence")


def timestamp(value):
    dt = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
    require(dt.tzinfo is not None)
    return dt.timestamp()


def fetch(client, *args):
    data, warning = multica_live._request(client, [*args, "--output", "json"])
    require(not warning and isinstance(data, (dict, list)))
    return data


def connection(client):
    account = fetch(client, "user", "profile", "get")
    workspace = fetch(client, "workspace", "get")
    runtimes = fetch(client, "runtime", "list")
    require(
        isinstance(account, dict)
        and isinstance(workspace, dict)
        and isinstance(runtimes, list)
    )
    user, space = account["id"], workspace["id"]
    require(multica_live._id(user) and multica_live._id(space))
    return {
        "workspace_id": space,
        "owner_id": user,
        "linux_worker_support": sys.platform.startswith("linux"),
        "owned_online_runtimes": [
            r["id"]
            for r in runtimes
            if isinstance(r, dict)
            and r.get("workspace_id") == space
            and r.get("owner_id") == user
            and r.get("status") == "online"
            and multica_live._id(r.get("id"))
        ],
    }


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def issue(client, key, space):
    require(multica_live._id(key))
    record = fetch(client, "issue", "get", key)
    require(
        isinstance(record, dict)
        and record["id"] == key
        and record["workspace_id"] == space
        and record["status"] == "done"
        and record["blocked_by"] == []
        and record["blocking"] == []
    )
    history = fetch(client, "issue", "runs", key)
    require(
        isinstance(history, list)
        and history
        and all(
            isinstance(r, dict)
            and r["workspace_id"] == space
            and r["issue_id"] == key
            and r["status"] == "completed"
            and multica_live._id(r["id"])
            and multica_live._id(r["agent_id"])
            for r in history
        )
    )
    by_id = {r["id"]: r for r in history}
    require(len(by_id) == len(history))
    wake = fetch(client, "issue", "wakeup", "list", key)
    require(
        isinstance(wake, list)
        and all(
            isinstance(w, dict)
            and w["issue_id"] == key
            and w["enabled"] is False
            and w["disabled_at"]
            for w in wake
        )
    )
    require(fetch(client, "issue", "runs", key, "--active") == [])
    return record, by_id


def candidates(client, key, account):
    """Show only candidate fingerprints. An operator must read the actual messages."""
    record, runs = issue(client, key, account["workspace_id"])
    require(
        record["creator_type"] == "member"
        and record["creator_id"] == account["owner_id"]
    )
    comments = fetch(client, "issue", "comment", "list", key)
    require(isinstance(comments, list) and all(isinstance(c, dict) for c in comments))
    pins = []
    for c in comments:
        if c["author_type"] != "agent":
            continue
        run = runs[c["source_task_id"]]
        require(
            c["issue_id"] == key
            and c["author_id"] == run["agent_id"]
            and c["revision"] == 1
        )
        pins.append(
            {
                "comment": c["id"],
                "run": run["id"],
                "agent_id": c["author_id"],
                "sha256": digest(c["content"]),
            }
        )
    return {
        "discussion_id": key,
        "question_sha256": digest(record["description"]),
        "unreviewed_replies": pins,
    }


def live(config, batch, client, now):
    """Only exact owner-reviewed bytes count. Never infer consent from natural language."""
    account = connection(client)
    space, owner = config["workspace_id"], config["owner_id"]
    require(account["owner_id"] == owner and account["workspace_id"] == space)
    discussion = config["discussion_id"]
    record, runs = issue(client, discussion, space)
    require(
        record["creator_type"] == "member"
        and record["creator_id"] == owner
        and digest(record["description"]) == config["question_sha256"]
    )
    replies = config["replies"]
    require(
        isinstance(replies, list)
        and replies
        and all(isinstance(r, dict) for r in replies)
    )
    authors = {r["agent_id"] for r in replies}
    require(
        len(replies) == len(authors) == len(runs)
        and {r["run"] for r in replies} == runs.keys()
    )
    comments = fetch(client, "issue", "comment", "list", discussion)
    require(isinstance(comments, list) and all(isinstance(c, dict) for c in comments))
    by_id = {c["id"]: c for c in comments}
    require(
        len(by_id) == len(comments)
        and len({r["comment"] for r in replies}) == len(replies)
    )
    dates = []
    for pin in replies:
        c = by_id[pin["comment"]]
        run = runs[pin["run"]]
        require(
            c["issue_id"] == discussion
            and c["author_type"] == "agent"
            and c["author_id"] == run["agent_id"] == pin["agent_id"]
            and c["source_task_id"] == run["id"]
            and c["revision"] == 1
            and c["created_at"] == c["updated_at"]
            and digest(c["content"]) == pin["sha256"]
        )
        at = timestamp(c["created_at"])
        require(now - MAX_AGE < at <= timestamp(run["completed_at"]) <= now)
        dates.append(at)
    # Only an introductory owner message may precede the reviewed replies.
    for c in comments:
        if c["id"] not in {r["comment"] for r in replies}:
            require(
                c["author_type"] == "member"
                and c["author_id"] == owner
                and c["revision"] == 1
                and c["issue_id"] == discussion
                and timestamp(c["updated_at"]) < min(dates)
            )
    seen = set()
    for m in batch["members"]:
        require(
            m["runtime_id"] in account["owned_online_runtimes"]
            and m["issue_id"] != discussion
        )
        require(
            any(
                m["issue"] in line and m["run_id"] in line
                for line in record["description"].splitlines()
            )
        )
        source, history = issue(client, m["issue_id"], space)
        target = history[m["run_id"]]
        require(
            source["identifier"] == m["issue"]
            and source["project_id"] == m["project_id"]
            and source["assignee_id"] == target["agent_id"]
            and target["runtime_id"] == m["runtime_id"]
            and timestamp(source["updated_at"]) < min(dates)
        )
        for run in history.values():
            require(timestamp(run["completed_at"]) < min(dates))
            seen.add(run["agent_id"])
    require(seen == authors)
    return {"reviewed_agents": len(authors), "oldest_reply": min(dates)}


def approval(payload, token, now):
    issued = int(now)
    if token is not None:
        require(
            isinstance(token, str) and re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", token)
        )
        issued = int(token.split(".")[0])
    require(issued <= now < issued + WINDOW)
    batch = queue_core._digest(["multica-owner-confirmation-v1", issued, payload])
    require(token is None or token == f"{issued}.{batch}")
    return {
        "state": "confirmed" if token else "reviewed",
        "issued": issued,
        "expires": issued + WINDOW,
        "batch": batch,
    }


def recovery(profile, config, batch, activity):
    """Validate the independent reconstruction receipt, its archive and retained peer."""
    path = Path(config["receipt"])
    require(not worker_roots.overlaps(profile, path))
    proof = worker_review._private_json(path, config["sha256"])
    require(isinstance(proof, dict) and proof["version"] == 1)
    archive = Path(proof["archive"])
    require(not worker_roots.overlaps(profile, archive))
    queue_core._outside_repo(archive)
    queue_core._private(archive)
    with archive.open("rb") as f:
        archive_hash = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            archive_hash.update(chunk)
        require(archive_hash.hexdigest() == proof["sha256"])
    peer = config["retained"]
    require(isinstance(peer, dict))
    worker_review.validate(
        dict(profile, worker_reviews=[*profile["worker_reviews"], peer])
    )
    require(
        peer["path"] == proof["retained_peer"]
        and peer["sha256"] == proof["keeper_receipt_sha256"]
    )
    source = Path(peer["path"])
    (root,) = [r for r in profile["_worker_roots"] if Path(r["root"]) in source.parents]
    details = worker_review._private_json(Path(peer["receipt"]), peer["sha256"])
    catalog = worker_review._catalog(
        peer, {"run_id": peer["run_id"], "issue": details["issue"]}, profile
    )
    require(worker_review.compare(source, root, catalog, activity))
    checks = proof["checkouts"]
    require(
        isinstance(checks, list)
        and len(checks) == len(batch["members"])
        and all(isinstance(c, dict) for c in checks)
    )
    records = {c["source"]: c for c in checks}
    require(len(batch["members"]) == len(profile["worker_reviews"]))
    for m, spec in zip(batch["members"], profile["worker_reviews"]):
        r = records[m["checkout"]["path"]]
        receipt = worker_review._private_json(
            Path(spec["receipt"]), m["receipt_sha256"]
        )
        require(
            r["run_id"] == m["run_id"]
            and r["issue"] == m["issue"]
            and r["inventory"] is True
            and r["fsck"] is True
            and r["catalog_sha256"] == receipt["catalog_sha256"]
            and r["files"] == receipt["files"]
            and receipt["restored"] is True
        )


def assess(profile, batch, evidence, clock, client, activity):
    path = profile["_confirmations"]
    require(not worker_roots.overlaps(profile, path))
    queue_core._outside_repo(path)
    config = queue_core._read(path)
    require(
        "unreviewed_replies" not in config
        and config["members_sha256"] == queue_core._digest(batch["members"])
    )
    recovery(profile, config, batch, activity)
    facts = live(config, batch, client, clock())
    now = clock()
    require(
        0 <= now - evidence["started_at"] <= multica_live.MAX_CAPTURE_SECONDS
        and now < facts["oldest_reply"] + MAX_AGE
    )
    return approval([batch, config, facts], profile.get("_approve_release"), now)
