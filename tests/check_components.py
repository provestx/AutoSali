"""用同一份 Swift 二进制模拟两轮组件发布。仅在临时目录替换 GitHub 传输层。"""

import json
import os
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "macos"


def fixture(channel):
    import pytest

    from autosali.strategies import __main__ as strategies
    from autosali.updates import __main__ as updates
    from autosali.updates import simulation, unified
    from autosali.updates.model_source import ModelSource

    sys.path.insert(0, str(ROOT / "tests"))
    from test_components import (
        RULE,
        ModelGit,
        extended_package,
        multi_package,
        package,
        strategy_git,
    )

    root = Path.cwd()
    assert root.name.startswith("components-check-") and (root / "ComponentCheck").is_file()
    assert Path(os.environ["AUTOSALI_HOME"]).resolve() == root / "isolated"
    marker = root / "revision"
    rev = marker.read_text() if marker.exists() else "legacy"
    sys.argv = sys.argv[:1]

    def offline(*args, **kwargs):
        raise AssertionError("离线阶段禁止访问发布源")

    with pytest.MonkeyPatch.context() as patch:
        if rev in ("replay", "deployment"):
            folder = (
                Path((root / ("historical" if rev == "replay" else "deployment")).read_text())
                / "mirror"
            )

            def replay_read(host, path, accept, limit, **kwargs):
                assert host == "api.github.com"
                raw = (folder / (path.split("/")[-1] or "ProvMO")).read_bytes()
                assert len(raw) <= limit
                return raw

            patch.setattr(ModelSource, "__init__", lambda self: None)
            patch.setattr(ModelSource, "_read", staticmethod(replay_read))
        elif rev == "official":
            from autosali.strategies import source

            folder = Path((root / "official").read_text())

            def strategy_read(url, limit):
                if url != source.HEAD:
                    assert url.startswith("https://raw.githubusercontent.com/provestx/AutoSali/")
                raw = (folder / url.split("/")[-1]).read_bytes()
                assert len(raw) <= limit
                return raw

            patch.setattr(source, "_get", strategy_read)
        elif rev == "offline":
            patch.setattr(ModelSource, "_read", offline)
            patch.setattr("autosali.strategies.source._get", offline)
        elif rev == "legacy" and channel == "strategies":
            strategy_git(patch)
        elif rev == "legacy":
            folders = json.loads((root / "legacy.json").read_bytes())
            git = ModelGit()
            git.record["commit"]["commit"].update(
                message="历史主线", tree={"sha": git.build({"releases": {}})}
            )
            git.attach(patch)

            def read(host, path, accept, limit, **kwargs):
                if not path.startswith("/contents/"):
                    return git.read(host, path, accept, limit, **kwargs)
                for module, sub in (
                    (simulation, simulation.FOLDER),
                    (unified, "research/unified/candidate"),
                ):
                    for name in ("current.json", module.NAME):
                        if path == f"/contents/{sub}/{name}?ref={module.COMMIT}":
                            data = (Path(folders[module.BUILD]) / name).read_bytes()
                            assert len(data) <= limit
                            return data
                raise AssertionError("不允许的资源")

            patch.setattr(ModelSource, "_read", staticmethod(read))
        else:
            from test_intent_abi import example

            assert rev in ("1", "2", "3", "4", "5", "6")
            models = [
                package(),
                extended_package(),
                multi_package(),
                multi_package("9.1.1", periods=(900,), intercept=207),
                json.loads(example(1)[0]),
                json.loads(example(2)[0]),
            ]
            ModelGit(*models[: int(rev)], revision=int(rev)).attach(patch)
            strategy_git(
                patch,
                *[RULE, replace(RULE, version="8.9.0", stopLossBps=32)][: int(rev)],
                *[example(n)[1] for n in range(1, int(rev) - 3)],
                revision=int(rev),
            )
        return (updates if channel == "updates" else strategies).main()


def run():
    from autosali.updates import simulation, unified

    subprocess.run(["swift", "build", "--target", "AutoSaliCore", "-j", "3"], cwd=MAC, check=True)
    target = Path(
        subprocess.check_output(["swift", "build", "--show-bin-path"], cwd=MAC, text=True).strip()
    )
    with TemporaryDirectory(prefix="components-check-") as temp:
        root = Path(temp).resolve()
        binary = root / "ComponentCheck"
        subprocess.run(
            [
                "swiftc",
                "-parse-as-library",
                "-I",
                target / "Modules",
                MAC / "Scripts/ComponentCheck.swift",
                *(target / "AutoSaliCore.build").glob("*.swift.o"),
                "-o",
                binary,
            ],
            check=True,
        )
        wrapper = root / ".venv/bin/python"
        wrapper.parent.mkdir(parents=True)
        command = shlex.join([sys.executable, "-IB", str(Path(__file__).resolve()), "--fixture"])
        wrapper.write_text(
            '#!/bin/sh\ncase "$*" in\n'
            f'"-I -m autosali.updates") exec {command} updates ;;\n'
            f'"-I -B -m autosali.strategies") exec {command} strategies ;;\n'
            "*) exit 2 ;;\nesac\n"
        )
        wrapper.chmod(0o700)
        for name in ("strategies", "updates"):
            stub = root / "src/autosali" / name / "__main__.py"
            stub.parent.mkdir(parents=True)
            stub.touch()
        env = {
            "AUTOSALI_HOME": str(root / "isolated"),
            "HOME": str(root),
            "PATH": os.environ["PATH"],
        }
        folders = {
            simulation.BUILD: os.getenv("TEST_PROVMO_SIMULATION"),
            unified.BUILD: os.getenv("TEST_PROVMO_UNIFIED"),
        }
        legacy = all(folders.values())
        if path := os.getenv("AUTOSALI_TEST_DEPLOYMENT"):
            (root / "deployment").write_text(path)
        if path := os.getenv("AUTOSALI_TEST_HISTORICAL"):
            (root / "historical").write_text(path)
        if path := os.getenv("AUTOSALI_TEST_STRATEGY"):
            (root / "official").write_text(path)
        if legacy:
            (root / "legacy.json").write_text(json.dumps(folders))
        subprocess.run(
            [binary, root, *(["--legacy"] if legacy else []), *sys.argv[1:]],
            cwd=root,
            env=env,
            check=True,
            timeout=180,
        )


if __name__ == "__main__":
    if (
        len(sys.argv) == 3
        and sys.argv[1] == "--fixture"
        and sys.argv[2] in ("strategies", "updates")
    ):
        raise SystemExit(fixture(sys.argv[2]))
    run()
