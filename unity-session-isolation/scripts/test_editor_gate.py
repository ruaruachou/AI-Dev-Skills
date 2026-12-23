"""Exercise the editor gate with synthetic projects and mocked process output."""

import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from . import editor_gate
else:
    import editor_gate


def response(data, code=0):
    stdout = data if isinstance(data, bytes) else json.dumps(data).encode()
    return subprocess.CompletedProcess([], code, stdout=stdout)


def status(*instances):
    return response({"success": True, "data": {
        "instances": instances, "count": len(instances),
    }})


class EditorGate(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="gate tests ")
        self.addCleanup(sandbox.cleanup)
        self.project = Path(sandbox.name).resolve() / "示例 Project"
        version = self.project / "ProjectSettings/ProjectVersion.txt"
        version.parent.mkdir(parents=True)
        version.write_text("m_EditorVersion: 6000.3.1f1\n", encoding="utf-8")
        self.instance = {"project": str(self.project), "state": "ready"}
        self.idle = {"projectPath": str(self.project), "status": "ready",
                     "playMode": "stopped", "compiling": False,
                     "domainReloadInProgress": False, "sceneDirty": False}
        lookup = patch.object(editor_gate.shutil, "which", return_value="mock-unity")
        run = patch.object(editor_gate.subprocess, "run")
        self.which = lookup.start()
        self.addCleanup(lookup.stop)
        self.run = run.start()
        self.addCleanup(run.stop)

    def sample(self, *responses):
        self.run.reset_mock()
        self.run.side_effect = responses
        return editor_gate.state(self.project)

    def detail(self, **changes):
        return response({"success": True, "data": {"result": self.idle | changes}})

    def test_edit_requires_two_read_only_probes_of_the_target(self):
        self.assertEqual(self.sample(status(self.instance), self.detail()), "edit")
        first, second = (call.args[0] for call in self.run.call_args_list)
        self.assertEqual(first[1], "status")
        self.assertEqual(second[1], "command")
        self.assertEqual(second[-3:], ("editor", "status", "--json"))
        for command in (first, second):
            self.assertEqual(command[command.index("--project-path") + 1], str(self.project))
            self.assertIn("--json", command)

    def test_play_and_pause_at_either_probe(self):
        for mode in ("playing", "paused"):
            with self.subTest(mode=mode):
                self.assertEqual(self.sample(status(self.instance | {"state": mode})), "playing")
                self.assertEqual(self.sample(status(self.instance), self.detail(playMode=mode)),
                                 "playing")

    def test_busy_instance_stops_before_second_probe(self):
        for change in ({"state": "compiling"}, {"state": "unrecognized"},
                       {"safeMode": {"detected": True}}):
            with self.subTest(change=change):
                self.assertEqual(self.sample(status(self.instance | change)), "busy")

    def test_busy_editor_blocks_merge(self):
        for change in ({"compiling": True}, {"domainReloadInProgress": True},
                       {"sceneDirty": True}, {"isPlaying": True},
                       {"isPlayingOrWillChangePlaymode": True},
                       {"playMode": "changing"}, {"status": "busy"}):
            with self.subTest(change=change):
                self.assertEqual(self.sample(status(self.instance), self.detail(**change)), "busy")

    def test_missing_or_invalid_safety_flags_are_not_idle(self):
        for field in ("compiling", "domainReloadInProgress", "sceneDirty"):
            for value in (None, 0, "false"):
                with self.subTest(field=field, value=value):
                    detail = self.detail(**{field: value})
                    self.assertNotIn(self.sample(status(self.instance), detail), ("edit", "closed"))
            with self.subTest(missing=field), patch.dict(self.idle):
                del self.idle[field]
                self.assertEqual(self.sample(status(self.instance), self.detail()), "unknown")

    def test_unverified_project_or_ambiguous_instances(self):
        other = str(self.project.parent)
        self.assertEqual(self.sample(status(self.instance | {"project": other})), "unknown")
        self.assertEqual(self.sample(status(self.instance, self.instance)), "unknown")
        self.assertEqual(self.sample(status(self.instance), self.detail(projectPath=other)), "unknown")
        self.project = self.project.parent
        self.assertEqual(self.sample(), "unknown")
        self.run.assert_not_called()

    def test_unreliable_cli_at_either_probe(self):
        for failure in (response(b"bad json"), response({}), response({"success": False}),
                        response({"success": True, "data": {"instances": []}}),
                        response({"success": True, "data": {"instances": [], "count": 0}}, 1),
                        subprocess.TimeoutExpired("mock-unity", 8), OSError("unavailable")):
            with self.subTest(failure=failure):
                self.assertEqual(self.sample(failure), "unknown")
                self.assertEqual(self.sample(status(self.instance), failure), "unknown")

    def test_closed_requires_explicit_absence(self):
        absent = {"success": False, "data": {"count": 0, "instances": []},
                  "errors": [{"code": "STATUS_NO_INSTANCES"}]}
        self.assertEqual(self.sample(status()), "closed")
        self.assertEqual(self.sample(response(absent, 6)), "closed")
        self.assertEqual(self.sample(response(absent, 1)), "unknown")
        absent["errors"] = [{"code": "OTHER_FAILURE"}]
        self.assertEqual(self.sample(response(absent, 6)), "unknown")

    def test_inconsistent_instance_counts_cannot_establish_idle_or_closed(self):
        for count, instances in ((False, []), (0.0, []), (1, []), (0, [self.instance]),
                                 (True, [self.instance]), (2, [self.instance])):
            with self.subTest(count=count, length=len(instances)):
                data = {"count": count, "instances": instances}
                probe = response({"success": True, "data": data})
                self.assertEqual(self.sample(probe, self.detail()), "unknown")

    def test_stale_markers_override_empty_inventory(self):
        for name in ("Temp/UnityLockfile", "Library/Pipeline/.unity-pipeline-port"):
            with self.subTest(marker=name):
                marker = self.project / name
                marker.parent.mkdir(parents=True)
                marker.touch()
                self.assertEqual(self.sample(status()), "unknown")
                with patch.object(editor_gate, "os", SimpleNamespace(name="posix")), \
                        patch.object(editor_gate.shutil, "which", return_value=None):
                    self.assertEqual(self.sample(response(b"init\n")), "unknown")
                marker.unlink()

    def test_without_cli_require_successful_process_inventory_and_no_editor(self):
        self.which.return_value = None
        for system, idle, active in (
            ("nt", b'"System","4","Services","0","144 K"\r\n',
             b'"UNITY.EXE","42","Console","1","2,000 K"\r\n'),
            ("posix", b"init\nUnity Hub\n", b"/Applications/Unity/Unity\n"),
        ):
            # Replace only the module's os binding so pathlib still uses the host OS.
            with self.subTest(system=system), patch.object(
                    editor_gate, "os", SimpleNamespace(name=system)):
                self.assertEqual(self.sample(response(idle)), "closed")
                self.assertEqual(self.sample(response(idle + active)), "unknown")
                self.assertEqual(self.sample(response(idle, 1)), "unknown")
                self.assertEqual(self.sample(response(b"")), "unknown")
                self.assertEqual(self.sample(response(b" \n\t\n")), "unknown")
                self.assertEqual(self.sample(OSError("unavailable")), "unknown")

    def test_invalid_windows_process_list_cannot_establish_closed(self):
        self.which.return_value = None
        with patch.object(editor_gate, "os", SimpleNamespace(name="nt")):
            for invalid in (b'"truncated"', b'"System","?"', b'"init","1"\n"unknown"'):
                with self.subTest(invalid=invalid):
                    self.assertEqual(self.sample(response(invalid)), "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)
