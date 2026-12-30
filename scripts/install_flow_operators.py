"""安装随宿主固定的配对算子，不启动服务或变更模型选择。"""

import json
import sys

from autosali.abi.flow_install import install
from autosali.settings import Rejected

if __name__ == "__main__":
    try:
        print(json.dumps(install(), ensure_ascii=False, indent=2))
    except Rejected as error:
        sys.exit(str(error))
