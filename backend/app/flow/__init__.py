"""结题签收与勘误补验工作流包。

- ``store``：流程专用 SQLite 表（与 18 个业务模块共用同一个数据库文件）。
- 领域逻辑在 ``app.services.completion_flow``，路由在 ``app.routers.completion``。
"""
