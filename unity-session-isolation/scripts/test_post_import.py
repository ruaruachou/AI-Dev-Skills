"""No real CLI or Editor is used."""

import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

if __package__:
    from . import post_import as api
else:
    import post_import as api


def reply(**result):
    payload = {"success": True, "data": {"result": result}}
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(payload).encode())


START = "2025-09-02T12:00:00.1001234Z"
END = "2025-09-02T12:00:02Z"
STATUS = dict(status="completed", id="abc", updatedUtc=END, failed=False, errors=[])


def console(**changes):
    truth = dict(sampledUtc="2025-09-02T12:00:04Z", ageMs=100,
                 compilationFailed=False, compiling=False, consoleErrors=4)
    return reply(session="editor", cursor=55, groundTruth=truth | changes)


class PostImportTests(unittest.TestCase):
    def setUp(self):
        self.project = Path("示例 project").resolve()
        self.gate = self.enter_mock(api.editor_gate, "state", return_value="edit")
        self.enter_mock(api.shutil, "which", return_value="mock-unity")
        self.run = self.enter_mock(api.subprocess, "run")

    def enter_mock(self, obj, name, **options):
        change = patch.object(obj, name, **options)
        self.addCleanup(change.stop)
        return change.start()

    def start(self, compiling=True):
        self.run.return_value = reply(action="refreshed", started=START, compiling=compiling)
        result = api.step(self.project, {})
        self.assertEqual(result["state"], "checking")
        return json.loads(json.dumps(result))

    def test_gate(self):
        for mode in ("playing", "busy", "unknown", "closed"):
            self.gate.return_value = mode
            self.assertEqual(api.step(self.project, {})["state"],
                             "closed" if mode == "closed" else "wait")
        self.run.assert_not_called()

    def test_guard_and_changed_state(self):
        for action in ("busy", "dirty", "wrong_project"):
            self.run.return_value = reply(action=action)
            self.assertEqual(api.step(self.project, {})["state"],
                             "failed" if action == "wrong_project" else "wait")
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--project-path")+1], str(self.project))
        code = cmd[cmd.index("--code")+1]
        self.assertEqual(code.count("AssetDatabase.Refresh()"), 1)
        self.assertIn(self.project.as_posix(), code)
        for guard in ("isPlayingOrWillChangePlaymode", "isPlaying", "isPaused",
                      "isUpdating", "isCompiling", "isDirty", "hasUnsavedChanges"):
            self.assertLess(code.index(guard), code.index("AssetDatabase.Refresh()"))
        for banned in ("Focus", "ExitPlaymode", "SaveAssets", "RequestScriptCompilation"):
            self.assertNotIn(banned, code)

    def test_only_one_eval_even_when_reloading_or_paused(self):
        pending = self.start()
        for mode in ("unknown", "busy", "playing"):
            self.gate.return_value = mode
            self.assertEqual(api.step(self.project, pending), pending)
        self.gate.return_value = "edit"
        self.run.side_effect = [reply(status="reloading"), console(),
                                subprocess.TimeoutExpired("unity", 10),
                                reply(**STATUS), console()]
        self.assertEqual(api.step(self.project, pending), pending)
        self.assertEqual(api.step(self.project, pending), pending)
        done = api.step(self.project, pending)
        self.assertEqual(done["state"], "done")
        self.assertTrue(done["compiled"])
        self.assertEqual(done["consoleErrors"], 4)
        self.assertEqual(sum("eval" in c.args[0] for c in self.run.call_args_list), 1)

    def test_asset_only_can_ignore_old_compile_record(self):
        pending = self.start(False)
        self.run.side_effect = [reply(**(STATUS | {"updatedUtc": "2025-09-01T11:00:02Z",
                                                  "failed": True})), console()]
        done = api.step(self.project, pending)
        self.assertEqual(done["state"], "done")
        self.assertFalse(done["compiled"])

    def test_requires_fresh_compile_and_console(self):
        pending = self.start()
        for result, sample in [(reply(status="idle"), console()),
                               (reply(**STATUS), console(sampledUtc=END)),
                               (reply(**STATUS), console(ageMs=60000)),
                               (reply(**STATUS), console(compiling=True)),
                               (reply(**STATUS), reply(groundTruth=None))]:
            self.run.side_effect = [result, sample]
            self.assertEqual(api.step(self.project, pending), pending)

    def test_compile_failure(self):
        pending = self.start()
        for result, sample in [(reply(**STATUS), console(compilationFailed=True)),
                               (reply(**(STATUS | {"failed": True})), console())]:
            self.run.side_effect = [result, sample]
            self.assertEqual(api.step(self.project, pending)["state"], "failed")

    def test_lost_eval_reply_is_never_replayed(self):
        self.run.side_effect = subprocess.TimeoutExpired("unity", 90)
        result = api.step(self.project, {})
        self.assertEqual(result["state"], "failed")
        self.assertEqual(api.step(self.project, result), result)
        self.run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
