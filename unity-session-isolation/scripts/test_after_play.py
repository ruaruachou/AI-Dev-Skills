"""Offline queue integration tests. Only temporary projects and mocked processes."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import after_play as q
import post_import
import unity_sessions as u

FILE = "Assets/Sample.cs"
BASE = b"class A {}\nclass B {}\nclass C {}\n"
OURS = BASE.replace(b"A", b"One")
PEER = BASE.replace(b"C", b"Three")


class AfterPlay(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="offline queue ")
        self.addCleanup(root.cleanup)
        self.main = Path(root.name).resolve() / "测试项目"
        for name, data in {
            FILE: BASE, "Packages/manifest.json": b"{}",
            "ProjectSettings/ProjectVersion.txt": b"m_EditorVersion: 6000.3.1f1\n",
            u.SETTINGS: b"PlayerSettings:\n  companyName: Test\n  productName: Sample\n"
        }.items():
            path = self.main / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.state = "playing"
        self.gate = self.mock(u.editor_gate, "state", side_effect=self.editor_state)
        self.mock(q.subprocess, "Popen", return_value=SimpleNamespace(pid=101))
        self.step = self.mock(post_import, "step", return_value={"state":"done", "detail":"ok"})
        self.copy = Path(self.cmd("acquire")["project"])
        (self.copy / FILE).write_bytes(OURS)
        self.plan = self.cmd("plan")["digest"]

    def mock(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def editor_state(self, path):
        self.assertTrue(path.is_relative_to(self.main.parent))
        return self.state if path == self.main else "closed"

    def cmd(self, action, session="mine", **kwargs):
        options = dict(project=str(self.main), session=session, action=action,
                       peer=[], wait=0, plan=None, review=None, allow_delete=False)
        return u.run(SimpleNamespace(**(options | kwargs)))

    def queue(self, **kwargs):
        return self.cmd("queue", plan=self.plan, **kwargs)

    def token(self):
        return u.read_json(q.folder(self.main) / "worker")["token"]

    def tick(self, state="edit"):
        self.state = state
        # Force the worker's stable path, exercising the independent final gate.
        return q.tick(self.main, self.token(), True)

    def job(self):
        return q.jobs(self.main)[-1]

    def test_unsafe_states_block_writes_and_pending_lease_is_frozen(self):
        self.queue()
        for state in ("playing", "paused", "busy", "unknown"):
            with self.subTest(state=state):
                self.assertTrue(self.tick(state))
                self.assertEqual(self.job()["state"], "queued")
                self.assertEqual((self.main / FILE).read_bytes(), BASE)
        for action in ("acquire", "release", "merge", "queue"):
            with self.subTest(action=action), self.assertRaises(u.Blocked):
                self.cmd(action, plan=self.plan)
        self.cmd("acquire", "other")
        with self.assertRaises(u.Blocked):
            self.cmd("cancel", "other")
        self.assertEqual(self.cmd("cancel")["state"], "cancelled")
        self.assertFalse(self.tick())
        self.assertEqual((self.main / FILE).read_bytes(), BASE)
        self.assertEqual(self.cmd("acquire")["project"], str(self.copy))
        self.step.assert_not_called()

    def test_replaced_worker_and_unstable_sample_do_nothing(self):
        self.queue()
        old = self.token()
        self.cmd("resume")
        self.state = "edit"
        self.assertFalse(q.tick(self.main, old, True))
        self.assertTrue(q.tick(self.main, self.token(), False))
        self.assertEqual(self.job()["state"], "queued")
        self.assertEqual((self.main / FILE).read_bytes(), BASE)

    def test_digest_rechecked_before_and_after_queueing(self):
        (self.copy / FILE).write_bytes(PEER)
        with self.assertRaises(u.Blocked):
            self.queue()
        self.cmd("queue", plan=self.cmd("plan")["digest"])
        (self.copy / FILE).write_bytes(OURS)
        self.tick()
        self.assertEqual(self.job()["state"], "review")
        self.assertTrue(self.copy.exists())
        self.assertEqual((self.main / FILE).read_bytes(), BASE)

    def test_write_verify_import_then_release(self):
        self.queue()
        note = self.main / "Assets/User.txt"
        note.write_bytes(b"keep")
        self.tick()
        self.assertEqual(self.job()["state"], "import")
        journal = Path(self.job()["backup"])
        self.assertEqual((journal / "before" / FILE).read_bytes(), BASE)
        self.assertEqual((journal / "after" / FILE).read_bytes(), OURS)
        self.assertEqual((self.main / FILE).read_bytes(), OURS)
        self.step.side_effect = [dict(state=s, detail=s) for s in ("wait", "checking", "done")]
        for phase in ("import", "checking", "cleanup"):
            self.tick()
            self.assertEqual(self.job()["state"], phase)
            self.assertTrue(self.copy.exists())
        self.tick()
        self.assertEqual(self.job()["state"], "done")
        self.assertFalse(self.copy.exists())
        self.assertEqual(note.read_bytes(), b"keep")
        self.assertTrue(journal.exists())
        self.assertFalse(self.tick())

    def test_real_conflict_holds_entire_delta(self):
        (self.copy / "Assets/Added.cs").write_bytes(b"class Added {}")
        self.cmd("queue", plan=self.cmd("plan")["digest"])
        (self.main / FILE).write_bytes(PEER)
        self.tick()
        self.assertEqual(self.job()["state"], "review")
        self.assertEqual((self.main / FILE).read_bytes(), PEER)
        self.assertFalse((self.main / "Assets/Added.cs").exists())
        self.assertTrue(self.copy.exists())

    def test_peer_requires_explicit_review_and_exact_combination(self):
        other = Path(self.cmd("acquire", "peer")["project"])
        (other / FILE).write_bytes(PEER)
        key = self.cmd("plan", "peer")["digest"]
        reviewed = self.cmd("plan", peer=[key])
        self.assertEqual(reviewed["alternatives"][0]["peer"], key)
        with self.assertRaises(u.Blocked):
            self.queue(peer=[key])
        self.queue(peer=[key], review=reviewed["review"])
        self.state = "edit"
        self.cmd("merge", "peer", plan=key)
        for _ in range(3):
            self.tick()
        self.assertEqual(self.job()["state"], "done")
        self.assertEqual((self.main / FILE).read_bytes(), OURS.replace(b"C", b"Three"))
        self.assertFalse(self.copy.exists())
        self.assertTrue(other.exists())
        self.assertEqual((Path(self.job()["backup"]) / "before" / FILE).read_bytes(), PEER)

    def test_approved_peer_goes_first_even_if_queued_later(self):
        other = Path(self.cmd("acquire", "peer")["project"])
        (other / FILE).write_bytes(PEER)
        key = self.cmd("plan", "peer")["digest"]
        approved = self.cmd("plan", peer=[key])
        self.queue(peer=[key], review=approved["review"])
        self.cmd("queue", "peer", plan=key)
        for _ in range(3):
            self.tick()
        self.assertFalse(other.exists())
        self.assertEqual((self.main / FILE).read_bytes(), PEER)
        for _ in range(3):
            self.tick()
        self.assertEqual([j["state"] for j in q.jobs(self.main)], ["done", "done"])
        self.assertEqual((self.main / FILE).read_bytes(), OURS.replace(b"C", b"Three"))
        self.assertFalse(self.copy.exists())

    def test_gate_turns_busy_after_staging(self):
        self.queue()
        answers = iter(("edit", "playing"))
        self.gate.side_effect = lambda path: next(answers, "playing") if path == self.main else "closed"
        self.tick()
        self.assertEqual(self.job()["state"], "queued")
        self.assertEqual((self.main / FILE).read_bytes(), BASE)
        self.assertTrue(self.copy.exists())

    def test_crash_at_write_boundary_never_replays(self):
        self.queue()
        real_save = q.save

        def stop_after_save(main, job):
            real_save(main, job)
            if job["state"] == "writing":
                raise SystemExit

        with patch.object(q, "save", side_effect=stop_after_save), self.assertRaises(SystemExit):
            self.tick()
        self.assertEqual(self.job()["state"], "writing")
        self.cmd("resume")
        self.tick()
        self.assertEqual(self.job()["state"], "inspect_backup")
        self.assertEqual((self.main / FILE).read_bytes(), BASE)
        self.assertTrue(Path(self.job()["backup"]).is_dir())
        self.assertTrue(self.copy.exists())
        self.step.assert_not_called()

    def test_failed_import_retains_copy_and_backup(self):
        self.queue()
        self.step.return_value = dict(state="failed", detail="compile error")
        self.tick()
        self.tick()
        self.assertEqual(self.job()["state"], "import_failed")
        self.assertEqual((self.main / FILE).read_bytes(), OURS)
        self.assertEqual((Path(self.job()["backup"]) / "before" / FILE).read_bytes(), BASE)
        self.assertTrue(self.copy.exists())
        self.assertFalse(self.tick())
        self.step.assert_called_once()

    def test_extra_files_block_automatic_cleanup(self):
        self.queue()
        self.tick()
        self.tick()
        note = self.copy.parent / "keep.txt"
        note.write_bytes(b"important")
        self.tick()
        self.assertEqual(self.job()["state"], "merged_retained")
        self.assertEqual(note.read_bytes(), b"important")
        self.assertTrue(self.copy.exists())


if __name__ == "__main__":
    unittest.main()
