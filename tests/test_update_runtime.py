"""独立启动环境、工具缓存、超时和切换前检查。离线夹具不会启动应用或访问账户。"""

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from autosali import desktop, local
from autosali.settings import Rejected
from autosali.updates import runtime
from autosali.updates.payload import sha

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / "scripts/bootstrap.sh"


def shell(root, program, **extra):
    return subprocess.run(
        ["/bin/bash", "-c", 'source "$BOOT"\n' + program],
        cwd=root,
        env={"BOOT": str(BOOT), "HOME": str(root), "PATH": "/usr/bin:/bin", **extra},
        input="",
        capture_output=True,
        timeout=12,
        text=True,
        check=False,
    )


@pytest.fixture
def wheel(tmp_path):
    fixture = tmp_path / "trusted.whl"
    with ZipFile(fixture, "w") as z:
        z.writestr("uv-0.13.9.data/scripts/uv", b"test-arm")
    for folder in ("previous/.tools", "cache", ".tools/install.old", "stage"):
        (tmp_path / folder).mkdir(parents=True)
    return f"""
    origin="$PWD/previous"
    cache="$PWD/cache"
    versions=""
    wheel=uv-arm64.whl
    digest={sha(fixture.read_bytes())}
    asset="fixture/$wheel"
    stage="$PWD/stage"
    sleep() {{ :; }}
    """


def test_tool_reuses_only_verified_same_arch_without_executing_old_uv(tmp_path, wheel):
    old = tmp_path / "previous/.tools"
    shutil.copyfile(tmp_path / "trusted.whl", old / "uv-arm64.whl")
    (old / "uv").write_bytes(b"do-not-use")
    (tmp_path / "cache/uv-arm64.whl").write_bytes(b"damaged")
    result = shell(tmp_path, wheel + "curl() { exit 99; }\nprepare_wheel")
    assert result.returncode == 0 and "下载工具" not in result.stdout
    assert (tmp_path / ".tools/uv").read_bytes() == b"test-arm"
    assert (old / "uv").read_bytes() == b"do-not-use"


@pytest.mark.parametrize(
    "failure,expected,tries",
    [("28", 0, 2), ("56", 0, 2), ("always", 14, 2), ("60", 14, 1), ("hash", 13, 1)],
)
def test_only_transient_tool_reads_retry_and_partial_never_used(
    tmp_path, wheel, failure, expected, tries
):
    shutil.copyfile(tmp_path / "trusted.whl", tmp_path / ".tools/install.old/tool.whl")
    shutil.copyfile(tmp_path / "trusted.whl", tmp_path / "previous/.tools/uv-x86.whl")
    (tmp_path / "previous/.tools/uv-arm64.whl").symlink_to(tmp_path / "trusted.whl")
    result = shell(
        tmp_path,
        wheel
        + """
        curl() {
          echo "$*" >> calls
          printf 'bad' > "$stage/tool.whl"
          if [[ "$FAIL" == always ]]; then return 28; fi
          if [[ "$FAIL" == hash ]]; then return 0; fi
          if [[ "$(wc -l < calls)" -eq 1 ]]; then return "$FAIL"; fi
          cp trusted.whl "$stage/tool.whl"
        }
        prepare_wheel
        """,
        FAIL=failure,
    )
    assert result.returncode == expected
    calls = (tmp_path / "calls").read_text().splitlines()
    assert len(calls) == tries
    assert all("--connect-timeout 12" in call and "--max-time 120" in call for call in calls)
    assert (tmp_path / ".tools/uv").exists() == (expected == 0)
    assert (tmp_path / "cache/uv-arm64.whl").exists() == (expected == 0)


@pytest.mark.parametrize("finish,expected", [("yes", 0), ("no", 14)])
def test_slow_download_can_continue_this_attempt_only_and_has_deadline(
    tmp_path, wheel, finish, expected
):
    result = shell(
        tmp_path,
        wheel
        + """
        curl() {
          echo "$*" >> calls
          if [[ "$FINISH" == yes && "$(wc -l < calls)" -eq 3 ]]; then
            cp trusted.whl "$stage/tool.whl"
            return 0
          fi
          dd if=/dev/zero bs=65536 count=1 >> "$stage/tool.whl" 2>/dev/null
          return 28
        }
        prepare_wheel
        """,
        FINISH=finish,
    )
    calls = (tmp_path / "calls").read_text().splitlines()
    assert result.returncode == expected and len(calls) == (3 if expected == 0 else 6)
    assert "已收 128 KiB" in result.stdout and all("--continue-at -" in call for call in calls)
    assert (tmp_path / ".tools/uv").exists() == (expected == 0)


