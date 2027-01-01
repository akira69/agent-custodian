"""Private review snapshots and single-use, evidence-bound cleanup approvals."""
import fnmatch
import hashlib
import importlib
import json
import os
import re
import stat
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

import inventory
import queue_accounting
import queue_batch
import queue_pressure
import queue_receipts
import recovery
import reporting
import run_archive
import storage_review
import worker_roots

ACTIONS = {
    "disk": {"retire-cache-file", "verify-dependencies", "quarantine", "update-agents", "restore-worktree", "restore-output"},
    "git": {"remove-local", "remove-remote", "remove-worktree", "restore-local", "restore-remote"},
    "archive": {"archive", "archive-directory", "restore-archive", "restore-directory", "retire"},
    "worker": set(),
}
REMOTE = {"remove-remote", "restore-remote"}
BUILD_MUTATIONS = {"quarantine", "retire-cache-file", "retire", "remove-worktree"}
PATH_LISTS = {"roots", "repositories", "generated_roots", "protected_paths", "managed_roots", "task_roots"}
LISTS = PATH_LISTS | {"github_repositories", "protected_branches"}
LIFETIME = 900


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def _private(path, directory=False):
    info = path.lstat()
    run_archive.check_windows_path(path)
    if (not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
            or (not directory and info.st_nlink != 1)
            or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
        raise ValueError(f"Expected private, user-owned path: {path}")


def _outside_repo(path):
    if path.absolute() != path.resolve():
        raise ValueError("Use a canonical path without links")
    for folder in path.parents:
        git = folder / ".git"
        # Some sandboxes supply an empty .git directory on every writable root.
        if (git.is_file() or git.is_symlink() or (git / "HEAD").exists()
                or ((folder / "HEAD").is_file() and (folder / "objects").is_dir())):
            raise ValueError("Keep private queue files outside repositories")
        if os.name == "posix" and folder.exists():
            st = folder.stat()
            if st.st_uid not in {0, os.getuid()} or (st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX):
                raise ValueError("Untrusted parent of private queue file")


def _read(path, default=None):
    try:
        _private(path)
    except FileNotFoundError:
        if default is None:
            raise
        return default
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise TypeError("Expected a JSON object")
    return data


def _write(path, value):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "data"
        with staged.open("x", encoding="ascii") as stream:
            os.chmod(staged, 0o600)
            stream.write(_json(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
        recovery._sync(path.parent)


def _text(value):
    return isinstance(value, str) and value and value.isprintable()


def _path(value):
    return _text(value) and Path(value).is_absolute() and ".." not in Path(value).parts


def load_profile(path):
    _outside_repo(path)
    profile = _read(path)
    if (profile.keys() - LISTS - {"version", "bases", "min_bytes", "multica", "archive", "directory_archives", "worker_roots", "cache_files", "dependency_rebuilds", "dependency_reviews", "build_reviews", "worker_reviews", "worker_release", "multica_connection", "worker_scratch_layout", "build_families", "monitor"}
            or type(profile.get("version")) is not int or profile["version"] != 1
            or type(profile.get("min_bytes", 0)) is not int or profile.get("min_bytes", 0) < 0
            or not isinstance(profile.get("multica", False), bool)):
        raise ValueError("Invalid queue profile, expected version 1 and known fields")
    if "build_reviews" in profile:
        import build_evidence
        build_evidence.validate(profile["build_reviews"])
    if "dependency_rebuilds" in profile:
        import dependency_rebuild
        dependency_rebuild.validate(profile["dependency_rebuilds"])
    if "dependency_reviews" in profile:
        import dependency_evidence
        dependency_evidence.validate(profile["dependency_reviews"])
    if "cache_files" in profile:
        import cache_evidence
        cache_evidence.validate(profile["cache_files"])
    if "multica_connection" in profile:
        import multica_setup
        multica_setup.validate(profile["multica_connection"])
    if "worker_roots" in profile:
        worker_roots.validate(profile["worker_roots"])
    if "worker_scratch_layout" in profile and (
        profile["worker_scratch_layout"] != "issue-prefix-v1" or not profile.get("worker_reviews")
        or sorted(r["role"] for r in profile.get("worker_roots", [])) != ["scratch", "system"]
    ):
        raise ValueError("Issue scratch layout requires nominated reviews and one system and scratch root")
    if "worker_reviews" in profile:
        import worker_review
        worker_review.validate(profile)
        if "multica_connection" in profile and any(
                r["runtime_id"] != profile["multica_connection"]["runtime_id"] for r in profile["worker_reviews"]):
            raise ValueError("Nominated runs must match the connected runtime")
    if "worker_release" in profile:
        import worker_release
        worker_release.validate(profile)
    for key in LISTS:
        values = profile.setdefault(key, [])
        check = _path if key in PATH_LISTS else _text
        if not isinstance(values, list) or not all(check(x) for x in values):
            raise ValueError(f"Invalid profile list: {key}")
    for name in profile["github_repositories"]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", name) or name.split("/")[1] in {".", ".."}:
            raise ValueError("Expected GitHub owner/repository")
    bases = profile.setdefault("bases", {})
    if not isinstance(bases, dict) or not all(_path(k) and _text(v) and not v.startswith("-") for k, v in bases.items()):
        raise ValueError("Invalid repository base branch map")
    if "archive" in profile:
        config = profile["archive"]
        if (not isinstance(config, dict) or config.keys() - {"mount", "export", "destination", "key_file", "independent_roots",
                                                               "key_recovery_confirmed", "historical_key_file"}
                or not all(_path(config.get(k)) for k in ("mount", "destination", "key_file"))
                or not _text(config.get("export")) or not isinstance(config.get("independent_roots", []), list)
                or not all(_path(x) for x in config.get("independent_roots", []))):
            raise ValueError("Invalid archive configuration")
        if "historical_key_file" in config and (
            not _path(config["historical_key_file"]) or config["historical_key_file"] == config["key_file"]
        ):
            raise ValueError("Expected a separate local historical archive key path")
        if "key_recovery_confirmed" in config:
            proof = config["key_recovery_confirmed"]
            if (not isinstance(proof, dict) or proof.keys() != {"key_id", "confirmed_at"}
                    or not isinstance(proof["key_id"], str) or not re.fullmatch("[0-9a-f]{64}", proof["key_id"])
                    or type(proof["confirmed_at"]) not in (int, float)
                    or not 0 < proof["confirmed_at"] <= time.time()):
                raise ValueError("Invalid owner confirmation of independent archive key recovery")
    if "directory_archives" in profile:
        import directory_evidence
        directory_evidence.validate(profile)
    if "build_families" in profile:
        import build_retention

        build_retention.validate(profile["build_families"],
                                 profile["roots"] + profile["repositories"] + profile["generated_roots"]
                                 + profile["task_roots"] + profile["managed_roots"])
    if "monitor" in profile:
        import scheduled_review

        scheduled_review.validate(profile["monitor"])
    return profile


def _owner(row):
    checkout = row.get("checkout")
    if (os.name != "posix" or row.get("owner_eligible") is not True
            or type(row.get("owner_uid")) is not int or row["owner_uid"] != os.getuid()
            or not _path(checkout) or Path(checkout).resolve() != Path(checkout)
            or Path(checkout).stat().st_uid != os.getuid()
            or not row.get("tip") or not row.get("inventory")):
        raise ValueError("Completion requires a personal checkout and current owner evidence")
    return _owner_evidence(row)


def _owner_evidence(row):
    # Completion can change the provider's assessment. Bind only to the underlying work.
    return _digest([row["checkout"], row["owner_uid"], row["tip"], row["inventory"]])


def owner_complete(profile, row):
    """Providers must still check active work, pins, dependencies and managed ownership."""
    try:
        key = _owner(row)
    except (ValueError, OSError):
        return False
    completed = _read(Path(profile["_state"]) / "completed.json", {})
    return completed.get(row["checkout"], {}).get("evidence") == key


def _finding(source, raw, profile):
    fields = ("kind", "name", "reason", "path", "group", "volume", "action")
    if (not isinstance(raw, dict) or not all(isinstance(raw.get(k), str) for k in fields)
            or raw.get("status") not in {"ready", "investigate", "keep", "unknown"}
            or not all(type(raw.get(k)) is int and raw[k] >= 0 for k in ("bytes", "savings"))
            or (raw["action"] and (raw["action"] not in ACTIONS[source] or raw["status"] != "ready"
                                   or not isinstance(raw.get("recovery"), str) or not raw["recovery"].strip()))
            or raw.keys() & {"id", "fingerprint", "provider", "deferred_until", "change"}):
        raise ValueError("Invalid provider finding")
    row = dict(raw, provider=source)
    identity = row.get("identity", [row["name"], row["path"]])
    row["id"] = _digest([source, row["kind"], identity])[:20]
    if row.get("owner_eligible") or row["action"]:
        reason = ""
        if row["action"] in REMOTE and not (profile["_github"] and profile["_remote"]):
            reason = "Remote changes require --github and --remote"
        if source == "git" and any(fnmatch.fnmatchcase(row["name"], p) for p in profile["protected_branches"]):
            reason = "Protected branch"
        # This path is historical receipt metadata. Preview and apply pin
        # restore-directory's independently selected, protected destination.
        if row["path"] and row["action"] != "restore-directory":
            path = Path(row["path"]).resolve()
            holds = profile["protected_paths"] + profile["managed_roots"] + [profile["_state"]]
            if any(path.is_relative_to(p) or p.is_relative_to(path) for p in map(Path.resolve, map(Path, holds))):
                reason = "Protected or managed path"
        if reason:
            row.update(status="keep", reason=reason, action="", savings=0, owner_eligible=False)
    retention = profile.get("_build_retention")
    if retention and row["path"] and (source != "git" or row["action"] == "remove-worktree"):
        protection = retention.inspect(row["path"])
        if protection:
            row["build_retention"] = protection
            if protection["decision"] == "protect" and row["action"] in BUILD_MUTATIONS:
                row.update(status="keep", reason="Build retention: " + ", ".join(protection["reasons"]),
                           action="", savings=0, owner_eligible=False)
    row["fingerprint"] = _digest(row)
    return row


def _expire_reviews(root, items, partial):
    """Invalidate observed changes even when an unrelated source failed."""
    completed = _read(root / "completed.json", {})
    deferred = _read(root / "deferred.json", {})
    previous = len(completed)
    fingerprints = {}
    for row in items:
        fingerprints[row["id"]] = row["fingerprint"]
        checkout = row.get("checkout")
        if (isinstance(checkout, str) and checkout in completed
                and {"tip", "inventory", "owner_uid"} <= row.keys()
                and completed[checkout]["evidence"] != _owner_evidence(row)):
            del completed[checkout]
    if len(completed) != previous:
        _write(root / "completed.json", completed)
    now = time.time()
    keep = {key: hold for key, hold in deferred.items()
            if hold["until"] > now and (fingerprints.get(key) == hold["fingerprint"]
                                        or (partial and key not in fingerprints))}
    if keep != deferred:
        _write(root / "deferred.json", keep)


def _collect(profile):
    # Reuse disk discovery only within this refresh, never across previews or into apply.
    profile = dict(profile, _scan_cache=profile.get("_review_cache", {}))
    specs = profile.get("worker_roots", [])
    if specs:
        profile["managed_roots"] = profile["managed_roots"] + [spec["path"] for spec in specs]
    if specs and profile.get("_multica_live"):
        try:
            with ExitStack() as pins:
                roots = []
                for spec in specs:
                    root, fd = pins.enter_context(worker_roots.pinned(spec))
                    roots.append(dict(root, fd=fd))
                worker_roots.check_disjoint(roots)
                profile["_worker_roots"] = roots
                items, sources = _providers(profile)
        except (OSError, ValueError, IndexError, OverflowError) as exc:
            reason = str(exc) if isinstance(exc, worker_roots.Hold) else "root_unavailable_or_unsafe"
            items, sources = [], {"worker": {"at": time.time(), "error": reason}}
    else:
        items, sources = _providers(profile)
    _expire_reviews(Path(profile["_state"]), items, any(s["error"] for s in sources.values()))
    return items, sources


def _providers(profile):
    import build_retention

    state = Path(profile["_state"]).parents[1]
    profile = dict(profile, _build_retention=build_retention.Snapshot(state, profile.get("build_families", [])))
    items, sources = [], {}
    for source in ACTIONS:
        if source == "worker" and not profile.get("_multica_live"):
            continue
        error = ""
        try:
            provider = importlib.import_module("queue_" + source)
            result = provider.scan(profile, github=profile["_github"]) if source == "git" else provider.scan(profile)
            if not isinstance(result, list):
                raise TypeError("Expected a list of findings")
            rows = [_finding(source, row, profile) for row in result]
            if len({r["id"] for r in rows}) != len(rows):
                raise ValueError("Duplicate finding identity")
            if any(row.get("incomplete") for row in rows):
                error = "Incomplete evidence"
                if source == "disk":
                    gaps = queue_pressure.coverage_gaps(rows)
                    if gaps:
                        error = queue_pressure.gap_summary(gaps)
            items.extend(rows)
        except Exception as exc:  # noqa: BLE001 - isolate provider failures and retain last good inventory.
            error = f"{type(exc).__name__}: {exc}"
        sources[source] = {"at": time.time(), "error": error}
        if source == "worker":
            sources[source].update(profile["_scan_cache"].get("worker", {}))
    # A live preview is valid only for the same lifecycle evidence. Keep capture
    # times in sources, outside the approval fingerprint.
    if "worker" in sources and not sources["worker"]["error"]:
        for row in items:
            if row["action"]:
                revision = sources["worker"].get("revision")
                if not revision:
                    sources["worker"]["error"] = "Missing worker revision"
                    break
                row["worker_revision"] = revision
                row["fingerprint"] = _digest([row["fingerprint"], revision])
    return items, sources


def _totals(rows):
    volumes = {}
    for row in rows:
        if row["volume"]:
            volume = volumes.setdefault(row["volume"], {"bytes": 0, "savings": 0})
            for field in volume:
                volume[field] += row[field]
    return {"branches": sum("branch" in r["kind"] for r in rows),
            "savings": sum(r["savings"] for r in rows), "volumes": volumes}


def _scan(root, profile, scope, opts=None):
    last = _read(root / "last-good.json", {})
    previous = {r["id"]: r["fingerprint"] for r in last.get("items", [])}
    cache = {}
    if profile.get("dependency_rebuilds"):
        cache["journals"] = list(_journals(root))
    items, sources = _collect(dict(profile, _review_cache=cache, _storage_review=True))
    deferred = _read(root / "deferred.json", {})
    now = time.time()
    partial = any(s["error"] for s in sources.values())
    for row in items:
        if partial:
            row.update(action="", savings=0)
            if row["status"] == "ready":
                row.update(status="unknown", reason="Incomplete scan. Refresh failed sources before preview.")
        old = previous.get(row["id"])
        row["change"] = "new" if old is None else "unchanged" if old == row["fingerprint"] else "changed"
        hold = deferred.get(row["id"], {})
        if not partial and hold.get("fingerprint") == row["fingerprint"] and hold["until"] > now:
            row["deferred_until"] = hold["until"]
    items.sort(key=lambda r: (bool(r.get("deferred_until")), r["change"] == "unchanged", -r["savings"], r["id"]))
    reviews = queue_accounting.review(items, sources, cache, partial)
    # Legacy queue allocation charts use bytes, not logical size. Apply the
    # same per-identity rollup to nested worker checkouts in every view.
    allocations = {row["id"]: row["allocated"] for row in reviews}
    for item in items:
        if item["kind"] in {"worker-checkout", "worker-review"}:
            item["logical_bytes"], item["bytes"] = item["bytes"], allocations[item["id"]]
    report = dict(version=1, **scope, scanned_at=now, last_good=last.get("scanned_at") if partial else now,
                  partial=partial, sources=sources, items=items, totals=_totals(items),
                  protected_paths=profile["protected_paths"], protected_branches=profile["protected_branches"])
    report["coverage_gaps"] = queue_pressure.coverage_gaps(i for i in items if i["provider"] == "disk")
    report["scan_id"] = uuid.uuid4().hex
    report["receipts"] = [queue_receipts.summary(r) for r in cache.get("journals", _journals(root))]
    report["review"] = reviews
    report["totals"]["review"] = queue_accounting.summarize(report["review"])
    report["storage_review"] = storage_review.build(report, profile, cache)
    queue_pressure.augment(report, cache, profile, opts)
    _write(root / "current.json", report)
    if not partial:
        _write(root / "last-good.json", report)
    return report


def _select(profile, expected, ids, action):
    rows, sources = _collect(profile)
    if any(s["error"] for s in sources.values()):
        raise ValueError("Incomplete refresh, run a new scan")
    fresh = {row["id"]: row for row in rows}
    previous = {row["id"]: row["fingerprint"] for row in expected}
    selected = []
    for key in ids:
        row = fresh.get(key)
        if not row or previous.get(key) != row["fingerprint"]:
            raise ValueError(f"Missing or changed evidence for {key}")
        if action and (row["action"] != action or row["status"] != "ready"):
            raise ValueError(f"Unavailable action for {key}")
        selected.append(row)
    return selected


def _preflight(profile, scope, expected, ids, action, cache=None, choices=None):
    if cache is None:
        cache = {}
    rows = _select(dict(profile, _review_cache=cache), expected, ids, action)
    if action in {"archive-directory", "restore-directory"}:
        _directory_choices(profile, rows, action, choices or {})
    proof = queue_batch.validate(rows, dict(cache, scope=scope, host=queue_batch.host()), action)
    if _digest(load_profile(Path(scope["profile"]))) != scope["profile_digest"]:
        raise ValueError("Changed profile")
    return rows, proof


def _directory_choices(profile, rows, action, choices):
    from directory_archive import plan_restore

    for row in rows:
        choice = choices.get(row["id"], {})
        if action == "archive-directory":
            row["archive_id"] = choice["archive_id"]
        else:
            destination = Path(choice["destination"])
            row.update(destination=str(destination), restore_mode=choice["restore_mode"],
                       destination_parent=plan_restore(profile, row, destination))


def _preview_choices(opts, nonce):
    destinations = getattr(opts, "destination", None)
    portable = getattr(opts, "portable", False)
    if opts.action == "archive-directory" and destinations is None and not portable:
        return {key: {"archive_id": _digest([nonce, key])[:32]} for key in opts.ids}
    if opts.action == "restore-directory":
        if not destinations or len(destinations) != len(opts.ids):
            raise ValueError("Choose one --destination for each restore-directory ID, in order")
        return {key: {"destination": str(path), "restore_mode": "portable" if portable else "exact"}
                for key, path in zip(opts.ids, destinations)}
    if destinations is not None or portable:
        raise ValueError("Destination and portable mode apply to restore-directory previews")
    return {}


def _journals(root):
    for path in sorted(root.glob("action-*.json")):
        data = _read(path)
        if data.get("version") == 1:
            if path.name != f"action-{data['receipt_id']}.json":
                raise ValueError("Receipt identity mismatch")
            yield data
        elif any(item.get("status") in {"started", "failed"} for item in data.values()):
            # Historical receipts did not record ordered membership or an explicit intent state.
            yield {"receipt_id": path.stem[7:], "action": "legacy",
                       "outcomes": [{"state": "uncertain"}], "members": [], "confirmed_reclaimed": 0}


def _reconciliation(root, created):
    for journal in _journals(root):
        states = {o["state"] for o in journal["outcomes"]}
        if "uncertain" in states or states == {"complete", "untouched"}:
            digest = journal["receipt_id"]
            ack = _read(root / f"reconciled-{digest}.json", {})
            if ack.get("journal") != _digest(journal) or ack["at"] >= created:
                raise ValueError(f"Inspect and reconcile receipt {digest}, then scan again")


def _receipt_command(root, opts):
    if not re.fullmatch("[0-9a-f]{64}", opts.receipt):
        raise ValueError("Invalid receipt ID")
    journal = next((r for r in _journals(root) if r["receipt_id"] == opts.receipt), None)
    if not journal:
        raise ValueError("Receipt unavailable")
    if opts.operation == "receipt":
        return queue_receipts.redacted(journal) if opts.redacted else journal
    states = {o["state"] for o in journal["outcomes"]}
    if not opts.inspected or ("uncertain" not in states and states != {"complete", "untouched"}):
        raise ValueError("Inspect an interrupted batch before reconciliation")
    ack = {"at": time.time(), "journal": _digest(journal)}
    _write(root / f"reconciled-{opts.receipt}.json", ack)
    return {"inspected": opts.receipt, "scan_required": True}


def _apply(root, profile, scope, opts):
    if not re.fullmatch("[0-9a-f]{64}", opts.approve):
        raise ValueError("Invalid approval digest")
    plan = _read(root / f"preview-{opts.approve}.json")
    if (_digest(plan) != opts.approve or plan["action"] != opts.action
            or opts.ids != [r["id"] for r in plan["items"]]
            or any(plan["scope"].get(k) != scope.get(k) for k in ("profile", "github", "remote", "multica_live"))
            or plan.get("expires") != plan["created"] + LIFETIME or not plan.get("proof") or not plan.get("scan_id")
            or not plan["created"] <= time.time() <= plan["expires"]):
        raise ValueError("Approval mismatch or expired preview")
    receipt = root / f"action-{opts.approve}.json"
    if os.path.lexists(receipt):
        raise ValueError("Already attempted, scan and preview again")
    _reconciliation(root, plan["created"])
    batch = dict(plan, digest=opts.approve)
    outcomes = [{"id": m["id"], "volume": m["location"]["volume"], "state": "untouched"}
                for m in plan["proof"]["members"]]
    measurements = None
    results = {}

    def persist():
        data = queue_receipts.record(batch, outcomes, measurements.volumes if measurements else {})
        _write(receipt, data)
        return data

    def stage(size, recovery_record=None):
        if recovery_record:
            outcome.update(recovery_id=recovery_record["id"], files=recovery_record["files"])
        measurements.staged(size)
        persist()

    def revalidate_profile():
        if _digest(load_profile(Path(scope["profile"]))) != scope["profile_digest"]:
            raise ValueError("Changed profile")

    def archive_progress(**fields):
        outcome.update(fields)
        persist()

    choices = {row["id"]: row for row in plan["items"]}
    for index, key in enumerate(opts.ids):
        outcome = outcomes[index]
        try:
            if plan["scope"] != scope:
                raise ValueError("Changed profile")
            # Refresh the full batch before the first mutation. Later refreshes
            # may omit completed members only, never change a retained copy.
            cache = {}
            pending, proof = _preflight(profile, scope, plan["items"], opts.ids[index:], opts.action, cache, choices)
            expected = plan["proof"]
            if proof["host"] != expected["host"] or proof["revision"] != expected["revision"]:
                raise ValueError("Changed batch host or lifecycle evidence")
            for offset, member in enumerate(proof["members"], index):
                if member != expected["members"][offset]:
                    raise ValueError(f"Changed source or recovery evidence for {member['id']}")
            row = pending[0]
            if not plan["created"] <= time.time() <= plan["expires"]:
                raise ValueError("Expired preview")
            if index == 0:
                measurements = queue_receipts.Measurements(plan, profile, cache.get("measurements", {}))
            provider = importlib.import_module("queue_" + row["provider"])
            # This persisted state is also the recovery decision after a hard exit.
            outcome.update(state="uncertain", started=time.time())
            persist()
            # The worker revision was compared both in _select and against the proof.
            # Direct providers compare only fields that their own scan can reproduce.
            item = dict(row)
            item.pop("worker_revision", None)
            if opts.action not in BUILD_MUTATIONS:
                item.pop("build_retention", None)
            active = dict(profile, _queue_actions=True, _expires=plan["expires"],
                          _staging=stage, _archive_progress=archive_progress, _revalidate=revalidate_profile)
            if profile.get("worker_roots"):
                active["managed_roots"] = profile["managed_roots"] + [r["path"] for r in profile["worker_roots"]]
            if not plan["created"] <= time.time() <= plan["expires"]:
                raise ValueError("Expired preview")
            result = provider.apply(item, active) or {}
            measurements.update()
        except Exception as exc:
            outcome.update(error=type(exc).__name__, stopped=time.time())
            if measurements and outcome["state"] == "uncertain":
                measurements.update()
            journal = persist()
            if not results and outcome["state"] == "untouched":
                raise
            results[key] = {"status": "failed", "error": type(exc).__name__}
            break
        outcome.update(state="complete", completed=time.time(), result=result)
        results[key] = {"status": "complete", "result": result}
        journal = persist()
    return dict(queue_receipts.summary(journal), results=results,
                failed=any(o["state"] != "complete" for o in outcomes))


def _review(root, profile, scope, opts):
    if len(set(opts.ids)) != len(opts.ids):
        raise ValueError("Select each ID once")
    if opts.operation == "apply":
        return _apply(root, profile, scope, opts)
    report = _read(root / "current.json")
    if (report["partial"] or report.get("multica_live", False) != profile["_multica_live"]
            or any(report.get(k) != v for k, v in scope.items())):
        raise ValueError("Run a complete scan with matching profile and flags")
    if opts.operation == "preview":
        if not report.get("scan_id"):
            raise ValueError("Run a fresh scan before preview")
        _reconciliation(root, report["scanned_at"])
        nonce = uuid.uuid4().hex
        choices = _preview_choices(opts, nonce)
        items, proof = _preflight(profile, scope, report["items"], opts.ids, opts.action, choices=choices)
        created = time.time()
        plan = {"scope": scope, "scan_id": report["scan_id"], "created": created, "expires": created + LIFETIME, "nonce": nonce,
                "action": opts.action, "items": items, "totals": _totals(items), "proof": proof}
        digest = _digest(plan)
        reporting._publish(root / f"preview-{digest}.json", _json(plan))
        return dict(plan, digest=digest)
    items = _select(profile, report["items"], opts.ids, None)
    if opts.operation == "complete":
        target = root / "completed.json"
        entries = _read(target, {})
        for row in items:
            entries[row["checkout"]] = {"evidence": _owner(row), "at": time.time()}
    else:
        if not 1 <= opts.days <= 365:
            raise ValueError("Defer for 1 to 365 days")
        target = root / "deferred.json"
        entries = _read(target, {})
        for row in items:
            entries[row["id"]] = {"fingerprint": row["fingerprint"], "until": time.time() + 86400 * opts.days}
    _write(target, entries)
    return {"recorded": opts.ids, "operation": opts.operation}


def run(opts, state):
    path = opts.profile.absolute()
    profile = load_profile(path)
    scope = {"profile": str(path), "profile_digest": _digest(profile), "github": opts.github, "remote": opts.remote}
    profile["_multica_live"] = getattr(opts, "multica_live", False)
    if profile["_multica_live"]:
        scope["multica_live"] = True
    if getattr(opts, "approve_release", None) is not None and not getattr(opts, "confirmations", None):
        raise ValueError("--approve-release requires --confirmations")
    if getattr(opts, "confirmations", None):
        if (not profile["_multica_live"] or not profile.get("worker_reviews") or opts.volume or opts.details
                or opts.release_request or "worker_release" in profile):
            raise ValueError("Use --confirmations alone with a full nominated live scan")
        profile["_confirmations"] = opts.confirmations.absolute()
        profile["_approve_release"] = opts.approve_release
        inventory.guard_multica(state, profile["_confirmations"])
    if getattr(opts, "release_request", None):
        if (not profile["_multica_live"] or not profile.get("worker_reviews")
                or "worker_release" in profile or opts.volume or opts.details):
            raise ValueError("Use --release-request with a full, unsigned, nominated live scan")
        profile["_release_request"] = opts.release_request.absolute()
        inventory.guard_multica(state, profile["_release_request"])
    queue = state / "queue"
    root = queue / _digest(str(path))[:24]
    _outside_repo(root / "current.json")
    inventory.guard_multica(state, root)
    recovery._directory(root, create=True)
    _private(queue, directory=True)
    _private(root, directory=True)
    profile.update(_state=str(root), _github=opts.github, _remote=opts.remote, _queue_actions=True)
    with recovery.claim(queue, [queue], operation=opts.operation):
        if opts.operation in {"receipt", "reconcile"}:
            return _receipt_command(root, opts)
        if opts.operation == "scan":
            return _scan(root, profile, scope, opts)
        return _review(root, profile, scope, opts)
