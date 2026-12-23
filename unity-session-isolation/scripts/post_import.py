"""One non-blocking poll of post-merge import. A checking receipt is read-only."""

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess

if __package__:
    from . import editor_gate
else:
    import editor_gate


# Check again *inside* the Editor, in the same main-thread turn as Refresh.
# A separate 'editor status' followed by 'asset refresh' would race the Play button.
_GUARD = """
using UnityEngine.SceneManagement;
using UnityEditor.SceneManagement;
var root = System.IO.Path.GetDirectoryName(Application.dataPath).Replace((char)92, '/');
if (!String.Equals(root, EXPECTED_ROOT, StringComparison.OrdinalIgnoreCase))
    return new { action = "wrong_project" };
if (EditorApplication.isPlayingOrWillChangePlaymode || EditorApplication.isPlaying ||
    EditorApplication.isPaused || EditorApplication.isCompiling || EditorApplication.isUpdating ||
    BuildPipeline.isBuildingPlayer)
    return new { action = "busy" };
for (int i = 0; i < SceneManager.sceneCount; i++)
    if (SceneManager.GetSceneAt(i).isDirty) return new { action = "dirty" };
var stage = PrefabStageUtility.GetCurrentPrefabStage();
if (stage != null) {
    var dirty = typeof(PrefabStage).GetProperty("hasUnsavedChanges",
        System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public |
        System.Reflection.BindingFlags.NonPublic);
    if (stage.scene.isDirty || (dirty != null && (bool)dirty.GetValue(stage)))
        return new { action = "dirty" };
}
var started = DateTime.UtcNow.ToString("o");
AssetDatabase.Refresh();
return new { action = "refreshed", started, compiling = EditorApplication.isCompiling };
"""


def _command(project, *args, timeout=10):
    cli = shutil.which("unity")
    if not cli:
        raise OSError("Unity CLI unavailable")
    proc = subprocess.run(
        [cli, "command", "--project-path", str(project), "--caller", "plugin",
         "--skill", "unity-pipeline", *args, "--json"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=timeout,
        check=True,
    )
    result = json.loads(proc.stdout)
    if isinstance(result, dict) and "success" in result:
        if result["success"] is not True:
            raise ValueError("CLI error")
        result = result["data"]["result"]
    if not isinstance(result, dict):
        raise ValueError("Missing command result")
    return result


def _utc(value):
    if not isinstance(value, str):
        raise ValueError("Missing UTC timestamp")
    # Unity emits up to seven fractional digits. Python 3.10 accepts three or six.
    stamp = value.replace("Z", "+00:00")
    if "." in stamp:
        prefix, fraction = stamp.split(".", 1)
        digits = fraction.split("+")[0].split("-")[0]
        stamp = prefix + "." + digits[:6].ljust(6, "0") + fraction[len(digits):]
    dt = datetime.fromisoformat(stamp)
    if dt.tzinfo is None:
        raise ValueError("Missing time zone")
    return dt.astimezone(timezone.utc)


def _result(state, detail, **data):
    return dict(data, state=state, detail=detail)


def _check(project, receipt):
    status = _command(project, "script", "recompile_status")
    console = _command(project, "console", "status")
    truth = console["groundTruth"]
    sample = _utc(truth["sampledUtc"])
    started = _utc(receipt["started"])
    if (not console.get("session") or type(console.get("cursor")) is not int
            or type(truth.get("ageMs")) is not int or not 0 <= truth["ageMs"] <= 2000
            or sample <= started or sample > datetime.now(timezone.utc)
            or truth.get("compiling") is not False):
        return receipt
    phase = status["status"]
    if phase not in ("idle", "completed", "up_to_date"):
        return receipt
    recent = phase != "idle" and _utc(status["updatedUtc"]) >= started
    if recent and sample <= _utc(status["updatedUtc"]):
        return receipt
    if truth["compilationFailed"] is True or (recent and status["failed"] is True):
        return _result("failed", "Unity 编译失败，请查看 Console 中的编译错误。")
    if (truth["compilationFailed"] is not False or
            (recent and (status["failed"] is not False or status.get("errors") != []))):
        return receipt
    compiled = recent and phase == "completed" and bool(status.get("id"))
    if receipt["compiling"] and not compiled:
        return receipt
    return _result("done", "Unity 已完成导入和编译。" if compiled else
                   "Unity 已完成导入，无需重新编译。", compiled=compiled,
                   session=console["session"], cursor=console["cursor"],
                   sampledUtc=truth["sampledUtc"], consoleErrors=truth.get("consoleErrors"))


def step(project: Path, previous: dict) -> dict:
    """Pass {} initially, then persist the whole checking receipt until terminal."""
    if previous.get("state") in ("closed", "done", "failed"):
        return previous
    checking = previous.get("state") == "checking"
    project = Path(project).resolve()
    gate = editor_gate.state(project)
    if gate == "closed":
        return _result("closed", "Unity 已关闭，下次打开工程时自动导入。")
    if gate != "edit":
        return previous if checking else _result("wait", "等待 Unity 停止试玩、保存场景并空闲。")
    if checking:
        try:
            return _check(project, previous)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return previous

    code = " ".join(_GUARD.split()).replace("EXPECTED_ROOT", json.dumps(project.as_posix(), ensure_ascii=False))
    try:
        reply = _command(project, "script", "eval", "--code", code, timeout=90)
        if reply.get("action") in ("busy", "dirty"):
            return _result("wait", "Unity 状态已变化，尚未刷新。")
        if reply.get("action") != "refreshed" or type(reply.get("compiling")) is not bool:
            raise ValueError("Refresh was not acknowledged")
        _utc(reply["started"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # The Editor may already have accepted the command. Never retry a lost reply.
        return _result("failed", "未能确认 Unity 刷新结果，为避免重复导入已停止重试。")
    return _result("checking", "等待 Unity 完成导入并核验编译结果。",
                   started=reply["started"], compiling=reply["compiling"])
