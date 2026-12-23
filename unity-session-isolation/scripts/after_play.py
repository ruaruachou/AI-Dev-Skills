"""Persistent, reviewed Unity imports. Dispatch a single hidden worker per project."""
from __future__ import annotations

import difflib
import itertools
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
import zipfile

import unity_sessions as u
from unity_sessions import check, editor_gate

ACTIVE = {"queued", "writing", "import", "checking", "cleanup"}
POLL = 6


def folder(main):
    p = u.control(main) / "queue"
    u.plain(p)
    return p


def save(main, job):
    key = job["id"]
    check(re.fullmatch("[a-f0-9]{32}", key), "invalid job key")
    job["updated"] = time.time()
    u.atomic(folder(main) / (key + ".json"), u.encode(job))


def jobs(main):
    result = []
    for path in folder(main).glob("*.json"):
        check(u.plain(path, single=True), "job is missing")
        job = u.read_json(path)
        check(job["source"] == str(main) and path.stem == job["id"], "mismatched job")
        result.append(job)
    return sorted(result, key=lambda j: j["created"])


def summary(j):
    return {k: j[k] for k in ("slot", "id", "state", "detail", "backup", "updated", "import_result")
            if k in j}


def report(main):
    active, past = [], []
    for j in jobs(main):
        (active if j["state"] in ACTIVE else past).append(summary(j))
    path = folder(main) / "worker"
    info = u.read_json(path) if u.plain(path, single=True) else {}
    return {"queue": active, "recent": past[-5:],
            "worker": dict(pid=info.get("pid"), last_seen=info.get("beat"),
                           fresh=bool(active and info.get("beat", 0) > time.time() - 90))}


def check_free(main, lease):
    for j in jobs(main):
        if j["lease"] == lease["id"] and j["state"] in ACTIVE:
            raise u.Blocked("pending automatic merge; inspect status or cancel before editing")


def cancel(main, lease):
    for j in jobs(main):
        if j["lease"] == lease["id"] and j["owner"] == lease["owner"] and j["state"] == "queued":
            j.update(state="cancelled", detail="No changes applied. Copy retained.")
            save(main, j)
            return summary(j)
    raise u.Blocked("no cancellable pending merge")


