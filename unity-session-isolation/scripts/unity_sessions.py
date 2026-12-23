"""Isolate Unity work in three exclusive, real copies. No Unity project plugin required."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
import uuid
import zipfile

import editor_gate

if __name__ == "__main__":
    sys.modules["unity_sessions"] = sys.modules[__name__]

ROOTS = ("Assets", "Packages", "ProjectSettings")
SETTINGS = "ProjectSettings/ProjectSettings.asset"
MARKER = ".unity-session.json"
SAFE = {"edit", "closed"}


class Blocked(Exception):
    pass


def check(ok, message):
    if not ok:
        raise Blocked(message)


def hash_data(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + uuid.uuid4().hex + "~")
    try:
        with tmp.open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def plain(path, *, single=False):
    """Reject dangling links, junctions and special files before following them."""
    try:
        item = path.lstat()
    except FileNotFoundError:
        return False
    check(not stat.S_ISLNK(item.st_mode) and not getattr(item, "st_file_attributes", 0) & 0x400,
          f"link or reparse point: {path}")
    check(stat.S_ISDIR(item.st_mode) or stat.S_ISREG(item.st_mode), f"special file: {path}")
    if single and stat.S_ISREG(item.st_mode):
        check(item.st_nlink == 1, f"hard link: {path}")
    return True


def files(folder, single=False):
    for p in folder.iterdir():
        check(plain(p, single=single), f"file disappeared: {p}")
        if p.is_dir():
            yield from files(p, single)
        else:
            yield p


def identity(data, lease, *, undo=False):
    """Different persistentDataPath and PlayerPrefs on desktop, starting at first launch."""
    for key, new in lease["isolated"].items():
        pattern = re.compile(rb"^  " + key.encode() + rb": *([^\r\n]*)", re.M)
        found = pattern.findall(data)
        check(len(found) == 1, f"unsupported PlayerSettings field: {key}")
        value = found[0].decode("utf-8")
        if undo:
            check(value.strip('"') == new, f"copy identity changed: {key}")
            target = lease["original"][key]
        else:
            lease["original"][key] = value
            target = new
        data = pattern.sub(lambda m: m.group(0)[:m.start(1)-m.start()] + target.encode(), data)
    return data


def contents(root, name, lease=None):
    data = (root / name).read_bytes()
    if name == SETTINGS and lease:
        return identity(data, lease, undo=True)
    return data


def snapshot(root, lease=None):
    hashes = {}
    for kind in ROOTS:
        folder = root / kind
        check(plain(folder) and folder.is_dir(), f"missing {folder}")
        for p in files(folder, single=bool(lease)):
            name = p.relative_to(root).as_posix()
            hashes[name] = hash_data(contents(root, name, lease))
    check(SETTINGS in hashes and "ProjectSettings/ProjectVersion.txt" in hashes,
          "incomplete Unity project")
    manifest = root / "Packages/manifest.json"
    if manifest.is_file():
        for package, source in read_json(manifest).get("dependencies", {}).items():
            if isinstance(source, str) and source.lower().startswith("file:"):
                check(not Path(source[5:]).is_absolute() and
                      (manifest.parent / source[5:]).resolve().is_relative_to(manifest.parent),
                      f"external local package must first be isolated: {package}")
    return hashes


def project_root(value):
    path = Path(value).expanduser().resolve(strict=True)
    check(path.is_dir() and path.parent != path, "expected a Unity project")
    check((path / "ProjectSettings/ProjectVersion.txt").is_file(), "no ProjectVersion.txt")
    check(not any((p / MARKER).exists() for p in [path, *path.parents]),
          "pass the primary project, not a session copy")
    return path


def slots(main):
    return [main.with_name(f"{main.name}_ForAI{i}") for i in range(3)]


def control(main):
    folder = main.with_name("." + main.name + ".ai-sessions")
    plain(folder)
    folder.mkdir(exist_ok=True)
    return folder


@contextmanager
def exclusive(main):
    """Short OS lock for allocation and commits. A crash releases this lock, not a lease."""
    path = control(main) / "lock"
    plain(path, single=True)
    with path.open("a+b") as lock:
        if lock.seek(0, 2) == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            until = time.monotonic() + 120
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    check(time.monotonic() < until, "session manager busy")
                    time.sleep(.2)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def paths(main, slot, lease):
    check(slot in slots(main) and lease["source"] == str(main) and
          lease["slot"] == slot.name and re.fullmatch("[0-9a-f]{32}", lease["id"]),
          "lease belongs to another project or slot")
    parent = slot / lease["id"]
    copy = parent / main.name
    for p in (slot, parent, copy):
        check(plain(p) and p.is_dir(), f"broken session directory: {p}")
    return copy


def leases(main):
    for slot in slots(main):
        if plain(slot) and plain(slot / MARKER, single=True):
            lease = read_json(slot / MARKER)
            yield slot, lease, paths(main, slot, lease)


def descriptor(slot, lease, work):
    return dict(slot=slot.name, project=str(work), lease=lease["id"],
                product=lease["isolated"]["productName"], status=lease.get("status","active"))


def check_output(work):
    generated = {"Library", "Temp", "Logs", "Obj", "obj", "UserSettings", ".vs"}
    extras = [p.name for p in work.iterdir()
              if p.name not in ROOTS and not (p.is_dir() and p.name in generated)
              and not (p.is_file() and p.suffix in {".csproj", ".sln", ".slnx"})]
    check(not extras, f"move extra output out of the copy first: {extras}")


def remove_copy(main, slot, work):
    # Never cross a link or operate on a computed directory outside its own slot.
    check(slot in slots(main) and slot.parent == main.parent and work.parent.parent == slot and
          work.name == main.name and re.fullmatch("[a-f0-9]{32}", work.parent.name) and
          slot.resolve() == slot and work.resolve() == work, "unsafe cleanup target")
    plain(slot)
    for _ in files(slot, single=True):
        pass
    shutil.rmtree(slot)


def allocate(main, owner):
    slot = next((s for s in slots(main) if not plain(s)), None)
    check(slot, "all three slots are occupied; never reuse another session's directory")
    before = snapshot(main)
    key = uuid.uuid4().hex
    lease = dict(source=str(main), owner=owner, slot=slot.name, id=key, original={},
                 isolated={"companyName":"UnityAISessions", "productName":"Sandbox_" + key})
    work = slot / key / main.name
    slot.mkdir()
    try:
        work.mkdir(parents=True)
        for name in ROOTS:
            shutil.copytree(main / name, work / name, symlinks=True)
        check(snapshot(work) == before, "source changed during copy; retry")
        settings = work / SETTINGS
        atomic(settings, identity(settings.read_bytes(), lease))
        check(snapshot(work, lease) == before, "copy validation failed")
        # Preserve a real three-way ancestor for later conflict resolution.
        with zipfile.ZipFile(slot / "base.zip", "x") as base:
            for name in before:
                base.writestr(name, contents(work, name, lease))
        atomic(slot / "base.json", encode(before))
        atomic(slot / MARKER, encode(lease))
    except BaseException:
        remove_copy(main, slot, work)
        raise
    return descriptor(slot, lease, work)


def compare(main, slot, lease, work):
    base = read_json(slot / "base.json")
    local = snapshot(work, lease)
    live = snapshot(main)
    changes, conflicts = [], []
    for name in sorted(base.keys() | local.keys()):
        old, new, other = base.get(name), local.get(name), live.get(name)
        if new == old or new == other:
            continue
        if other != old:
            conflicts.append(name)
        changes.append(dict(path=name, before=old, after=new))
    return changes, conflicts, hash_data(encode([lease["id"], changes]))


def preview(changes, conflicts, digest):
    def action(diff):
        return "add" if not diff["before"] else "delete" if not diff["after"] else "modify"
    return dict(digest=digest, conflicts=conflicts,
                changes=[{"path":c["path"], "action":action(c)} for c in changes])


def actual(root, name):
    dest = root / name
    check(dest.is_relative_to(root) and dest.resolve() == dest, f"unsafe target: {name}")
    for parent in dest.parents:
        if parent == root:
            break
        plain(parent)
    if not plain(dest, single=True):
        return None
    check(dest.is_file(), f"directory collides with file: {name}")
    return hash_data(dest.read_bytes())


def commit(main, work, lease, changes, overrides=None, before_write=None):
    # Back up only the reviewed delta. Keep it outside Assets after success too.
    folder = control(main) / "backups"
    plain(folder)
    folder.mkdir(exist_ok=True)
    journal = folder / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex)
    journal.mkdir()
    atomic(journal / "changes.json", encode(changes))
    for diff in changes:
        name = diff["path"]
        check(actual(main, name) == diff["before"], f"main changed: {name}")
        if diff["before"]:
            original = (main / name).read_bytes()
            check(hash_data(original) == diff["before"], f"unstable main: {name}")
            atomic(journal / "before" / name, original)
        if diff["after"]:
            proposed = overrides[name] if overrides and name in overrides else contents(work, name, lease)
            check(hash_data(proposed) == diff["after"], f"unstable copy: {name}")
            atomic(journal / "after" / name, proposed)
    check(editor_gate.state(main) in SAFE, "main is no longer idle; nothing written")
    if before_write:
        before_write(journal)
    done = []
    try:
        last_gate = time.monotonic()
        for diff in changes:
            name = diff["path"]
            data = (journal / "after" / name).read_bytes() if diff["after"] else None
            if data is not None:
                check(hash_data(data) == diff["after"], "staged file changed")
            if time.monotonic() - last_gate > .5:
                check(editor_gate.state(main) in SAFE, "main became busy")
                last_gate = time.monotonic()
            check(actual(main, name) == diff["before"], f"concurrent edit: {name}")
            if data is None:
                (main / name).unlink()
            else:
                atomic(main / name, data)
            done.append(diff)
        for diff in done:
            check(actual(main, diff["path"]) == diff["after"], f"verify failed: {diff['path']}")
    except BaseException as exc:
        # Never roll back over a newer edit or start writing again during Play.
        for diff in reversed(done):
            name = diff["path"]
            if editor_gate.state(main) not in SAFE:
                break
            if actual(main, name) == diff["after"]:
                if diff["before"]:
                    atomic(main / name, (journal / "before" / name).read_bytes())
                else:
                    (main / name).unlink()
        raise Blocked(f"interrupted: {exc}; inspect journal {journal}") from exc
    return str(journal)


def cleanup(main, slot, lease, work):
    check(editor_gate.state(work) == "closed", "copy must be closed before release")
    check(plain(slot / MARKER) and read_json(slot / MARKER) == lease, "invalid lease")
    check({q.name for q in slot.iterdir()} == {MARKER, "base.json", "base.zip", lease["id"]},
          "unmanaged files in slot")
    check(list(work.parent.iterdir()) == [work], "move extra output out of the slot first")
    check_output(work)
    remove_copy(main, slot, work)


def command(main, owner, args):
    mine = None
    listing = []
    for slot, lease, work in leases(main):
        owned = lease["owner"] == owner
        listing.append(dict(descriptor(slot, lease, work), mine=owned))
        if owned:
            check(mine is None, "duplicate lease")
            mine = (slot, lease, work)
    if args.action in ("status", "queue", "resume", "cancel") or args.peer or (control(main) / "queue").exists():
        import after_play
        if args.action == "status":
            return dict(main=editor_gate.state(main), slots=listing,
                        occupied=[p.name for p in slots(main) if p.exists()],
                        **after_play.report(main))
        if args.action == "resume":
            return after_play.launch(main)
        if mine:
            if args.action == "cancel":
                return after_play.cancel(main, mine[1])
            if args.action == "queue" or (args.peer and args.action == "plan"):
                return after_play.prepare(main, mine, args)
            if args.action != "plan":
                after_play.check_free(main, mine[1])
    if args.action == "acquire" and not mine:
        return allocate(main, owner)
    check(mine, "this session has no copy")
    slot, lease, work = mine
    if args.action == "acquire":
        snapshot(work, lease)
        return descriptor(slot, lease, work)
    changes, conflicts, digest = compare(main, slot, lease, work)
    report = preview(changes, conflicts, digest)
    if args.action == "plan":
        return report
    check(not conflicts, f"conflict, merge nothing: {conflicts}")
    if args.action == "release":
        check(not changes, "unmerged work: inspect plan")
        cleanup(main, slot, lease, work)
        return dict(released=slot.name)
    check(args.plan and args.plan == digest, "changed plan; review current diff")
    check(args.allow_delete or all(c["after"] for c in changes), "deletions require --allow-delete")
    if not changes:
        return dict(merged=0)
    check(editor_gate.state(work) in SAFE, "copy is busy or unverified; finish validation first")
    main_state = editor_gate.state(main)
    if main_state not in SAFE:
        return {"waiting":main_state}
    backup = commit(main, work, lease, changes)
    return dict(merged=len(changes), backup=backup)


def run(args):
    main = project_root(args.project)
    check(args.session or args.action == "status", "set CODEX_THREAD_ID or supply a stable --session")
    owner = hash_data((args.session or "").encode())
    deadline = time.monotonic() + args.wait
    while True:
        with exclusive(main):
            result = command(main, owner, args)
        if "waiting" not in result:
            return result
        while True:
            left = deadline - time.monotonic()
            check(left > 0, f"merge deferred: {result['waiting']}; lease retained")
            time.sleep(min(5, left))
            result["waiting"] = editor_gate.state(main)
            if result["waiting"] in SAFE:
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "acquire", "plan", "merge", "release",
                                           "queue", "resume", "cancel"))
    parser.add_argument("--project", required=True, help="primary Unity directory")
    parser.add_argument("--session", default=os.getenv("CODEX_THREAD_ID"))
    parser.add_argument("--plan", help="reviewed digest returned by plan")
    parser.add_argument("--peer", action="append", default=[], help="review an exact pending C# variant")
    parser.add_argument("--review", help="digest for the reviewed alternatives from plan --peer")
    parser.add_argument("--allow-delete", action="store_true")
    parser.add_argument("--wait", type=int, default=0, help="maximum seconds to wait for the primary editor")
    try:
        print(json.dumps(run(parser.parse_args()), ensure_ascii=True))
    except (Blocked, OSError, ValueError, KeyError, TypeError, RuntimeError, zipfile.BadZipFile) as exc:
        print(json.dumps({"error":str(exc)}))
        sys.exit(2)