@pytest.mark.parametrize(
    "first,expected,calls",
    [("ready", 0, 1), ("offline", 0, 2), ("timeout", 15, 1), ("invalid", 15, 1)],
)
def test_sync_offline_first_and_always_locked(tmp_path, first, expected, calls):
    result = shell(
        tmp_path,
        """
        stage="$PWD"
        bounded_run() {
          echo "$*" >> calls
          if [[ "$*" == *--offline* ]]; then
            case "$FIRST" in
              offline) echo 'offline'; return 1 ;;
              timeout) return 124 ;;
              invalid) echo 'lockfile needs updating'; return 1 ;;
            esac
          fi
        }
        verify_runtime() { :; }
        sync_runtime
        """,
        FIRST=first,
    )
    assert result.returncode == expected
    attempts = (tmp_path / "calls").read_text().splitlines()
    assert len(attempts) == calls and "--offline" in attempts[0]
    assert all("--locked" in a and "--no-config" in a and "--managed-python" in a for a in attempts)
    if calls == 2:
        assert "--offline" not in attempts[1]


@pytest.mark.parametrize("outer", ["", 'stage="$PWD/.tools/install.previous"'])
def test_bootstrap_preserves_interrupted_siblings_and_cleans_only_own_stage(tmp_path, outer):
    tmp_path = tmp_path / "a b'$(echo untrusted)"
    tmp_path.mkdir()
    (tmp_path / ".tools/install.previous").mkdir(parents=True)
    other = tmp_path / ".tools/install.previous/lock"
    other.write_bytes(b"preserve")
    (tmp_path / "uv.lock").write_bytes(b"locked")
    (tmp_path / "pyproject.toml").write_bytes(b"release")
    result = shell(
        tmp_path,
        outer
        + """
        curl() { return 28; }
        sleep() { :; }
        prepare_runtime desktop
        """,
    )
    assert result.returncode == 14 and result.stdout.count("下载工具") == 2
    assert list((tmp_path / ".tools").iterdir()) == [tmp_path / ".tools/install.previous"]
    assert other.read_bytes() == b"preserve"


def test_startup_timeout_reaps_only_own_builder_and_hides_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "sensitive-example")
    monkeypatch.setenv("UV_INDEX_URL", "sensitive-example")
    runtime.run_step(
        [
            sys.executable,
            "-I",
            "-c",
            'import os; assert not {"GH_TOKEN","UV_INDEX_URL"} & os.environ.keys()',
        ],
        tmp_path,
        5,
        "隔离失败",
    )
    with pytest.raises(Rejected, match="超时") as failure:
        runtime.run_step(
            ["/bin/bash", "-c", "echo sensitive-example; sleep 90"], tmp_path, 0.1, "失败"
        )
    assert "sensitive-example" not in str(failure.value)


def test_startup_relay_only_displays_known_phases(tmp_path):
    steps = []
    with pytest.raises(Rejected, match="下载中断"):
        runtime.run_step(
            ["/bin/bash", "-c", "echo '启动阶段：下载工具 sensitive-example'; sleep 1.2; exit 14"],
            tmp_path,
            5,
            "未完成",
            progress=steps.append,
        )
    assert steps == [runtime.STAGES["下载工具"]]


