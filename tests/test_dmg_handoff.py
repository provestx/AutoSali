"""访达外壳的静态边界检查，不代替 Mac 上的双击与回执验收。"""

import re
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / "macos/Scripts/DMGLauncher.m").read_text()


def method(name):
    match = re.search(rf"^- \([^)]+\){name}\b.*?^}}", SOURCE, re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group()


def test_only_the_verified_entry_routes_a_finder_launch():
    assert "runningApplicationsWithBundleIdentifier" not in SOURCE
    assert "local.autosali.manager" not in SOURCE
    assert "activateWithOptions:" not in SOURCE
    start = method("applicationDidFinishLaunching")
    assert SOURCE.count("launchAndReturnError:") == start.count("launchAndReturnError:") == 1
    for item in ("desktop.sh", "AutoSaliPackageSHA256", "AutoSaliManifestSHA256"):
        assert f'@"{item}"' in start
    again = method("applicationShouldHandleReopen")
    assert "[task isRunning]" in again and "[panel makeKeyAndOrderFront:nil]" in again
    assert "return NO" in again
    assert "reopenRequested" not in SOURCE


def test_only_the_current_script_can_finish_the_launcher():
    tick = method("tick")
    assert SOURCE.count("[self phase]") == tick.count("[self phase]") == 1
    assert "terminate:" not in tick and "orderOut:" not in tick
    start = method("applicationDidFinishLaunching")
    assert start.index("setTerminationHandler:") < start.index("launchAndReturnError:")
    assert "NSTaskTerminationReasonExit" in start and "[finished terminationStatus]" in start
    assert "[NSOperationQueue mainQueue]" in start and "[progress invalidate]" in start
    assert "[self failure:status]" in start and "terminate:nil" in start


def test_guardian_failure_notices_keep_the_original_service():
    phases = method("phase")
    for phase in ("正在接回原管理窗口", "等待原后台完成退出"):
        assert f'@"{phase}"' in phases
    failure = method("failure")
    assert "停止旧版后台" not in failure
    messages = {
        code: failure.split(f"if (status == {code})", 1)[1].splitlines()[0] for code in (16, 17)
    }
    assert all(word in messages[16] for word in ("版本", "账户", "目录", "保留原后台"))
    assert "仍在守护" in messages[17] and "接回管理窗口" in messages[17]
