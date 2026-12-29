"""900 秒头的更新入口、独立观察时间线、修订和会话隔离。仅用合成行情。"""

import json
from dataclasses import asdict

import pytest
from test_components import CHECK, RULE, ModelGit, catalog, command, multi_package, package
from test_provmo3m import BTC, clock, minute, rows
from test_provmo_clock import CUT, T, issue, mature, seed
from test_provmo_clock import journal as clock_journal

from autosali.provmo3m import MINUTE, PUBLIC, STEP
from autosali.provmo3m.schedule import Schedule
from autosali.provmo3m.tape import Tape
from autosali.settings import Rejected
from autosali.strategies.contract import encode
from autosali.updates import components, model_library
from autosali.updates.manager import Manager
from autosali.updates.payload import sha

journal = clock_journal
END = T + 900_000
AS_OF = T - 5000


def snapshot(obj):
    files, _ = catalog("model", [obj])
    row = json.loads(files["catalog.json"])["entries"][0]
    return components.verify(encode(obj), row, "model")


@pytest.mark.parametrize("periods", [(900,), (900, 180, 86400), (300, 1800, 900, 180, 86400)])
def test_head_set_is_declared_and_cannot_grant_execution(periods):
    obj = multi_package(periods=periods)
    model = snapshot(obj)
    assert model.horizons == periods and model.observation == 900
    for h in periods:
        score = model.score(h, [1, 2, 3, 6], [10, 20, 30, 50])
        assert score["horizonSeconds"] == h and not score["executionEnabled"]
        if h not in (900, 180):
            with pytest.raises(Rejected):
                model.observing(h)
    with pytest.raises(Rejected):
        model.head(600)
    for h in [900, 300, 1800, 86400]:
        assert components.reason("strategy", dict(asdict(RULE), horizonSeconds=h))
    assert components.reason("strategy", asdict(RULE)) is None


@pytest.mark.parametrize(
    "error", ["old", "default", "dup", "bad", "gap", "extra", "vector", "bar", "float"]
)
def test_invalid_manifest_or_layer_never_falls_back(error):
    obj = multi_package()
    manifest = obj["manifest"]
    if error == "old":
        manifest["minProtocol"] = "1.0.0"
    elif error == "default":
        manifest["defaultHorizonSeconds"] = 300
    elif error == "dup":
        manifest["heads"][1]["horizonSeconds"] = 900
    elif error == "bad":
        manifest["heads"][0]["horizonSeconds"] = 600
    elif error == "gap":
        del obj["weights"]["900"]
    elif error == "extra":
        obj["vectors"]["60"] = obj["vectors"]["180"]
    elif error == "vector":
        obj["vectors"]["900"]["expected"]["pUp"] += 1
    elif error == "bar":
        manifest["heads"][0]["barSeconds"] = 900
    else:
        manifest["defaultHorizonSeconds"] = 900.0
    with pytest.raises((ValueError, TypeError)):
        snapshot(obj)


def test_install_choose_and_restore_by_digest(tmp_path, monkeypatch):
    a, b = package(), multi_package()
    ModelGit(a, b).attach(monkeypatch)
    manager = Manager(tmp_path, tmp_path)
    manager.execute(CHECK)
    keys = [sha(encode(m)) for m in (a, b)]

    def send(key, op, **extra):
        manager.execute({**command(manager.report(), key, op), **extra})

    for key in keys:
        send(key, "install")
        send(key, "select")
    frozen = model_library.active(tmp_path)
    assert frozen.observation == 900
    state = manager.report()
    assert state["components"]["rows"][0]["offlineHorizons"] == [300, 1800]
    for value in (True, "180", 1800, 300, 86400, 600, 900):
        with pytest.raises(Rejected):
            send(keys[1], "select", horizonSeconds=value)
    send(keys[1], "select", horizonSeconds=180)
    assert model_library.active(tmp_path).observation == 180
    assert frozen.observation == 900
    with pytest.raises(Rejected):
        manager.execute(command(state, keys[0], "rollback"))
    send(keys[0], "rollback")
    assert model_library.active(tmp_path).horizons == (180, 86400)
    send(keys[1], "rollback")
    assert model_library.active(tmp_path).observation == 180
    with pytest.raises(Rejected):
        send(keys[0], "select", horizonSeconds=900)
    assert frozen == snapshot(b)


