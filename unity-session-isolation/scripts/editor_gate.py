"""Read-only Unity merge gate. Only 'edit' and 'closed' permit a write."""

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess


def _run(*args):
    return subprocess.run(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=8, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _no_editor():
    # Without the Unity CLI we cannot distinguish opened projects. Require
    # a successful OS inventory with no Unity Editor running at all.
    if os.name == "nt":
        result = _run("tasklist.exe", "/FO", "CSV", "/NH")
        rows = list(csv.reader((line.decode("latin-1") for line in result.stdout.splitlines()),
                               strict=True))
        return (result.returncode == 0 and bool(rows)
                and all(len(r) >= 2 and r[0] and r[1].isdigit()
                        and r[0].lower() != "unity.exe" for r in rows))
    result = _run("ps", "-A", "-o", "comm=")
    names = {line.strip().split(b"/")[-1] for line in result.stdout.splitlines() if line.strip()}
    return result.returncode == 0 and bool(names) and b"Unity" not in names


def _inactive(project):
    # A stale lock or server descriptor after a crash also requires attention.
    for name in ("Temp/UnityLockfile", "Library/Pipeline/.unity-pipeline-port"):
        try:
            (project / name).lstat()
            return "unknown"
        except FileNotFoundError:
            pass
    return "closed"


def _matches(project, entry):
    path = Path(entry.get("projectPath") or entry.get("project") or "")
    return path.is_absolute() and path.samefile(project)


def state(project: Path) -> str:
    """Sample now. Probe again after planning and immediately before merging."""
    try:
        project = Path(project).resolve(strict=True)
        if not (project / "ProjectSettings/ProjectVersion.txt").is_file():
            return "unknown"
        cli = shutil.which("unity")
        if not cli:
            return _inactive(project) if _no_editor() else "unknown"

        probe = _run(cli, "status", "--project-path", str(project), "--json")
        report = json.loads(probe.stdout)
        data = report["data"]
        instances = data["instances"]
        if (not isinstance(instances, list) or type(data.get("count")) is not int
                or data["count"] != len(instances)):
            return "unknown"
        if instances == [] and data.get("count") == 0:
            empty = (probe.returncode == 0 and report.get("success") is True)
            absent = (probe.returncode == 6 and report.get("success") is False
                      and [e["code"] for e in report["errors"]] == ["STATUS_NO_INSTANCES"])
            return _inactive(project) if empty or absent else "unknown"
        if probe.returncode or report.get("success") is not True:
            return "unknown"
        matches = [entry for entry in instances if _matches(project, entry)]
        if len(matches) != 1:
            return "unknown"
        entry = matches[0]
        if entry.get("state") in ("playing", "paused"):
            return "playing"
        if entry.get("state") != "ready" or (entry.get("safeMode") or {}).get("detected"):
            return "busy"

        probe = _run(cli, "command", "--project-path", str(project),
                     "--caller", "plugin", "--skill", "unity-pipeline",
                     "editor", "status", "--json")
        report = json.loads(probe.stdout)
        if probe.returncode or report.get("success") is not True:
            return "unknown"
        detail = report["data"]["result"]
        if not _matches(project, detail):
            return "unknown"
        if detail.get("playMode") in ("playing", "paused"):
            return "playing"
        if (detail["status"] != "ready" or detail["playMode"] != "stopped"
                or detail.get("isPlayingOrWillChangePlaymode") or detail.get("isPlaying")):
            return "busy"
        if any(detail[k] is not False for k in ("compiling", "domainReloadInProgress", "sceneDirty")):
            return "busy"
        return "edit"
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, csv.Error,
            subprocess.SubprocessError):
        return "unknown"
