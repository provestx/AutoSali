"""本机更新切换测试。只使用临时目录、空库、合成安装包和自建窗口回执。"""

import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_update import candidate, installed

from autosali import desktop, local
from autosali.control import demo, server
from autosali.settings import Rejected
from autosali.updates import manager, restart
from autosali.updates.payload import sha


def platform_mac(monkeypatch):
    for module in (manager, restart):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="darwin"))


def test_folder_installer_and_icon_pick_same_version_only_after_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    root = installed(tmp_path / "Downloads")
    home = local.private(tmp_path / "data")
    agent = manager.Manager(home, root)
    new = "0.6.99"
    raw = candidate(tmp_path, new).read_bytes()
    offer = {"version": new, "digest": sha(raw), "bytes": len(raw), "commit": "1" * 40}
    platform_mac(monkeypatch)
    monkeypatch.setattr(manager, "snapshot", lambda _: tmp_path / "test.dump")
    monkeypatch.setattr(manager, "prepare_release", lambda *args: None)
    agent.install(raw, sha(raw), offer, for_restart=True)
    state = agent.report()
    dest = local.versions() / ("AutoSali-" + new)
    assert state["canActivate"] and Path(state["installedPath"]) == dest
    assert not (root.parent / dest.name).exists()
    assert desktop.next_release(home, root, source=True) == dest
    assert desktop.next_release(home, local.versions() / root.name) == dest
    ran = []
    monkeypatch.setattr(restart, "open_window", lambda path, *_: ran.append(path))
    request = {"op": "activate", "channel": "software", "target": new, "confirmed": True}
    for values in [{"confirmed": False}, {"channel": "model"}, {"target": "0.6.89"}, {"file": "x"}]:
        with pytest.raises(Rejected):
            agent.execute({**request, **values})
    assert not ran
    monkeypatch.setattr(
        restart, "stop_previous", lambda *_: (_ for _ in ()).throw(Rejected("占用"))
    )
    with pytest.raises(Rejected, match="占用"):
        agent.execute(request)
    assert agent.report()["canActivate"] and not ran
    monkeypatch.setattr(restart, "stop_previous", lambda *_: None)
    agent.execute(request)
    assert ran == [dest]
    target = agent.state["installed"]
    agent.state["installed"] = {**target, "path": str(root)}
    with pytest.raises(Rejected):
        agent.execute(request)
    agent.state["installed"] = target
    (dest / "scripts/mac.sh").write_text("exit 0")
    with pytest.raises(Rejected):
        agent.execute(request)
    assert ran == [dest]


def test_busy_retry_never_takes_a_foreign_lock(tmp_path):
    with local.exclusive(tmp_path, "service.lock"):
        with (
            pytest.raises(Rejected, match="维护"),
            desktop.launch_slot(tmp_path, "desktop", timeout=0),
        ):
            pytest.fail("不能抢锁")
        with pytest.raises(Rejected, match="继续切换"):
            restart.stop_previous(tmp_path, lambda _: None, timeout=0)
        with pytest.raises(local.Busy), desktop.launch_slot(tmp_path, "backup"):
            pytest.fail("维护操作不复用窗口")
    with desktop.launch_slot(tmp_path, "public", timeout=0) as reopen:
        assert reopen is False
        assert not restart.ready(tmp_path)
    assert restart.ready(tmp_path)


@pytest.mark.parametrize(
    "state", ["paused", "blocked", "starting", "monitoring", "active", "finishing"]
)
def test_cannot_restart_while_demo_is_live(state):
    controller = object.__new__(demo.DemoController)
    controller.closed = controller.pending = controller.busy = False
    controller.view = {"state": state}
    assert not controller.can_restart()
    controller.view = {"state": "ended", "pending": True}
    assert not controller.can_restart()


def test_restart_requires_matching_backend_and_idle_session():
    c = object.__new__(server.Control)
    c.lease = SimpleNamespace(heartbeat=lambda: None)
    c.managed = True
    c.demo = SimpleNamespace(can_restart=lambda: False)
    c.account = None
    c.stopping = False
    c.task = None
    check = {"op": "stopForUpdate", "version": local.VERSION, "confirmed": True}
    for extra in [{"version": "0.1.0"}, {"confirmed": False}, {"confirmed": 1}, {"extra": "value"}]:
        with pytest.raises(Rejected):
            c.handle({**check, **extra})
    assert c.handle(check) == {"blocked": "session"}
    c.task = SimpleNamespace(done=lambda: False)
    assert c.handle(check) == {"blocked": "research"}
    assert not c.stopping
    c.task = None
    c.demo = SimpleNamespace(can_restart=lambda: True)
    assert c.handle(check) == {"stopping": True}
    with pytest.raises(Rejected):
        c.handle({"op": "run"})


def test_real_old_service_exits_before_next_start():
    pytest.importorskip("pgserver")
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
        home = Path(folder)
        running = threading.Event()
        failures = []

        def launch():
            try:
                with (
                    local.exclusive(home, "service.lock"),
                    local.cluster(home) as dsn,
                    local.services(
                        home, dsn, "public", market=False, quiet=True, reopenable=True
                    ) as procs,
                ):
                    running.set()
                    assert procs[0].wait(timeout=20) == 0
                    time.sleep(0.2)
            except Exception as exc:  # noqa: BLE001  将测试线程的异常传回主线程
                failures.append(exc)
                running.set()

        worker = threading.Thread(target=launch)
        worker.start()
        assert running.wait(30) and not failures
        with desktop.launch_slot(home, "desktop", timeout=0) as reopen:
            assert reopen
        assert local.connected(home)
        restart.stop_previous(home, lambda _: None, timeout=12)
        worker.join(10)
        assert not failures and not worker.is_alive()
        assert restart.ready(home) and not local.connected(home)
        assert not (home / "pg16/postmaster.pid").exists()
        with desktop.launch_slot(home, "desktop", timeout=0) as reopen:
            assert not reopen


