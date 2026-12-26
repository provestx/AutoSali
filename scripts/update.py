"""开发者兼容入口，与 AutoSali 更新中心共用已安装的更新器。"""

from autosali.updates.__main__ import terminal

if __name__ == "__main__":
    raise SystemExit(terminal())
