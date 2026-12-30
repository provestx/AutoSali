"""只读检查独立模拟版的 GitHub 签名、完整原件和策略兼容性。无选择或账户写入。"""

import argparse
import json
import sys

from autosali.abi import demo_flow, flow_source
from autosali.settings import Rejected


def check(version):
    origin = flow_source.source(version)
    materials = demo_flow.inspect(origin.manifest, origin.read)
    origin.confirm()
    return {
        "schema": demo_flow.SCHEMA,
        "commit": origin.commit,
        "manifestSha256": materials.digest,
        "version": materials.entries[1]["version"],
        "weightsSha256": materials.entries[2]["artifactSha256"],
        "strategySha256": materials.entries[3]["artifactSha256"],
        "members": len(materials.members),
        "selection": list(materials.binding.digests),
        "runtimeChecked": False,
        "activated": False,
        "tradingAuthority": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(check(args.version), ensure_ascii=False, indent=2))
    except Rejected as e:
        sys.exit(str(e))
    except (ValueError, TypeError, OSError, KeyError, RecursionError):
        sys.exit("无法确认独立模拟版来源或原件，当前选择不变。")
