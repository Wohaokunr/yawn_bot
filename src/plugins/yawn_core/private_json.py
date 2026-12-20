"""账号和设备档案共用的原子写入。调用方持有对应的数据锁。"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp 独占创建，POSIX 上权限为 0600，Windows 上沿用数据目录的 ACL。
    fd, name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1, sort_keys=True)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