def test_preparation_requires_trusted_build_scripts_and_package_registry(tmp_path):
    for name in (
        "macos/Package.swift",
        *runtime.BUILD_TOOLS,
        "pyproject.toml",
        "uv.lock",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    runtime.verify_build_inputs(ROOT, tmp_path)
    lock = tmp_path / "uv.lock"
    lock.write_text(lock.read_text().replace("files.pythonhosted.org", "example.invalid"))
    with pytest.raises(Rejected, match="依赖来源"):
        runtime.verify_build_inputs(ROOT, tmp_path)
    shutil.copyfile(ROOT / "uv.lock", lock)
    (tmp_path / "macos/Package.swift").write_bytes(b"changed")
    with pytest.raises(Rejected, match="构建入口"):
        runtime.verify_build_inputs(ROOT, tmp_path)


def test_mac_preflight_uses_installed_helper_and_only_builds_after_sync(tmp_path, monkeypatch):
    helper = tmp_path / "scripts/bootstrap.sh"
    helper.parent.mkdir()
    helper.write_bytes(BOOT.read_bytes())
    steps = []
    monkeypatch.setattr(runtime, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(runtime, "verify_build_inputs", lambda current, target, baseline: None)
    monkeypatch.setattr(
        runtime,
        "run_step",
        lambda args, cwd, timeout, failure, **kw: steps.append((args, cwd, timeout)),
    )
    monkeypatch.setattr(
        desktop,
        "native_app",
        lambda mac, *, cache, release: steps.append((mac, cache, release)),
    )
    runtime.prepare_release(tmp_path, "0.5.4", lambda message: None)
    assert steps == [
        (["/usr/bin/xcrun", "--find", "swift"], tmp_path, 15),
        (["/bin/bash", BOOT, "prepare"], tmp_path, 1080),
        (tmp_path / "macos", True, "0.5.4"),
    ]
    steps.clear()
    helper.write_bytes(b"changed")
    runtime.prepare_release(tmp_path, "0.6.1", lambda message: None)
    assert steps[1] == (["/bin/bash", BOOT, "prepare"], tmp_path, 1080)
    assert steps[2] == (tmp_path / "macos", True, "0.6.1")


def test_native_cache_is_for_target_version_and_requires_signature(tmp_path, monkeypatch):
    commands = []

    def build(args, cwd, timeout, error):
        commands.append(args[0])
        if args[0] == "/bin/bash":
            assert timeout == 600
            assert args == ["/bin/bash", ROOT / "macos/Scripts/build-mac.sh", "--prepare"]
            assert cwd == tmp_path
            app = tmp_path / f".build/pack.{len(commands)}/AutoSali.app/Contents"
            (app / "MacOS").mkdir(parents=True)
            (app / "MacOS/AutoSali").write_bytes(b"fixture")
            (app / "Info.plist").write_bytes(b"fixture")
        else:
            assert args[:3] == ["/usr/bin/codesign", "--verify", "--strict"]
            assert timeout == 30

    monkeypatch.setattr(desktop, "run_step", build)
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    first = desktop.native_app(tmp_path, cache=True, release="0.5.4")
    assert desktop.native_app(tmp_path, cache=True, release="0.5.4") == first
    assert commands == ["/bin/bash", "/usr/bin/codesign"]
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    assert desktop.native_app(tmp_path, cache=True, release="0.5.4") != first
    assert len(commands) == 4


def test_service_deadline_includes_slow_health_queries(tmp_path, monkeypatch):
    checks = []
    child = SimpleNamespace(poll=lambda: None, send_signal=lambda *a: None, wait=lambda **k: 0)
    monkeypatch.setattr(local.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(local, "connected", lambda home: checks.append(True))
    monkeypatch.setattr(
        local, "time", SimpleNamespace(monotonic=lambda: len(checks) * 3, sleep=lambda s: None)
    )
    with (
        pytest.raises(Rejected, match="启动超时"),
        local.services(tmp_path, "dummy", "public", market=False),
    ):
        pytest.fail("不应启动")
    assert len(checks) == 20


def test_window_start_wait_is_bounded_and_ignores_an_old_signal(tmp_path, monkeypatch):
    (tmp_path / "window-old").write_bytes(b"ready")
    proc = SimpleNamespace(poll=lambda: None)
    clock = iter([0, 61])
    monkeypatch.setattr(desktop, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    with pytest.raises(Rejected, match="就绪信号"):
        desktop.wait_for_window(tmp_path, proc, [proc], ready=tmp_path / "window-new")
    assert (tmp_path / "window-old").read_bytes() == b"ready"


def test_after_window_ack_no_startup_deadline_is_applied(tmp_path, monkeypatch):
    ready = tmp_path / "window-new"
    ready.write_bytes(b"ready")
    elapsed = []
    proc = SimpleNamespace(poll=lambda: 0 if len(elapsed) == 3 else None)
    window = SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(
        desktop, "time", SimpleNamespace(monotonic=lambda: len(elapsed) * 100, sleep=elapsed.append)
    )
    desktop.wait_for_window(tmp_path, window, [proc], ready=ready)
    assert len(elapsed) == 3


def test_native_macro_diagnostic_is_sanitized(tmp_path, capsys):
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    script = scripts / "build-mac.sh"
    for message, expected in (
        ("SwiftUIMacros.StateMacro plugin not found", "状态宏插件"),
        ("unknown compiler error", "构建失败"),
    ):
        script.write_text(f"echo 'private-path {message} sensitive-example' >&2\nexit 1\n")
        with pytest.raises(Rejected, match=expected) as failure:
            runtime.run_step(["/bin/bash", "Scripts/build-mac.sh"], tmp_path, 5, "构建失败")
        assert "sensitive-example" not in str(failure.value) and "private-path" not in str(
            failure.value
        )
        assert capsys.readouterr() == ("", "")


def test_compatible_update_can_change_tools_but_not_run_them(tmp_path):
    from autosali.updates.payload import manifest

    current = tmp_path / "installed"
    future = tmp_path / "future"
    inputs = (*runtime.BUILD_TOOLS, "macos/Package.swift", "pyproject.toml", "uv.lock")
    files = {name: (ROOT / name).read_bytes() for name in inputs}
    for name, content in files.items():
        path = current / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (current / "SHA256SUMS").write_bytes(manifest(files))
    baseline = sha(manifest(files))
    shutil.copytree(current, future)
    for name in runtime.BUILD_TOOLS:
        (future / name).write_text("exit 31\n")
    spec = future / "pyproject.toml"
    compatible = (
        spec.read_text()
        .replace("prepare-with = [1]", "prepare-with = [1, 2]")
        .replace("line-length = 100", "line-length = 90")
        .replace("pytest>=8.3", "pytest>=8.4")
        .replace("--strict-markers", "--strict-config")
    )
    spec.write_text(compatible)
    runtime.verify_build_inputs(current, future, baseline)
    with pytest.raises(Rejected, match="清单已变化"):
        runtime.verify_build_inputs(current, future, "f" * 64)
    with pytest.raises(Rejected, match="构建入口"):
        runtime.verify_build_inputs(current, future, None)
    for profile in ("[2]", "[true]", '"1"'):
        spec.write_text(compatible.replace("[1, 2]", profile))
        with pytest.raises(Rejected, match="其他构建工具"):
            runtime.verify_build_inputs(current, future, baseline)
    spec.write_text(
        compatible.replace('build-backend = "hatchling.build"', 'build-backend = "new"')
    )
    with pytest.raises(Rejected, match="构建入口"):
        runtime.verify_build_inputs(current, future, baseline)
    spec.write_text(compatible)
    (current / "macos/Scripts/make-icon.swift").write_text("changed")
    with pytest.raises(Rejected, match="本机构建工具已变化"):
        runtime.verify_build_inputs(current, future, baseline)


def test_mac_builder_uses_installed_icon_tool_and_new_artwork(tmp_path):
    # 仅模拟系统构建命令，实际执行随本版发布的 Bash 脚本，核对工具和资源的归属。
    mac = tmp_path / "future version" / "macos"
    resource = mac / "Sources/AutoSaliCore/Resources"
    resource.mkdir(parents=True)
    scripts = mac / "Scripts"
    scripts.mkdir()
    for name in ("build-mac.sh", "make-icon.swift"):
        (scripts / name).write_text("must not run")
    (scripts / "Info.plist").write_bytes(b"future plist")
    (resource / "review.json").write_bytes(b"{}")
    (resource / "AutoSali.png").write_bytes(b"future logo")
    binary = mac / ".build/release/AutoSali"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    commands = tmp_path / "fixtures"
    commands.mkdir()
    for name, body in {
        "uname": "echo Darwin",
        "swift": 'echo "$PWD/.build/release"',
        "xcrun": 'printf "%s\\n" "$@" > "$PWD/icon.args"',
        "iconutil": "exit 0",
        "codesign": "exit 0",
        "plutil": "exit 0",
    }.items():
        cmd = commands / name
        cmd.write_text("#!/bin/bash\n" + body + "\n")
        cmd.chmod(0o700)
    subprocess.run(
        ["/bin/bash", ROOT / "macos/Scripts/build-mac.sh", "--prepare"],
        cwd=mac,
        env={"PATH": f"{commands}:/usr/bin:/bin"},
        check=True,
        capture_output=True,
        timeout=10,
    )
    args = (mac / "icon.args").read_text().splitlines()
    assert args[:2] == ["swift", str(ROOT / "macos/Scripts/make-icon.swift")]
    artwork = Path(args[-1])
    assert artwork.is_relative_to(mac / ".build")
    assert artwork.read_bytes() == b"future logo"