def test_switch_checks_this_window_not_an_old_log(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    entry = folder / "mac.sh"
    entry.write_text("echo 启动阶段：管理窗口已显示 > launch.log\nexit 1\n")
    with pytest.raises(Rejected, match="原窗口"):
        restart.open_window(tmp_path, lambda _: None, timeout=2)
    entry.write_text('test "$1" = desktop || exit 1\necho 启动阶段：管理窗口已显示\nsleep 1\n')
    phases = []
    restart.open_window(tmp_path, phases.append, timeout=2)
    assert phases == ["管理窗口已显示"]


@pytest.mark.parametrize("collision", [False, True])
def test_first_folder_start_unifies_icon_without_overwriting_another_install(
    tmp_path, monkeypatch, collision
):
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    source = installed(tmp_path / "Downloads")
    home = local.private(tmp_path / "data")
    parent = local.versions()
    parent.parent.parent.mkdir(parents=True)
    local.private(parent.parent)
    local.private(parent)
    dest = parent / source.name
    m = manager.Manager(home, source)
    raw = (source.parent / (source.name + ".zip")).read_bytes()
    item = {"version": local.VERSION, "path": str(source), "hash": manager.inventory(source)}
    offer = {"version": local.VERSION, "digest": sha(raw), "bytes": len(raw), "commit": "1" * 40}
    m.commit("software", "已安装", installed=item, softwareOffer=offer)
    (source / ".private-user-setting").write_text("保留")
    if collision:
        dest.mkdir()
        (dest / "original").write_text("现有副本")
        with pytest.raises(Rejected):
            desktop.align_launcher(home, source)
        assert (dest / "original").read_text() == "现有副本"
        assert manager.Manager(home, source).state["installed"] == item
        return
    m.commit("software", "摘要已变化", softwareOffer={**offer, "digest": "f" * 64})
    with pytest.raises(Rejected):
        desktop.align_launcher(home, source)
    assert not dest.exists()
    m.commit("software", "已确认", softwareOffer=offer)
    desktop.align_launcher(home, source)
    installed_record = manager.Manager(home, source).state["installed"]
    assert desktop.verified_target(installed_record) == dest and installed_record["managed"]
    assert manager.inventory(source) == manager.inventory(dest)
    assert not (dest / ".private-user-setting").exists()
    assert (source / ".private-user-setting").read_text() == "保留"
    with monkeypatch.context() as patch:
        patch.setattr(desktop, "VERSION", "0.6.1")
        patch.setattr(local, "VERSION", "0.6.1")
        assert desktop.next_release(home, parent / "AutoSali-0.6.1") == dest


def test_direct_download_repairs_finder_before_database(monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as short:
        _direct_download(Path(short).resolve(), monkeypatch)


def _direct_download(tmp_path, monkeypatch):
    from autosali.updates import delivery, runtime

    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    home = local.private(tmp_path / "data")
    parent = local.versions()
    parent.parent.parent.mkdir(parents=True)
    local.private(parent.parent)
    local.private(parent)
    source = installed(tmp_path / "Downloads")
    old = {"version": "0.6.13", "path": str(parent / "AutoSali-0.6.13"), "managed": True}
    agent = manager.Manager(home, source)
    agent.commit("software", "旧安装", installed=old)
    marker = home / "release"
    marker.write_text("0.6.14\n")
    with monkeypatch.context() as patch:
        patch.setattr(local, "VERSION", "0.6.13")
        with pytest.raises(Rejected, match="禁止旧程序自动降级"), local.cluster(home):
            pytest.fail("不得进入旧数据库")
    raw = (source.parent / (source.name + ".zip")).read_bytes()
    offer = {"version": local.VERSION, "digest": "f" * 64, "bytes": len(raw), "commit": "1" * 40}
    monkeypatch.setattr(delivery, "fetch", lambda channel: offer)
    with pytest.raises(Rejected):
        desktop.align_launcher(home, source)
    assert manager.Manager(home, source).state["installed"] == old
    offer["digest"] = sha(raw)

    def fail(*args):
        raise Rejected("构建失败")

    monkeypatch.setattr(runtime, "prepare_release", fail)
    with pytest.raises(Rejected, match="构建失败"):
        desktop.align_launcher(home, source)
    assert manager.Manager(home, source).state["installed"] == old
    monkeypatch.setattr(runtime, "prepare_release", lambda *args: None)
    target = parent / source.name
    with monkeypatch.context() as patch:
        patch.chdir(source)
        patch.setattr(local, "directory", lambda: home)
        patch.setattr(local, "connected", lambda _: False)
        patch.setattr(local, "sys", SimpleNamespace(platform="darwin"))

        def launch(executable, args):
            assert Path.cwd() == target
            assert executable == "/bin/bash" and args == ["/bin/bash", "scripts/mac.sh", "desktop"]
            raise SystemExit(0)

        patch.setattr(local.os, "execv", launch)
        with pytest.raises(SystemExit) as switched:
            local.run("public")
        assert switched.value.code == 0
    assert desktop.align_launcher(home, source) == target
    with monkeypatch.context() as patch:
        patch.setattr(desktop, "VERSION", "0.6.1")
        patch.setattr(local, "VERSION", "0.6.1")
        assert desktop.next_release(home, parent / "AutoSali-0.6.1") == target
    assert marker.read_text() == "0.6.14\n" and not (home / "pg16").exists()
