"""本地导出及独立公开影子采集，均不打开账户或模拟执行服务。"""

import json
import sys
from pathlib import Path

from ..demo_three import load
from ..settings import data_home
from .export import save


def main(argv):
    try:
        home = data_home()
        if len(argv) == 3 and argv[0] == "export":
            result = save(home, argv[1], Path(argv[2]))
        elif len(argv) == 2 and argv[0] == "shadow" and 1 <= int(argv[1]) <= 86400:
            from .capture import start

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
