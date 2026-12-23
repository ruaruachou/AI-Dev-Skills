"""Black-box tests for unity_sessions.py. No live Unity process is queried."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


SETTINGS = "ProjectSettings/ProjectSettings.asset"
SOURCE = "Assets/Example.cs"
ORIGINAL = b"PlayerSettings:\n  companyName: Demo\n  productName: Demo\n"


def put(root, relative, data):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def identity(project):
    lines = (project / SETTINGS).read_text(encoding="utf-8").splitlines()
    return tuple(line.strip() for line in lines
                 if line.strip().startswith(("companyName:", "productName:")))


class Sessions(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="session tests ")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.main = self.root / "测试" / "Demo"
        put(self.main, SETTINGS, ORIGINAL)
        put(self.main, "ProjectSettings/ProjectVersion.txt", b"m_EditorVersion: 6000.3.1f1\n")
        put(self.main, "Packages/manifest.json", b'{"dependencies":{}}\n')
        put(self.main, SOURCE, b"class Example {}\n")
        put(self.main, "Library/cache.bin", b"private")
        put(self.main, "UserSettings/private.txt", b"private")

        # The substitute lives only in the test directory. Production has no bypass.
        self.cli = self.root / "unity_sessions.py"
        shutil.copyfile(Path(__file__).with_name(self.cli.name), self.cli)
        (self.root / "editor_gate.py").write_text(
            "from pathlib import Path\n"
            "def state(project):\n"
            "    f = Path(project) / '.editor-state'\n"
            "    return f.read_text() if f.is_file() else 'closed'\n",
            encoding="utf-8")

    def invoke(self, action, session, *args, blocked=False):
        env = os.environ.copy()
        env.pop("CODEX_THREAD_ID", None)
        cmd = [sys.executable, "-B", "-X", "utf8", str(self.cli), action,
               "--project", str(self.main), "--session", session, *args]
        result = subprocess.run(cmd, cwd=self.root, env=env, capture_output=True,
                                timeout=35, encoding="utf-8")
        message = f"{action}: {result.stdout} {result.stderr}"
        self.assertNotIn("Traceback (most recent call last)", message)
        if blocked:
            self.assertNotEqual(result.returncode, 0, message)
            return
        self.assertEqual(result.returncode, 0, message)
        return json.loads(result.stdout)

    def acquire(self, session="session-a"):
        copy = Path(self.invoke("acquire", session)["project"]).resolve(strict=True)
        self.assertTrue(copy.is_relative_to(self.root))
        self.assertFalse(copy.is_relative_to(self.main))
        return copy

    def plan(self, session="session-a"):
        return self.invoke("plan", session)["digest"]

    def test_concurrent_slots_and_reuse(self):
        labels = [f"session-{i}" for i in range(3)]
        with ThreadPoolExecutor(max_workers=3) as jobs:
            copies = list(jobs.map(self.acquire, labels))
        self.assertEqual(len(set(copies)), 3)
        self.assertEqual(len({identity(p) for p in [self.main, *copies]}), 4)
        for p in copies:
            self.assertFalse((p / SOURCE).samefile(self.main / SOURCE))
            self.assertFalse((p / "Library/cache.bin").exists())
            self.assertFalse((p / "UserSettings/private.txt").exists())
        put(copies[0], SOURCE, b"local")
        self.assertEqual(self.acquire(labels[0]), copies[0])
        self.assertEqual((copies[0] / SOURCE).read_bytes(), b"local")
        self.assertEqual((copies[1] / SOURCE).read_bytes(), b"class Example {}\n")
        self.invoke("acquire", "session-d", blocked=True)
        old_identity = identity(copies[1])
        self.invoke("release", labels[1])
        self.assertNotEqual(identity(self.acquire("session-d")), old_identity)
        self.assertEqual((self.main / SETTINGS).read_bytes(), ORIGINAL)

    def test_gate_blocks_writes_until_edit(self):
        copy = self.acquire()
        put(copy, SOURCE, b"approved")
        digest = self.plan()
        for state in (b"playing", b"busy", b"unknown"):
            with self.subTest(state=state):
                put(self.main, ".editor-state", state)
                self.invoke("merge", "session-a", "--plan", digest, blocked=True)
                self.assertEqual((self.main / SOURCE).read_bytes(), b"class Example {}\n")
        put(self.main, ".editor-state", b"edit")
        self.invoke("merge", "session-a", "--plan", digest)
        self.assertEqual((self.main / SOURCE).read_bytes(), b"approved")
        self.assertEqual((self.main / SETTINGS).read_bytes(), ORIGINAL)

    def test_wait_and_redetect_conflicts(self):
        copy = self.acquire()
        put(copy, SOURCE, b"reviewed")
        digest = self.plan()
        for conflict in (False, True):
            with self.subTest(conflict=conflict):
                target = "Assets/Another.cs" if conflict else SOURCE
                if conflict:
                    put(copy, target, b"reviewed again")
                    digest = self.plan()
                before = (self.main / SOURCE).read_bytes()
                put(self.main, ".editor-state", b"playing")
                with ThreadPoolExecutor(max_workers=1) as jobs:
                    pending = jobs.submit(self.invoke, "merge", "session-a", "--plan",
                                          digest, "--wait", "3", blocked=conflict)
                    time.sleep(.6)
                    self.assertFalse(pending.done())
                    self.assertEqual((self.main / SOURCE).read_bytes(), before)
                    if conflict:
                        self.assertFalse((self.main / target).exists())
                        put(self.main, target, b"user edit")
                    put(self.main, ".editor-state", b"edit")
                    result = pending.result()
                if not conflict:
                    self.assertEqual(result["merged"], 1)
                    backup = Path(result["backup"])
                    self.assertEqual((backup / "before" / SOURCE).read_bytes(), before)
                    self.assertEqual((backup / "after" / SOURCE).read_bytes(), b"reviewed")
                wanted = b"user edit" if conflict else b"reviewed"
                self.assertEqual((self.main / target).read_bytes(), wanted)

    def test_setting_change_does_not_export_sandbox_identity(self):
        copy = self.acquire()
        extra = b"  exampleSetting: 1\n"
        put(copy, SETTINGS, (copy / SETTINGS).read_bytes() + extra)
        self.invoke("merge", "session-a", "--plan", self.plan())
        self.assertEqual((self.main / SETTINGS).read_bytes(), ORIGINAL + extra)
        self.assertEqual(self.invoke("plan", "session-a")["changes"], [])
        put(copy, SETTINGS, ORIGINAL)
        self.invoke("acquire", "session-a", blocked=True)
        self.invoke("plan", "session-a", blocked=True)

    def test_unmanaged_output_blocks_cleanup(self):
        copy = self.acquire()
        note = put(copy, "note.txt", b"keep")
        self.invoke("release", "session-a", blocked=True)
        self.assertEqual(note.read_bytes(), b"keep")

    def test_external_package_and_linked_copy_are_blocked(self):
        manifest = "Packages/manifest.json"
        put(self.main, manifest, b'{"dependencies":{"external":"file:../../external"}}')
        self.invoke("acquire", "session-a", blocked=True)
        put(self.main, manifest, b'{"dependencies":{}}')
        copy = self.acquire()
        (copy / SOURCE).unlink()
        os.link(self.main / SOURCE, copy / SOURCE)
        self.invoke("acquire", "session-a", blocked=True)
        self.invoke("release", "session-a", blocked=True)

    def test_stale_approval_and_dirty_release(self):
        copy = self.acquire()
        put(copy, SOURCE, b"first")
        digest = self.plan()
        put(copy, SOURCE, b"second")
        self.invoke("merge", "session-a", "--plan", digest, blocked=True)
        self.invoke("release", "session-a", blocked=True)
        self.assertEqual((copy / SOURCE).read_bytes(), b"second")
        self.assertEqual((self.main / SOURCE).read_bytes(), b"class Example {}\n")

    def test_competing_changes_never_partially_apply(self):
        a = self.acquire()
        b = self.acquire("session-b")
        put(a, SOURCE, b"winner")
        put(b, SOURCE, b"other")
        put(b, "Assets/Additional.txt", b"unrelated")
        digest = self.plan("session-b")
        self.invoke("merge", "session-a", "--plan", self.plan())
        self.invoke("merge", "session-b", "--plan", digest, blocked=True)
        self.assertEqual((self.main / SOURCE).read_bytes(), b"winner")
        self.assertFalse((self.main / "Assets/Additional.txt").exists())
        self.assertEqual((b / SOURCE).read_bytes(), b"other")

    def test_add_edit_delete_and_preserve_user_work(self):
        put(self.main, "Assets/Delete.txt", b"old")
        copy = self.acquire()
        put(copy, "Assets/Added.bin", b"\x00\xff")
        put(copy, SOURCE, b"changed")
        (copy / "Assets/Delete.txt").unlink()
        put(self.main, "Assets/User.txt", b"keep")
        digest = self.plan()
        self.invoke("merge", "session-a", "--plan", digest, blocked=True)
        self.assertTrue((self.main / "Assets/Delete.txt").is_file())
        self.assertFalse((self.main / "Assets/Added.bin").exists())
        self.invoke("merge", "session-a", "--plan", digest, "--allow-delete")
        self.assertEqual((self.main / "Assets/Added.bin").read_bytes(), b"\x00\xff")
        self.assertEqual((self.main / SOURCE).read_bytes(), b"changed")
        self.assertFalse((self.main / "Assets/Delete.txt").exists())
        self.assertEqual((self.main / "Assets/User.txt").read_bytes(), b"keep")
        self.invoke("release", "session-a")

    def test_open_copy_cannot_be_released(self):
        copy = self.acquire()
        put(copy, ".editor-state", b"edit")
        self.invoke("release", "session-a", blocked=True)
        self.assertTrue((copy / SOURCE).is_file())

    def test_reject_linked_source(self):
        external = put(self.root, "outside/private", b"keep")
        try:
            (self.main / "Assets/Outside").symlink_to(external.parent, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Cannot create symlink on this machine: {error}")
        self.invoke("acquire", "session-a", blocked=True)
        self.assertEqual(external.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main(verbosity=2)
