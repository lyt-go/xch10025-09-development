"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

注册顺序很重要：带固定前缀的专用路由（结题签收勘误、跨模块分析）必须先于
通用资源路由注册，否则 ``GET /api/cross/data-links``、
``GET /api/completion/cases`` 这类两段式路径会被
``GET /api/{module}/{entry_id}``（entry_id 为 int）抢先匹配成 422。
"""
from __future__ import annotations

from app.routers import completion, cross_module, resource

ROUTERS = [completion, cross_module, resource]
