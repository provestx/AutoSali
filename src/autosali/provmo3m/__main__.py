"""本地导出及独立公开影子采集，均不打开账户或模拟执行服务。"""

import json
import sys
from pathlib import Path

from ..demo_three import load
from ..settings import data_home
from .export import save


def main(argv):
    try:
        if len(argv) in (3, 4) and argv[0] == "audit":
            from .audit import audit

            result = audit(Path(argv[2]), argv[1], int(argv[3]) if len(argv) == 4 else None)
        elif len(argv) == 3 and argv[0] == "export":
            result = save(data_home(), argv[1], Path(argv[2]))
        elif len(argv) == 1 and argv[0] == "replay-combination":
            from ..updates.research_replay import compose, request_row

            result = compose(request_row(sys.stdin.buffer))
        elif len(argv) == 3 and argv[0] == "replay-base":
            from ..updates.payload import read
            from ..updates.research_replay import base_forecast, request_row

            result = base_forecast(
                read(Path(argv[1]), 2 * 1024 * 1024), argv[2], request_row(sys.stdin.buffer)
            )
        elif len(argv) == 2 and argv[0] == "observations":
            from .observation import results

            result = results(data_home(), int(argv[1]))
        elif len(argv) == 2 and argv[0] in ("shadow", "observe") and 1 <= int(argv[1]) <= 86400:
            from .capture import start

            home = data_home()
            if argv[0] == "observe":
                from ..updates.model_library import active

                snapshot = active(home)
                if snapshot is None:
                    raise ValueError
                recorder = start(home, None, observation=snapshot)
            else:
                recorder = start(home, load(home))
            if not recorder:
                raise ValueError
            try:
                recorder.done.wait(int(argv[1]))
            finally:
                recorder.close()
                recorder.worker.join(5)
            if recorder.issue or recorder.worker.is_alive():
                raise ValueError
            result = {"dropped": recorder.dropped}
        else:
            raise ValueError
    except FileNotFoundError:
        print(json.dumps({"ok": False, "empty": True}))
        return 2
    except Exception:  # noqa: BLE001 -- 进程边界不回显路径或异常。
        print(json.dumps({"ok": False, "empty": False}))
        return 1
    print(json.dumps(dict(ok=True, **result)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
