"""进程信息接口。

v1.40：「结束程序」已整体移除——结束方式改为在启动脚本所在终端按 Ctrl+C
（start.ps1 已改为前台驻留并在退出时收尾前后端），重新运行 start.ps1 即可
一键重启并加载新版本。因此：

* ``POST /api/system/shutdown`` 已删除；
* ``.waragent-run.json`` 运行时记录不再使用（start.ps1 只按端口清理旧实例）。

仅保留一个只读的 ``GET /api/system/runtime``，供前端 / 排查确认后端进程号。
"""
from __future__ import annotations

import os

from fastapi import APIRouter

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/runtime")
def runtime_info() -> dict:
    """当前后端进程信息（只读）。"""
    return {"backend_pid": os.getpid()}