def labels(db):
    return db.execute(
        "SELECT session_id,horizon_seconds,target_start_ms,target_end_ms,revision,status,available_at_ms,return_bps FROM component_label WHERE prediction_id IN (SELECT prediction_id FROM component_prediction WHERE symbol=?) ORDER BY revision",
        (BTC,),
    ).fetchall()


def endpoint(tape, current, px, shift=0):
    ready, mono = clock(current[0])
    with tape.db:
        tape.bars(
            BTC,
            PUBLIC,
            [minute(END - MINUTE, px)],
            clock(current[0] - 1),
            (ready + shift, mono + shift),
            "fixture",
        )
        tape.settle()


def test_900_prediction_matures_only_on_its_own_clock_and_restores(journal):
    tape, recorder, current = journal
    tape.component = snapshot(multi_package())
    db = tape.db
    seed(tape)
    issue(tape, recorder, current, AS_OF + 1)
    assert db.execute(
        "SELECT session_id,horizon_seconds,available_at_ms FROM component_session"
    ).fetchall() == [(tape.sid, 900, AS_OF + 1)]
    assert db.execute(
        "SELECT horizon_seconds,target_start_ms,target_end_ms,cutoff_ms,available_at_ms FROM component_prediction WHERE symbol=?",
        (BTC,),
    ).fetchall() == [(900, T, END, AS_OF, AS_OF + 1)]
    mature(tape, current)
    assert any(r["status"] == "mature" and r["targetEndMs"] == T + STEP for r in rows(db, "label"))
    assert not labels(db)
    before = db.execute("SELECT * FROM component_prediction").fetchall()
    # 原采集已结束。新进程选择另一周期仍须按旧样本冻结的身份和时效结算。
    restarted = Tape(db, recorder.books, {}, clock=tape.clock, monotonic=tape.monotonic)
    restarted.component = tape.component.observing(180)
    current[0] = END - 1
    with db:
        restarted.settle()
    assert not labels(db)
    with db:
        restarted.bars(
            BTC,
            PUBLIC,
            [minute(T + i * MINUTE) for i in range(14)],
            clock(END - 5),
            clock(END - 1),
            "fixture",
        )
    current[0] = END + 5
    endpoint(restarted, current, "105", 1)
    assert not labels(db)  # 行情尚差 1 纳秒，禁止提前使用
    current[0] += 1
    with db:
        restarted.settle()
    assert labels(db) == [(tape.sid, 900, T, END, 1, "mature", END + 6, 500.0)]
    current[0] += 20
    endpoint(restarted, current, "101")
    assert labels(db)[-1] == (tape.sid, 900, T, END, 2, "mature", END + 26, 100.0)
    assert db.execute("SELECT * FROM component_prediction").fetchall() == before


def test_new_grid_independent_of_legacy_scores_and_late_data(journal):
    tape, recorder, current = journal
    tape.component = snapshot(multi_package(periods=(900,)))
    tape.model = None
    seed(tape)
    schedule = issue(tape, recorder, current, AS_OF + 1)
    assert not rows(tape.db, "prediction")
    assert tape.db.execute("SELECT count(*) FROM component_prediction").fetchone() == (2,)
    current[0] += STEP
    schedule.issue(tape, recorder, current[0])
    assert tape.db.execute("SELECT count(*) FROM component_prediction").fetchone() == (2,)
    current[0] = END + 120001
    with tape.db:
        tape.settle()
    assert labels(tape.db)[0][5:] == ("missing", current[0], None)


def test_new_grid_requires_timely_receipt_and_cutoff(journal):
    tape, recorder, current = journal
    tape.component = snapshot(multi_package())
    seed(tape)
    current[0] = T
    Schedule(CUT - 1).issue(tape, recorder, T)
    assert not tape.db.execute("SELECT 1 FROM component_prediction").fetchall()


def test_offline_observe_entry_and_read_only_results(journal, tmp_path, monkeypatch, capsys):
    from autosali.provmo3m import __main__ as cli
    from autosali.provmo3m import capture
    from autosali.provmo3m.observation import ObservationSchedule

    tape, recorder, current = journal
    model = snapshot(multi_package(periods=(900,)))
    monkeypatch.setattr(cli, "data_home", lambda: tmp_path)
    monkeypatch.setattr(cli, "load", lambda home: pytest.fail("独立入口不能依赖旧版模型"))
    monkeypatch.setattr(model_library, "active", lambda home: model)

    def start(home, legacy, *, observation):
        assert home == tmp_path and legacy is None and observation == model
        tape.component = observation
        seed(tape)
        current[0] = AS_OF + 1
        ObservationSchedule(CUT - 10, standalone=True).issue(tape, recorder, current[0])
        assert not rows(tape.db, "prediction")
        assert not rows(tape.db, "sample")
        recorder.done.set()
        monkeypatch.setattr(recorder.worker, "join", lambda timeout: None)
        return recorder

    monkeypatch.setattr(capture, "start", start)
    assert cli.main(["observe", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert cli.main(["observations", "900"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["observations"]) == 2
    assert all(r["status"] == "pending" and r["targetEndMs"] == END for r in result["observations"])
    assert cli.main(["observations", "180"]) == 0
    assert not json.loads(capsys.readouterr().out)["observations"]
    current[0] = END + 24 * 3600 * 1000
    with tape.db:
        tape.settle()
    assert labels(tape.db)[0][5:] == ("missing", current[0], None)
    assert not tape.db.execute("SELECT 1 FROM component_pending").fetchall()


def test_unsealed_and_late_observations_never_get_labels(journal):
    from autosali.provmo3m.observation import ObservationSchedule

    tape, recorder, current = journal
    tape.component = snapshot(multi_package())
    seed(tape)
    current[0] = AS_OF + 1

    def delay(statement):
        if statement == "COMMIT":
            current[0] = T

    tape.db.set_trace_callback(delay)
    ObservationSchedule(CUT - 1).issue(tape, recorder, current[0])
    assert any(r["status"] == "component_unsealed" for r in rows(tape.db, "health"))
    assert tape.db.execute("SELECT count(*) FROM component_prediction").fetchone() == (0,)
    assert tape.db.execute("SELECT count(*) FROM component_pending").fetchone() == (0,)


def test_offline_180_and_900_clocks_are_independent(journal):
    from autosali.provmo3m.observation import ObservationSchedule

    tape, recorder, current = journal
    tape.component = snapshot(multi_package()).observing(180)
    seed(tape)
    current[0] = CUT + 1
    ObservationSchedule(CUT - 1, standalone=True).issue(tape, recorder, current[0])
    mature(tape, current)
    assert labels(tape.db) == [(tape.sid, 180, T, T + STEP, 1, "mature", T + STEP + 500, 0)]
    assert not rows(tape.db, "prediction")
    assert not rows(tape.db, "label")


def test_common_calendar_and_independent_cutoffs(journal):
    from autosali.provmo3m.observation import next_target

    start = T - 1
    times = []
    for _ in range(96):
        start = next_target(start, 900)
        times.append(start)
    assert times[:-1] == [T + i * 900000 for i in range(95)]
    assert times[-1] == T + 86400000
    assert next_target(T + 84600000, 180) == T + 84600000 + 180000
    tape, recorder, current = journal
    tape.component = snapshot(multi_package())
    seed(tape)
    schedule = issue(*journal)
    assert not tape.db.execute("SELECT 1 FROM component_prediction").fetchall()
    current[0] = AS_OF
    schedule.issue(tape, recorder, current[0])
    assert tape.db.execute("SELECT DISTINCT cutoff_ms FROM component_prediction").fetchall() == [
        (AS_OF,)
    ]


def test_interior_gap_and_late_bar_revision(journal):
    tape, recorder, current = journal
    tape.component = snapshot(multi_package())
    seed(tape)
    issue(tape, recorder, current, AS_OF + 1)
    current[0] = END + 10
    with tape.db:
        tape.bars(
            BTC,
            PUBLIC,
            [minute(T + i * MINUTE) for i in range(-1, 15) if i != 8],
            clock(END + 2),
            clock(END + 4),
            "fixture",
        )
        tape.settle()
    assert not labels(tape.db)
    current[0] = END + 120001
    with tape.db:
        tape.settle()
    assert labels(tape.db)[0][5] == "missing"
    with tape.db:
        tape.bars(
            BTC,
            PUBLIC,
            [minute(T + 8 * MINUTE)],
            clock(current[0] - 1),
            clock(current[0]),
            "fixture",
        )
    assert [x[5] for x in labels(tape.db)] == ["missing", "mature"]
    paths = [
        json.loads(x[0])
        for x in tape.db.execute(
            "SELECT bar_ids FROM component_path WHERE prediction_id IN (SELECT prediction_id FROM component_prediction WHERE symbol=?) ORDER BY revision",
            (BTC,),
        )
    ]
    assert [len(x) for x in paths] == [16, 16] and paths[0][9] is None and all(paths[1])