def launch(main):
    """Called under exclusive(). A new token retires a prior worker at its next poll."""
    check(any(j["state"] in ACTIVE for j in jobs(main)), "nothing pending")
    token = uuid.uuid4().hex
    script = Path(__file__).resolve()
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   close_fds=True, cwd=str(script.parent))
    if os.name == "nt":
        options.update(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
    else:
        options.update(start_new_session=True)
    proc = subprocess.Popen([sys.executable, "-B", str(script), str(main), token], **options)
    u.atomic(folder(main) / "worker", u.encode(dict(token=token, pid=proc.pid, beat=0)))
    return {"worker_pid": proc.pid, "verify": "status"}


def variants(main, mine, changes, peers):
    """Only a pre-reviewed specific second file hash can substitute for a clean base."""
    from reviewed_lines import combine
    candidates, preview = [], []
    by_name = {c["path"]: c for c in changes}
    remaining = set(peers)
    for other in u.leases(main):
        if other[0] == mine[0]:
            continue
        edits, conflicts, key = u.compare(main, *other)
        if key not in remaining:
            continue
        check(not conflicts, "peer plan already has conflicts")
        remaining.remove(key)
        for edit in edits:
            name = edit["path"]
            if name not in by_name:
                continue
            c = by_name[name]
            check(name.endswith(".cs") and c["before"] and c["before"] == edit["before"]
                  and c["after"] and edit["after"], "only shared C# edits can have alternatives")
            original = (main / name).read_bytes()
            src = (mine[2] / name).read_bytes()
            peer = (other[2] / name).read_bytes()
            check([u.hash_data(x) for x in (original, src, peer)] ==
                  [c["before"], c["after"], edit["after"]], "file changed during preview")
            try:
                out = combine(original, src, peer)
            except ValueError as exc:
                raise u.Blocked(f"overlap in {name}: {exc}") from exc
            candidates.append(dict(path=name, live=edit["after"], result=u.hash_data(out)))
            diff = difflib.unified_diff(src.decode("utf-8-sig").splitlines(),
                                        out.decode("utf-8-sig").splitlines(), n=1, lineterm="")
            preview.append(dict(path=name, peer=key, added_to_proposal=list(diff)))
    check(not remaining, "peer plan missing or changed")
    return candidates, preview


def prepare(main, mine, args):
    slot, lease, work = mine
    changes, conflicts, digest = u.compare(main, *mine)
    check(not conflicts and changes, f"no clean delta to queue, conflicts: {conflicts}")
    candidates, patches = variants(main, mine, changes, args.peer) if args.peer else ([], [])
    review = u.hash_data(u.encode([digest, sorted(args.peer), candidates]))
    if args.action == "plan":
        return dict(**u.preview(changes, conflicts, digest), review=review, alternatives=patches)
    check(args.plan == digest, "changed plan; review current diff")
    check(not args.peer or args.review == review, "review exact C# alternatives first")
    check(args.allow_delete or all(c["after"] for c in changes), "deletions require --allow-delete")
    check(editor_gate.state(work) == "closed", "close the reviewed copy before queueing")
    check_free(main, lease)
    job = dict(id=uuid.uuid4().hex, created=time.time(), source=str(main), slot=slot.name,
               owner=lease["owner"], lease=lease["id"], plan=digest, changes=changes,
               local=u.hash_data(u.encode(u.snapshot(work, lease))), candidates=candidates,
               allow_delete=args.allow_delete, state="queued", detail="Waiting for idle editor")
    save(main, job)
    return dict(**summary(job), **launch(main))


def owned(main, j):
    for slot, lease, work in u.leases(main):
        if (lease["id"], slot.name, lease["owner"]) == (j["lease"], j["slot"], j["owner"]):
            return slot, lease, work
    raise u.Blocked("the approved lease is no longer present")


def validate(main, j, mine):
    slot, lease, work = mine
    check(editor_gate.state(work) == "closed", "copy was reopened, review again")
    local = u.snapshot(work, lease)
    check(u.hash_data(u.encode(local)) == j["local"], "copy changed after review")
    base = u.read_json(slot / "base.json")
    expected = [dict(path=n, before=base.get(n), after=local.get(n))
                for n in sorted(base.keys() | local.keys()) if base.get(n) != local.get(n)]
    check(expected == j["changes"] and j["plan"] == u.hash_data(u.encode([lease["id"], expected])),
          "the reviewed plan or baseline changed")
    check(j["allow_delete"] or all(c["after"] for c in expected), "unapproved deletion")
    live = u.snapshot(main)
    delta, overrides = [], {}
    for c in expected:
        name = c["path"]
        current = live.get(name)
        if current == c["before"]:
            delta.append(c)
            continue
        approved = [a["result"] for a in j["candidates"]
                    if a["path"] == name and a["live"] == current]
        check(approved and name.endswith(".cs") and current, f"main changed: {name}")
        from reviewed_lines import combine
        check(u.plain(slot / "base.zip", single=True), "missing ancestor")
        with zipfile.ZipFile(slot / "base.zip") as z:
            ancestor = z.read(name)
        check(u.hash_data(ancestor) == c["before"], "wrong ancestor")
        data = combine(ancestor, (work / name).read_bytes(), (main / name).read_bytes())
        check(u.hash_data(data) in approved, "combined result differs from reviewed file")
        overrides[name] = data
        delta.append(dict(path=name, before=current, after=u.hash_data(data)))
    return delta, overrides

def advance(main, j):
    """Run under the project lock. Never resume a write that may have partly completed."""
    if j["state"] == "writing":
        raise u.Blocked("interrupted write, inspect backup before retrying")
    mine = owned(main, j)
    slot, lease, work = mine
    if j["state"] == "queued":
        delta, overrides = validate(main, j, mine)
        if editor_gate.state(main) not in u.SAFE:
            return

        def before_write(journal):
            j.update(state="writing", backup=str(journal), applied=delta)
            save(main, j)

        u.commit(main, work, lease, delta, overrides, before_write)
        j.update(state="import", detail="Written and verified. Awaiting safe Unity import.")
        save(main, j)
        return
    if j["state"] in ("import", "checking"):
        import post_import
        previous = j.get("import_result", {})
        if j["state"] == "import":
            # If a worker dies during a mutating call, do not send the same call blindly.
            j.update(state="checking", import_result=dict(state="failed", detail="Interrupted import"))
            save(main, j)
        elif previous.get("state") == "failed":
            raise u.Blocked("interrupted import; verify the editor")
        result = post_import.step(main, previous)
        j.update(import_result=result, detail=result["detail"])
        j["state"] = {"wait":"import", "checking":"checking", "done":"cleanup",
                      "failed":"import_failed", "closed":"cleanup"}[result["state"]]
        save(main, j)
        return
    if j["state"] == "cleanup":
        check(u.hash_data(u.encode(u.snapshot(work, lease))) == j["local"],
              "copy changed after merge; retain it")
        for diff in j["applied"]:
            check(u.actual(main, diff["path"]) == diff["after"], "main changed since merge")
        # Only the precise, verified alternatives can differ from the original proposal.
        unmerged, _, _ = u.compare(main, *mine)
        permitted = {c["path"] for c in j["candidates"]}
        check(all(c["path"] in permitted for c in unmerged), "unmerged work after import")
        u.cleanup(main, slot, lease, work)
        j.update(state="done", detail=j["import_result"]["detail"])
        save(main, j)


def next_job(pending):
    """Keep writes and imports together. Prefer orders that preserve reviewed combinations."""
    for j in pending:
        if j["state"] != "queued":
            return j
    check(len(pending) <= 3, "unexpected number of active leases")

    def score(order):
        # Compare only previously reviewed hashes here. validate() still checks
        # the actual project, work copy and combined file before writing.
        seen = {}
        count = 0
        for job in order:
            proposed = {}
            for c in job["changes"]:
                path = c["path"]
                current = seen.get(path, c["before"])
                if current == c["before"]:
                    proposed[path] = c["after"]
                    continue
                matches = [a for a in job["candidates"]
                           if a["path"] == path and a["live"] == current]
                if not matches:
                    break
                proposed[path] = matches[0]["result"]
            else:
                count += 1
                seen.update(proposed)
        return count

    # At most six orders. With equal scores retain the original queue order.
    return max(itertools.permutations(pending), key=score)[0]


def tick(main, token, stable):
    marker = folder(main) / "worker"
    with u.exclusive(main):
        record = u.read_json(marker)
        if record.get("token") != token:
            return False
        pending = [j for j in jobs(main) if j["state"] in ACTIVE]
        if not pending:
            marker.unlink()
            return False
        if time.time() - record.get("beat", 0) >= 25:
            record.update(beat=time.time(), pid=os.getpid())
            u.atomic(marker, u.encode(record))
        if not stable:
            return True
        # Finish imports before processing the next plan.
        j = next_job(pending)
        try:
            advance(main, j)
        except Exception as exc:
            if j["state"] == "queued" and str(exc).startswith("main is no longer idle"):
                return True
            kind = {"cleanup":"merged_retained", "checking":"import_failed",
                    "import":"import_failed", "writing":"inspect_backup"}.get(j["state"], "review")
            j.update(state=kind, detail=str(exc))
            save(main, j)
    return True


def worker(main, token):
    prior = None
    while True:
        current = editor_gate.state(main)
        stable = prior == current and current in u.SAFE
        if not tick(main, token, stable):
            return
        prior = current
        time.sleep(2 if stable else POLL)


if __name__ == "__main__":
    # Make the CLI and worker share the same module and exception identities.
    target = u.project_root(sys.argv[1])
    try:
        worker(target, sys.argv[2])
    except Exception as exc:
        u.atomic(folder(target) / "last-worker-error.txt", str(exc).encode("utf-8"))
        raise
