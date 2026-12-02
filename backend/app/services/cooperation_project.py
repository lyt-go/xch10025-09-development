"""合作项目领域服务：L8链起点(合作项目→研究成果→年度总结)。项目数据驱动研究产出。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class CooperationProjectService(BaseModuleService):
    MODULE = "cooperation_project"
    ENTITY = "项目档案"
    LIST_FIELDS = ["项目名称", "合作机构", "项目周期", "参与人员", "项目目标", "负责人", "项目状态", "备注说明"]
    REQUIRED_FIELDS = ["项目名称", "合作机构", "项目周期"]
    STATUS_ORDER = ["待立项", "已立项", "进行中", "已结题"]
    ACTION_RULES = {"确认立项": "已立项", "启动项目": "进行中", "结题归档": "已结题"}
    NEGATIVE_ACTIONS = []

    def _run_action(self, entry_id: int, action: str):
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        project_name = str(entry.get("项目名称", ""))
        manager = str(entry.get("负责人", ""))

        if action == "确认立项":
            if not str(entry.get("项目目标", "")).strip():
                return None, "请先填写项目目标"

        if action == "启动项目":
            if not str(entry.get("参与人员", "")).strip():
                return None, "请先填写参与人员"

        if action == "结题归档":
            # 新增的结题签收勘误补验流程：若该项目已建立结题签收案卷（原结题号），
            # 归档必须按发送簿里的实际正式签收核验，不能再走“有成果即可归档”的旧闸门。
            # 流程写入复用当前 modules 编辑事务连接，保证与项目状态同提交。
            from app.services.completion_flow import completion_flow_service

            flow_case = completion_flow_service.case_for_project(entry_id)
            if flow_case is not None:
                from app.services.base import current_action_payload

                return completion_flow_service.archive_via_project_action(
                    entry, current_action_payload())

            # 旧路径（尚未建立签收案卷的项目）：检查是否有研究成果产出
            research_rows = store.rows("research_output")
            has_output = any(r for r in research_rows
                             if manager in str(r.get("登记人", ""))
                             or any(p in str(r.get("作者团队", "")) for p in manager.split("/")))
            if not has_output:
                return None, f"项目「{project_name}」暂无研究成果产出，无法结题归档。请先登记研究成果"

        entry["status"] = target
        entry["pending"] = target not in ("已结题", "进行中")
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已{action}"

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f, "")).strip()]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []