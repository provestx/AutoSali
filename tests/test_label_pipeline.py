"""用跨调度周期完成的 Future 检验标签队列，不计入真实网络性能。"""

from concurrent.futures import Future

from test_demo_fifteen import Frozen, T
from test_market_reliability import Ledger

from autosali import demo_fifteen as fifteen


class BetweenTicks:
    def __init__(self):
        self.submitted = []

    def submit(self, fn, features, prior):
        self.submitted.append(prior["decisionId"])
        return Future()

    def shutdown(self, **kwargs):
        pass


def queue(size):
    model = Frozen()
    run = fifteen.Run(model, model.policy, 5, T + 100)
    run.labels = BetweenTicks()
    session = Ledger()
    session.at = T + 100
    session._state.update(
        pending=True,
        fifteenDue=[
            {
                "targetStart": T - fifteen.STEP,
                "targetEnd": T,
                "decisionId": str(i),
                "instId": f"C{i}-USDT-SWAP",
                "horizon_seconds": 900,
            }
            for i in range(size)
        ],
    )
    return run, session


def test_refill_after_completed_batch_on_same_tick():
    run, session = queue(300)
    while session.at < run.next - fifteen.MINUTE:
        run._label(session, session.at)
        assert len(run.label_tasks) <= 8
        for key, task in run.label_tasks.items():
            task.set_result({"kind": "forecast", "decisionId": key})
        session.at += 12000
    assert len(session.events) == 300
    assert len(set(run.labels.submitted)) == len(run.labels.submitted) == 300
    assert not session._state["fifteenDue"]
    assert session._view["fifteenDueCount"] == 0
    run.close()


def test_partial_refill_respects_backoff_and_checkpoint_crossing_cutoff():
    run, session = queue(20)
    session.at = run.next - fifteen.MINUTE - 5000
    run._label(session, session.at)
    run.label_tasks["0"].set_exception(ValueError())
    run.label_tasks["1"].set_result({"kind": "forecast", "decisionId": "1"})
    session.at += 1000
    run._label(session, session.at)
    assert set(run.label_tasks) == {str(i) for i in range(2, 10)}
    assert session._state["fifteenDue"][-1]["retryAt"] == session.at + 10000
    save = session._save

    def delayed_save(*events, **changes):
        save(*events, **changes)
        session.at = run.next - fifteen.MINUTE

    session._save = delayed_save
    run.label_tasks["2"].set_result({"kind": "forecast", "decisionId": "2"})
    run._label(session, session.at)
    assert len(run.labels.submitted) == 10
    assert len(session.events) == 2
    assert len(session._state["fifteenDue"]) == 18
    run.close()


def test_stop_filling_if_first_submission_crosses_cutoff():
    run, session = queue(9)
    session.at = run.next - fifteen.MINUTE - 1
    submit = run.labels.submit

    def delayed_submit(*args):
        task = submit(*args)
        session.at += 1
        return task

    run.labels.submit = delayed_submit
    run._label(session, session.at)
    assert run.labels.submitted == ["0"]
    assert len(session._state["fifteenDue"]) == 9
    run.close()
