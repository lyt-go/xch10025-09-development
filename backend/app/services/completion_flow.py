"""结题签收与勘误补验领域服务。

本服务把题目中的业务规则落成可执行的状态流转，所有写操作经由
``app.flow.store.FlowStore`` 持久化，模块快照（合作项目 / 研究成果）经由
``app.store`` 的既有事务更新。

三条不可破坏的边界：

1. **版本边界**：结题签收只绑定合作方实际收到的原成果版本（原版）。
   勘误产生后续版本与修订部分，但原版版本快照永久保留，归档记录锁定原版，
   任何勘误登记都不得改写归档所用版本。
2. **签收唯一性与回执诚实性**：一个原结题号至多一份有效签收回执；重复提交
   幂等返回原回执。回执只声明已签收的原版，绝不把尚未确认的勘误写成已采用。
3. **归档闸门**：档案员按原结题号核对研究成果发送簿中的**实际正式签收**。
   只有“已签收 + 有效回执 + 版本为原版”才允许归档并把合作项目置为已结题；
   仅登记实收 / 未签收时归档必须被拒绝；发送簿暂时取不到结果时，归档申请
   按原号登记并可续办，原请求不得被贴成已归档。
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import nullcontext
from typing import Any

from app.flow.store import FlowStore, flow_store, now_str, today_str
from app.store import store


class FlowError(Exception):
    """业务规则错误；router 按动作接口约定转成 ``{ok:false,message}`` 或 404。"""

    def __init__(self, message: str, status_code: int = 200):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ── 载荷字段别名：同一业务字段允许中文 / 英文 / 常见命名 ──
def pick(payload: dict[str, Any] | None, *keys: str, default: Any = None) -> Any:
    if not payload:
        return default
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return default


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "y", "是", "已确认", "确认", "通过")


def normalize_result(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("confirmed", "confirm", "ok", "pass", "yes", "true", "1", "已确认", "确认", "通过", "同意"):
        return "confirmed"
    if text in ("rejected", "reject", "no", "false", "0", "驳回", "不确认", "未确认", "不同意"):
        return "rejected"
    return "partial" if text in ("partial", "part", "部分确认", "部分") else "pending"


class CompletionFlowService:
    MODULE = "completion_flow"

    # ------------------------------------------------------------------
    # 基础查询
    # ------------------------------------------------------------------
    def get_case(self, case_no: str) -> dict[str, Any]:
        case = flow_store.get("flow_cases", str(case_no)) if case_no else None
        if case is None:
            raise FlowError(f"结题号「{case_no}」的结题案卷不存在", status_code=404)
        return case

    def case_for_project(self, project_id: int) -> dict[str, Any] | None:
        # 一个项目可能留有历史案卷；通用动作办理时以最近建立的原请求为准。
        rows = flow_store.find("flow_cases", project_id=int(project_id))
        if not rows:
            return None
        return sorted(rows, key=lambda r: (r.get("created_at") or "", r.get("case_no") or ""))[-1]

    def _project_row(self, project_id: Any) -> dict[str, Any] | None:
        if project_id is None or str(project_id).strip() == "":
            return None
        return store.find("cooperation_project", int(project_id))

    def _output_row(self, output_id: Any) -> dict[str, Any] | None:
        if output_id is None or str(output_id).strip() == "":
            return None
        return store.find("research_output", int(output_id))

    @staticmethod
    def _fingerprint(payload: Any) -> str:
        raw = json_dumps(payload)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _original_version(self, case: dict[str, Any]) -> dict[str, Any]:
        version = flow_store.get("flow_versions", case["original_version_uid"])
        if version is None:
            raise FlowError(f"原版版本「{case['original_version_uid']}」缺失")
        return version

    def _original_ledger(self, case: dict[str, Any]) -> dict[str, Any] | None:
        ledgers = flow_store.find("flow_ledger", case_no=case["case_no"])
        for row in ledgers:
            if row.get("version_uid") == case.get("original_version_uid"):
                return row
        return ledgers[0] if ledgers else None

    def _valid_receipt(self, case_no: str) -> dict[str, Any] | None:
        for row in flow_store.find("flow_receipts", case_no=case_no):
            if int(row.get("valid", 1)) == 1:
                return row
        return None

    def _application(self, case_no: str) -> dict[str, Any] | None:
        rows = flow_store.find("flow_archive_apps", case_no=case_no)
        return rows[0] if rows else None

    def _archive_record(self, case_no: str) -> dict[str, Any] | None:
        rows = flow_store.find("flow_archive_records", case_no=case_no)
        return rows[0] if rows else None

    # ------------------------------------------------------------------
    # 通道状态：模拟归档工作台断线 / 拦截发往合作项目的签收确认
    # ------------------------------------------------------------------
    def sync_state(self) -> dict[str, Any]:
        push_blocked = flow_store.get_meta_bool("push_blocked", False)
        query_available = flow_store.get_meta_bool("ledger_query_available", True)
        blocked_events = [e for e in flow_store.all("flow_events") if e.get("state") == "blocked"]
        return {
            "push_blocked": push_blocked,
            "push_channel": "blocked" if push_blocked else "connected",
            "ledger_query_available": query_available,
            "query_channel": "available" if query_available else "unavailable",
            "link_state": "disconnected" if (push_blocked or not query_available) else "connected",
            "blocked_event_count": len(blocked_events),
            "blocked_events": blocked_events,
            "message": (
                "合作项目归档工作台与研究成果端连接中断：发往合作项目的签收确认已被拦截"
                if push_blocked
                else "签收确认通道正常"
            ),
        }

    def block_push(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        reason = pick(payload, "reason", "原因", default="模拟归档工作台断线，拦截签收确认推送")
        flow_store.set_meta("push_blocked", "1")
        now = now_str()
        with flow_store.transaction() as conn:
            for event in flow_store.all("flow_events"):
                if event.get("state") in ("queued", "pending"):
                    event["state"] = "blocked"
                    event["updated_at"] = now
                    flow_store.save(conn, "flow_events", event)
        state = self.sync_state()
        state["action"] = "push_blocked"
        state["reason"] = reason
        return state

    def restore_push(self) -> dict[str, Any]:
        flow_store.set_meta("push_blocked", "0")
        now = now_str()
        delivered = 0
        with flow_store.transaction() as conn:
            for event in flow_store.all("flow_events"):
                if event.get("state") != "blocked":
                    continue
                event["state"] = "delivered"
                event["updated_at"] = now
                flow_store.save(conn, "flow_events", event)
                if event.get("kind") == "signature_confirmation":
                    case = flow_store.get("flow_cases", event["case_no"])
                    if case is not None:
                        case["confirmation_received"] = 1
                        case["updated_at"] = now
                        flow_store.save(conn, "flow_cases", case)
                delivered += 1
        state = self.sync_state()
        state["action"] = "push_restored"
        state["delivered_events"] = delivered
        return state

    def set_query_availability(self, payload: dict[str, Any]) -> dict[str, Any]:
        available = as_bool(pick(payload, "available", "query_available", "ledger_query_available",
                                 "可用", default=True))
        flow_store.set_meta("ledger_query_available", "1" if available else "0")
        state = self.sync_state()
        state["action"] = "ledger_query_available_changed"
        return state

    # ------------------------------------------------------------------
    # 结题案卷（原请求）
    # ------------------------------------------------------------------
    def open_case(self, payload: dict[str, Any]) -> dict[str, Any]:
        case_no = pick(payload, "case_no", "结题号", "completion_no", "completionNo", "jt_no", "archive_no")
        project = self._resolve_project(payload)
        output = self._resolve_output(payload)
        partner = pick(payload, "partner", "合作方", "partner_org", "合作机构") or project.get("合作机构", "")
        created_by = pick(payload, "created_by", "申请人", "登记人", "档案员", "负责人") or project.get("负责人", "")

        if case_no and flow_store.get("flow_cases", str(case_no)) is not None:
            existing = self.get_case(str(case_no))
            return {"ok": True, "created": False, "case": existing,
                    "original_version": self._original_version(existing)}

        if not case_no:
            prefix = f"JTHZ-{today_str()}-"
            seq = flow_store.next_seq("flow_cases", "case_no", prefix)
            case_no = f"{prefix}{seq:03d}"

        original_version = self._ensure_original_version(output)
        now = now_str()
        case = {
            "case_no": case_no,
            "project_id": project["id"],
            "project_name": project.get("项目名称", ""),
            "partner": partner,
            "output_id": output["id"],
            "output_title": output.get("成果标题", ""),
            "original_version_uid": original_version["version_uid"],
            "status": "待签收",
            "archive_status": "未申请",
            "confirmation_received": 0,
            "created_by": created_by,
            "created_at": now,
            "updated_at": now,
            "remark": pick(payload, "remark", "备注", default=""),
        }
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_cases", case)
        return {"ok": True, "created": True, "case": case, "original_version": original_version}

    def _resolve_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        project_id = pick(payload, "project_id", "projectId", "项目id", "项目ID")
        if project_id is not None and str(project_id).strip():
            row = self._project_row(project_id)
            if row is None:
                raise FlowError(f"合作项目 id={project_id} 不存在，请先在合作项目模块登记")
            return row
        name = pick(payload, "project_name", "项目名称")
        if name:
            rows = [r for r in store.rows("cooperation_project")
                    if str(r.get("项目名称", "")) == str(name) or str(name) in str(r.get("项目名称", ""))]
            if rows:
                return rows[0]
        raise FlowError("请指定合作项目（project_id 或 project_name/项目名称）")

    def _resolve_output(self, payload: dict[str, Any]) -> dict[str, Any]:
        output_id = pick(payload, "output_id", "outputId", "成果id", "成果ID")
        if output_id is not None and str(output_id).strip():
            row = self._output_row(output_id)
            if row is None:
                raise FlowError(f"研究成果 id={output_id} 不存在，请先在研究成果模块登记")
            return row
        title = pick(payload, "output_title", "成果标题", "title")
        if title:
            rows = [r for r in store.rows("research_output")
                    if str(r.get("成果标题", "")) == str(title) or str(title) in str(r.get("成果标题", ""))]
            if rows:
                return rows[0]
        raise FlowError("请指定原研究成果（output_id 或 output_title/成果标题），原版本是结题归档凭据")

    def _ensure_original_version(self, output: dict[str, Any]) -> dict[str, Any]:
        for version in flow_store.find("flow_versions", output_id=output["id"]):
            if version.get("kind") == "original":
                return version
        prefix = f"VER-{output['id']}-"
        seq = flow_store.next_seq("flow_versions", "version_uid", prefix)
        uid = f"{prefix}{seq:03d}"
        snapshot = {field: output.get(field, "") for field in (
            "成果标题", "研究主题", "作者团队", "发表渠道", "发表年份", "引用次数", "登记人", "备注说明")}
        snapshot["snapshot_at"] = now_str()
        version = {
            "version_uid": uid,
            "output_id": output["id"],
            "version_no": "v1（原版）",
            "kind": "original",
            "title": output.get("成果标题", ""),
            "content_fingerprint": self._fingerprint(snapshot),
            "based_on": None,
            "errata_id": None,
            "issued_by": output.get("登记人", ""),
            "created_at": now_str(),
            "content": snapshot,
            "immutable": True,
        }
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_versions", version)
        return version

    def list_cases(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        rows = flow_store.all("flow_cases", order_by="created_at")
        filters = filters or {}
        for key, column in (("case_no", "case_no"), ("project_id", "project_id"),
                            ("status", "status"), ("archive_status", "archive_status")):
            value = filters.get(key)
            if value:
                rows = [r for r in rows if str(r.get(column, "")) == str(value)]
        partner = filters.get("partner")
        if partner:
            rows = [r for r in rows if str(partner).casefold() in str(r.get("partner", "")).casefold()]
        items = [self._case_summary(r) for r in rows]
        return {"items": items, "total": len(items)}

    def _case_summary(self, case: dict[str, Any]) -> dict[str, Any]:
        receipt = self._valid_receipt(case["case_no"])
        ledger = self._original_ledger(case)
        errata = flow_store.find("flow_errata", case_no=case["case_no"])
        record = self._archive_record(case["case_no"])
        return {
            **case,
            "signed": receipt is not None,
            "receipt_id": receipt.get("receipt_id") if receipt else None,
            "ledger_stage": ledger.get("stage") if ledger else None,
            "pending_errata": sum(1 for e in errata if e.get("status") == "待确认"),
            "errata_total": len(errata),
            "archived": record is not None,
            "archive_record_id": record.get("archive_record_id") if record else None,
        }

    # ------------------------------------------------------------------
    # 发送簿：登记原版发送 / 实收 / 正式签收
    # ------------------------------------------------------------------
    def register_dispatch(self, payload: dict[str, Any]) -> dict[str, Any]:
        case_no = pick(payload, "case_no", "结题号")
        case = self.get_case(str(case_no))
        version_uid = pick(payload, "version_uid", "version", "版本") or case["original_version_uid"]
        version = flow_store.get("flow_versions", str(version_uid))
        if version is None or version.get("output_id") != case["output_id"]:
            raise FlowError(f"版本「{version_uid}」不属于成果 {case['output_id']}，不能登记发送")

        existing = next((r for r in flow_store.find("flow_ledger", case_no=case["case_no"])
                         if r.get("version_uid") == version_uid), None)
        if existing is not None:
            return {"ok": True, "duplicate": True, "ledger": existing, "case": case}

        seq = flow_store.next_seq("flow_ledger", "ledger_id", "LB-")
        now = now_str()
        ledger = {
            "ledger_id": f"LB-{seq:04d}",
            "case_no": case["case_no"],
            "output_id": case["output_id"],
            "version_uid": version_uid,
            "partner": pick(payload, "partner", "合作方") or case.get("partner", ""),
            "stage": "已发送",
            "sent_at": pick(payload, "sent_at", "发送时间") or now,
            "received_at": None,
            "signed_at": None,
            "signer": None,
            "receipt_id": None,
            "created_at": now,
            "updated_at": now,
            "note": pick(payload, "remark", "备注", default=""),
        }
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_ledger", ledger)
        return {"ok": True, "duplicate": False, "ledger": ledger, "case": case}

    def receive_ledger(self, ledger_id: str) -> dict[str, Any]:
        ledger = flow_store.get("flow_ledger", str(ledger_id))
        if ledger is None:
            raise FlowError(f"发送簿记录「{ledger_id}」不存在", status_code=404)
        if ledger.get("stage") in ("已实收", "已签收"):
            return {"ok": True, "duplicate": True, "ledger": ledger}
        ledger["stage"] = "已实收"
        ledger["received_at"] = ledger.get("received_at") or now_str()
        ledger["updated_at"] = now_str()
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_ledger", ledger)
        return {"ok": True, "duplicate": False, "ledger": ledger}

    def receive_for_case(self, case_no: str) -> dict[str, Any]:
        case = self.get_case(str(case_no))
        ledger = self._original_ledger(case)
        if ledger is None:
            raise FlowError("发送簿中还没有该结题号的原版发送记录，请先登记发送")
        return self.receive_ledger(ledger["ledger_id"])

    def record_ledger_signature(self, ledger_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        ledger = flow_store.get("flow_ledger", str(ledger_id))
        if ledger is None:
            raise FlowError(f"发送簿记录「{ledger_id}」不存在", status_code=404)
        signer = pick(payload or {}, "signer", "签收人", default="合作方签收代表")
        signed_at = pick(payload or {}, "signed_at", "签收时间") or now_str()
        return self._apply_signature(ledger, signer=signer, signed_at=signed_at,
                                     source=pick(payload or {}, "source", default="research_ledger"))

    # ------------------------------------------------------------------
    # 合作方签收页：确认使用原版并提交（研究成果端把实际签收写入发送簿）
    # ------------------------------------------------------------------
    def partner_sign(self, case_no: str, payload: dict[str, Any]) -> dict[str, Any]:
        case = self.get_case(str(case_no))
        chosen = pick(payload, "use_version", "version_uid", "version", "确认版本")
        if chosen and str(chosen) != case["original_version_uid"]:
            raise FlowError(
                "结题签收只能确认本次送审的原版；勘误修订属于另行确认的补验材料，"
                "不能在原版签收回执中一并采用")
        if as_bool(pick(payload, "adopt_corrections", "include_errata", "confirm_errata",
                        "采用勘误", default=False)):
            raise FlowError("签收回执不能声称已采用尚未确认的更正；请对勘误单独发起确认")

        signer = pick(payload, "signer", "签收人", "合作方签收人") or f"{case.get('partner') or '合作方'}签收代表"
        signed_at = pick(payload, "signed_at", "签收时间") or now_str()

        ledger = self._original_ledger(case)
        if ledger is None:
            dispatch = self.register_dispatch({"case_no": case["case_no"], "partner": case.get("partner")})
            ledger = dispatch["ledger"]
        if ledger.get("stage") == "已发送":
            self.receive_ledger(ledger["ledger_id"])
            ledger = flow_store.get("flow_ledger", ledger["ledger_id"])
        return self._apply_signature(ledger, signer=signer, signed_at=signed_at,
                                     source="partner_sign_page")

    def _apply_signature(self, ledger: dict[str, Any], *, signer: str, signed_at: str,
                         source: str) -> dict[str, Any]:
        case = self.get_case(ledger["case_no"])

        # 唯一性闸门：一次结题的有效签收不能有两份；重复提交幂等返回原回执。
        existing_receipt = self._valid_receipt(case["case_no"])
        if existing_receipt is not None:
            fresh_ledger = flow_store.get("flow_ledger", ledger["ledger_id"]) or ledger
            return {"ok": True, "duplicate": True, "receipt": existing_receipt,
                    "ledger": fresh_ledger, "case": case,
                    "blocked": flow_store.get_meta_bool("push_blocked", False),
                    "message": "该结题号已存在有效签收回执，重复提交未生成第二份签收"}

        version = flow_store.get("flow_versions", ledger["version_uid"])
        if version is None:
            raise FlowError(f"发送簿版本「{ledger['version_uid']}」缺失，无法出具回执")

        errata_rows = flow_store.find("flow_errata", case_no=case["case_no"])
        pending_ids = [e["errata_id"] for e in errata_rows if e.get("status") == "待确认"]
        now = now_str()
        seq = flow_store.next_seq("flow_receipts", "receipt_id", f"QS-{today_str()}-")
        receipt_id = f"QS-{today_str()}-{seq:03d}"
        version_label = version.get("version_no") or "原版"
        statement = (
            f"兹确认合作方已于 {signed_at} 收到并核对研究成果《{version.get('title', case.get('output_title', ''))}》"
            f"{version_label}（版本标识 {version['version_uid']}，内容指纹 {version.get('content_fingerprint', '')}），"
            f"同意以该原版作为结题目录与归档凭据。本回执仅证明上述原版已签收；"
            f"任何勘误 / 修订均须由合作方另行确认，本回执不声称已采用尚未确认的更正"
            f"（即尚未经合作方另行确认的更正一律不视为已采用）"
            + (f"；当前在途勘误 {len(pending_ids)} 项（{ '、'.join(pending_ids) }）继续走补验流程。"
               if pending_ids else "。")
        )
        receipt = {
            "receipt_id": receipt_id,
            "case_no": case["case_no"],
            "ledger_id": ledger["ledger_id"],
            "output_id": case["output_id"],
            "version_uid": version["version_uid"],
            "version_label": version_label,
            "version_fingerprint": version.get("content_fingerprint", ""),
            "partner": ledger.get("partner") or case.get("partner", ""),
            "signer": signer,
            "signed_at": signed_at,
            "statement": statement,
            "adopted_errata": [],          # 回执永远不绑定未确认更正
            "pending_errata": pending_ids,
            "valid": 1,
            "created_at": now,
            "source": source,
        }

        event_seq = flow_store.next_seq("flow_events", "event_id", "EV-")
        blocked = flow_store.get_meta_bool("push_blocked", False)
        event = {
            "event_id": f"EV-{event_seq:04d}",
            "kind": "signature_confirmation",
            "case_no": case["case_no"],
            "state": "blocked" if blocked else "delivered",
            "payload": {"receipt_id": receipt_id, "version_uid": version["version_uid"],
                        "ledger_id": ledger["ledger_id"], "source": source},
            "created_at": now,
            "updated_at": now,
        }

        ledger["stage"] = "已签收"
        ledger["signed_at"] = signed_at
        ledger["signer"] = signer
        ledger["receipt_id"] = receipt_id
        ledger["received_at"] = ledger.get("received_at") or signed_at
        ledger["updated_at"] = now
        case["status"] = "签收已完成"
        if not blocked:
            case["confirmation_received"] = 1
        case["updated_at"] = now

        try:
            with flow_store.transaction() as conn:
                flow_store.save(conn, "flow_receipts", receipt)
                flow_store.save(conn, "flow_ledger", ledger)
                flow_store.save(conn, "flow_events", event)
                flow_store.save(conn, "flow_cases", case)
        except sqlite3.IntegrityError:
            # 并发重复签收：唯一约束兜底，回查已存在的有效回执。
            winner = self._valid_receipt(case["case_no"])
            if winner is not None:
                return {"ok": True, "duplicate": True, "receipt": winner,
                        "ledger": flow_store.get("flow_ledger", ledger["ledger_id"]),
                        "case": self.get_case(case["case_no"]), "blocked": blocked,
                        "message": "该结题号已存在有效签收回执，重复提交未生成第二份签收"}
            raise

        return {
            "ok": True, "duplicate": False, "receipt": receipt, "ledger": ledger,
            "event": event, "blocked": blocked, "case": case,
            "message": ("合作方原版签收已写入发送簿并生成签收回执；签收确认推送已被拦截，"
                        "合作项目工作台尚未收到" if blocked else
                        "合作方原版签收完成，签收回执已生成并推送至合作项目工作台"),
        }

    # ------------------------------------------------------------------
    # 档案员：按原结题号核对发送簿实际签收
    # ------------------------------------------------------------------
    def verify_signature(self, case_no: str) -> dict[str, Any]:
        case = self.get_case(str(case_no))
        if not flow_store.get_meta_bool("ledger_query_available", True):
            return {
                "case_no": case_no, "verification": "unavailable", "can_archive": False,
                "query_channel": "unavailable", "ledger": None, "receipt": None,
                "message": "暂时取不到研究成果发送簿中的签收结果（两端连接中断）；"
                           "归档申请仍可按原结题号登记并续办",
            }
        ledger = self._original_ledger(case)
        receipt = self._valid_receipt(case["case_no"])
        if receipt is not None and ledger is not None and ledger.get("stage") == "已签收" \
                and receipt.get("version_uid") == case["original_version_uid"]:
            return {
                "case_no": case_no, "verification": "signed", "can_archive": True,
                "query_channel": "available", "ledger": ledger, "receipt": receipt,
                "original_version_uid": case["original_version_uid"],
                "message": f"发送簿核对到合作方已完成原版（{case['original_version_uid']}）正式签收，"
                           f"回执 {receipt['receipt_id']} 有效，可凭原版凭据办理结题归档",
            }
        if ledger is not None and ledger.get("stage") == "已签收" and receipt is None:
            return {
                "case_no": case_no, "verification": "signed_without_receipt", "can_archive": False,
                "query_channel": "available", "ledger": ledger, "receipt": None,
                "message": "发送簿显示已签收但缺少有效回执，不能作为归档凭据，请重新核验签收",
            }
        if ledger is not None and ledger.get("stage") == "已实收":
            return {
                "case_no": case_no, "verification": "received_only", "can_archive": False,
                "query_channel": "available", "ledger": ledger, "receipt": None,
                "message": "发送簿仅登记合作方已收到原版（实收），尚未完成正式签收；"
                           "不能按已签收办理归档，合作方可在签收页继续提交原版签收",
            }
        if ledger is not None and ledger.get("stage") == "已发送":
            return {
                "case_no": case_no, "verification": "sent_only", "can_archive": False,
                "query_channel": "available", "ledger": ledger, "receipt": None,
                "message": "原版已发送但发送簿尚无实收 / 签收记录，不能办理结题归档",
            }
        return {
            "case_no": case_no, "verification": "not_dispatched", "can_archive": False,
            "query_channel": "available", "ledger": None, "receipt": None,
            "message": "发送簿中没有该原结题号的原版发送与签收记录，不能办理结题归档",
        }

    def archive_case(self, case_no: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        case = self.get_case(str(case_no))
        existing_record = self._archive_record(case["case_no"])
        if existing_record is not None:
            return {"ok": True, "archived": True, "already_archived": True,
                    "archive_record": existing_record,
                    "receipt": self._valid_receipt(case["case_no"]),
                    "case": self.get_case(case["case_no"]),
                    "message": "该原结题号已办理结题归档，归档凭据保持不变"}
        archivist = pick(payload, "archivist", "档案员", "operator") or "档案员"
        return self._archive_core(case, archivist=archivist, resume=False, conn=None, project_entry=None)

    def resume_archive(self, case_no: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        case = self.get_case(str(case_no))
        app = self._application(case["case_no"])
        if app is None:
            result = self.archive_case(case["case_no"], payload)
            result["resumed"] = True
            return result
        app["resume_count"] = int(app.get("resume_count", 0)) + 1
        app["updated_at"] = now_str()
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_archive_apps", app)
        archivist = pick(payload, "archivist", "档案员") or app.get("requested_by") or "档案员"
        result = self._archive_core(case, archivist=archivist, resume=True, conn=None, project_entry=None)
        result["resumed"] = True
        result["application"] = self._application(case["case_no"])
        return result

    def archive_via_project_action(self, project_entry: dict[str, Any],
                                   action_payload: Any) -> tuple[dict[str, Any] | None, str]:
        """供通用动作接口 ``POST /api/cooperation_project/{id}/actions`` 复用。

        调用方已处于 ``store.edit("cooperation_project")`` 事务中，因此流程表
        写入复用该连接，项目行直接在快照上修改，最终由外层事务一并提交。
        返回值与 BaseModuleService._run_action 约定一致：``(entry, message)``；
        ``entry is None`` 表示业务拒绝（路由输出 ok=false）。
        """
        case = self.case_for_project(project_entry["id"])
        if case is None:
            return None, ""  # 没有流程案卷：交回合作项目服务走既有逻辑
        values = {}
        archivist = None
        if action_payload is not None:
            values = getattr(action_payload, "values", None) or {}
            archivist = values.get("archivist") or values.get("档案员") or getattr(action_payload, "remark", None)
        conn = flow_store.borrow_active_conn()
        result = self._archive_core(case, archivist=archivist or "档案员", resume=False,
                                    conn=conn, project_entry=project_entry)
        if result.get("archived"):
            return project_entry, f"项目档案已按原结题号「{case['case_no']}」的原版签收回执办理结题归档；勘误仍留补验"
        if result.get("archive_status") == "待核对" or result.get("verification") == "unavailable":
            return project_entry, result["message"]
        return None, result["message"]

    def _archive_core(self, case: dict[str, Any], *, archivist: str, resume: bool,
                      conn: sqlite3.Connection | None,
                      project_entry: dict[str, Any] | None) -> dict[str, Any]:
        check = self.verify_signature(case["case_no"])

        if check["verification"] == "unavailable":
            with flow_store.unit(conn) as c:
                app = self._upsert_application(case, archivist, c, check=check)
            return {"ok": True, "archived": False, "archive_status": "待核对",
                    "verification": "unavailable", "application": app, "check": check,
                    "message": check["message"]}

        if check["verification"] == "signed":
            existing_record = self._archive_record(case["case_no"])
            if existing_record is not None:
                return {"ok": True, "archived": True, "already_archived": True,
                        "archive_record": existing_record, "receipt": check["receipt"],
                        "case": self.get_case(case["case_no"]),
                        "pending_errata": existing_record.get("pending_errata", []),
                        "message": "该原结题号已办理结题归档，归档凭据与原版版本保持不变"}
            return self._complete_archive(case, check, archivist=archivist, conn=conn,
                                          project_entry=project_entry)

        # 可核对但签收未完成：不能归档；若此前有续办申请，标记核对未通过。
        with flow_store.unit(conn) as c:
            self._mark_application_failed(case, check, c)
        return {"ok": False, "archived": False, "archive_status": "核对未通过",
                "verification": check["verification"], "check": check,
                "message": check["message"]}

    def _upsert_application(self, case: dict[str, Any], archivist: str,
                            conn: sqlite3.Connection, *, check: dict[str, Any]) -> dict[str, Any]:
        now = now_str()
        app = self._application(case["case_no"])
        if app is None:
            seq = flow_store.next_seq("flow_archive_apps", "app_id", "GA-")
            app = {
                "app_id": f"GA-{seq:04d}",
                "case_no": case["case_no"],
                "project_id": case.get("project_id"),
                "requested_by": archivist,
                "status": "待核对",
                "resume_count": 0,
                "created_at": now,
                "updated_at": now,
                "archive_record_id": None,
                "last_check": {"verification": check["verification"], "at": now},
            }
        else:
            app["status"] = "待核对"
            app["requested_by"] = app.get("requested_by") or archivist
            app["updated_at"] = now
            app["last_check"] = {"verification": check["verification"], "at": now}
        flow_store.save(conn, "flow_archive_apps", app)
        return app

    def _mark_application_failed(self, case: dict[str, Any], check: dict[str, Any],
                                 conn: sqlite3.Connection) -> dict[str, Any] | None:
        app = self._application(case["case_no"])
        if app is None:
            return None
        app["status"] = "核对未通过"
        app["updated_at"] = now_str()
        app["last_check"] = {"verification": check["verification"], "at": now_str(),
                             "message": check["message"]}
        flow_store.save(conn, "flow_archive_apps", app)
        return app

    def _complete_archive(self, case: dict[str, Any], check: dict[str, Any], *,
                          archivist: str, conn: sqlite3.Connection,
                          project_entry: dict[str, Any] | None) -> dict[str, Any]:
        receipt = check["receipt"]
        original_version = self._original_version(case)
        errata_rows = flow_store.find("flow_errata", case_no=case["case_no"])
        pending_errata = [e["errata_id"] for e in errata_rows if e.get("status") != "已确认"]
        completed_errata = [e["errata_id"] for e in errata_rows if e.get("status") == "已确认"]
        now = now_str()

        seq = flow_store.next_seq("flow_archive_records", "archive_record_id", "GD-")
        record_id = f"GD-{seq:04d}"
        app = self._application(case["case_no"])
        record = {
            "archive_record_id": record_id,
            "case_no": case["case_no"],
            "app_id": app.get("app_id") if app else None,
            "project_id": case.get("project_id"),
            "archived_version_uid": case["original_version_uid"],   # 永远锁定原版
            "archived_version_label": original_version.get("version_no", "v1（原版）"),
            "archived_version_title": original_version.get("title", ""),
            "receipt_id": receipt["receipt_id"],
            "credential_summary": (
                f"原版签收回执 {receipt['receipt_id']}：{original_version.get('version_no')} "
                f"《{original_version.get('title', '')}》，内容指纹 {original_version.get('content_fingerprint')}；"
                f"合作方签收人 {receipt.get('signer', '')}，签收时间 {receipt.get('signed_at', '')}"
            ),
            "pending_errata": pending_errata,
            "completed_errata": completed_errata,
            "archivist": archivist,
            "archived_at": now,
        }
        def persist_flow(c: sqlite3.Connection) -> None:
            flow_store.save(c, "flow_archive_records", record)
            if app is not None:
                app["status"] = "已归档"
                app["archive_record_id"] = record_id
                app["updated_at"] = now
                app["last_check"] = {"verification": "signed", "at": now}
                flow_store.save(c, "flow_archive_apps", app)
            case["status"] = "已归档"
            case["archive_status"] = "已归档"
            case["confirmation_received"] = 1 if receipt else case.get("confirmation_received", 0)
            case["updated_at"] = now
            flow_store.save(c, "flow_cases", case)

        if conn is not None:
            # 通用动作接口路径：复用外层 store.edit 连接，与项目快照同事务提交。
            persist_flow(conn)
        else:
            # 专用接口路径：流程表先独立提交，再更新模块快照，避免两个写事务互锁。
            with flow_store.transaction() as c:
                persist_flow(c)

        project_fields = {
            "status": "已结题",
            "pending": False,
            "abnormal": False,
            "结题号": case["case_no"],
            "结题归档方式": "发送簿原版签收回执核验归档",
            "归档记录号": record_id,
            "签收回执号": receipt["receipt_id"],
            "归档版本": f"{original_version.get('version_no', '原版')}《{original_version.get('title', '')}》",
            "归档版本uid": case["original_version_uid"],
            "勘误补验状态": f"留补验 {len(pending_errata)} 项" if pending_errata else "无待补验勘误",
            "档案员": archivist,
            "结题归档时间": now,
        }
        if project_entry is not None:
            project_entry.update(project_fields)
        else:
            with store.edit("cooperation_project"):
                records = store.rows("cooperation_project")
                row = next((r for r in records if r["id"] == case.get("project_id")), None)
                if row is None:
                    raise FlowError(f"合作项目 id={case.get('project_id')} 不存在，归档状态无法回写")
                row.update(project_fields)

        return {
            "ok": True, "archived": True, "already_archived": False,
            "archive_record": record, "receipt": receipt,
            "case": self.get_case(case["case_no"]),
            "pending_errata": pending_errata, "completed_errata": completed_errata,
            "message": (
                f"档案员已按原结题号「{case['case_no']}」核对发送簿实际签收，"
                f"收下原版凭据（回执 {receipt['receipt_id']}，版本 {case['original_version_uid']}）"
                f"办理结题归档；{len(pending_errata)} 项勘误不纳入本次归档，继续补验"
            ),
        }

    # ------------------------------------------------------------------
    # 勘误发出与补验
    # ------------------------------------------------------------------
    def issue_errata(self, payload: dict[str, Any]) -> dict[str, Any]:
        case_no = pick(payload, "case_no", "结题号")
        case = self.get_case(str(case_no))

        sections = self._normalize_sections(payload)
        if not sections:
            raise FlowError("勘误必须包含至少一条修订部分（章节 / 原文 / 修订后内容）")

        title = pick(payload, "title", "errata_title", "勘误标题") or \
            f"《{case.get('output_title', '')}》勘误（{now_str()[:10]}）"
        issued_by = pick(payload, "issued_by", "editor", "发出编辑", "编辑") or "研究编辑"
        assignee = pick(payload, "assignee", "补验负责人", "补验人", "verification_owner", "owner") or \
            f"{case.get('partner') or '合作方'}补验核验组"

        errata_seq = flow_store.next_seq("flow_errata", "errata_id", "EW-")
        errata_id = f"EW-{errata_seq:04d}"
        version_prefix = f"VER-{case['output_id']}-"
        version_seq = flow_store.next_seq("flow_versions", "version_uid", version_prefix)
        revision_uid = f"{version_prefix}{version_seq:03d}"
        now = now_str()

        revision_version = {
            "version_uid": revision_uid,
            "output_id": case["output_id"],
            "version_no": f"v{version_seq}（勘误修订）",
            "kind": "errata",
            "title": title,
            "content_fingerprint": self._fingerprint(sections),
            "based_on": case["original_version_uid"],
            "errata_id": errata_id,
            "issued_by": issued_by,
            "created_at": now,
            "content": {"sections": sections},
            "immutable": True,
        }
        errata = {
            "errata_id": errata_id,
            "case_no": case["case_no"],
            "output_id": case["output_id"],
            "base_version_uid": case["original_version_uid"],
            "revision_version_uid": revision_uid,
            "title": title,
            "sections": sections,
            "issued_by": issued_by,
            "issued_at": pick(payload, "issued_at", "发出时间") or now,
            "status": "待确认",
            "assignee": assignee,
            "verification_result": None,
            "verifier": None,
            "verified_at": None,
            "editor_registered_by": None,
            "editor_registered_at": None,
            "confirmed": None,
            "note": pick(payload, "note", "备注", default=""),
            "created_at": now,
            "updated_at": now,
        }
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_versions", revision_version)
            flow_store.save(conn, "flow_errata", errata)
        return {"ok": True, "errata": errata, "revision_version": revision_version,
                "message": f"勘误 {errata_id} 已由 {issued_by} 发出，须合作方另行确认，当前补验负责人：{assignee}"}

    @staticmethod
    def _normalize_sections(payload: dict[str, Any]) -> list[dict[str, Any]]:
        raw_sections = payload.get("sections") or payload.get("修订部分") or payload.get("revisions")
        sections: list[dict[str, Any]] = []
        if isinstance(raw_sections, list):
            for item in raw_sections:
                if not isinstance(item, dict):
                    continue
                corrected = pick(item, "corrected", "corrected_text", "修订后", "更正内容", "修正内容", "new_text")
                if not corrected:
                    continue
                sections.append({
                    "section": pick(item, "section", "chapter", "章节", "位置", default=""),
                    "original": pick(item, "original", "original_text", "原文", "原内容", "old_text", default=""),
                    "corrected": corrected,
                    "reason": pick(item, "reason", "说明", "原因", "依据", default=""),
                })
        single = pick(payload, "correction", "errata_content", "勘误内容", "更正说明")
        if single and not sections:
            sections.append({
                "section": pick(payload, "section", "章节", "位置", default=""),
                "original": pick(payload, "original", "原文", "原内容", default=""),
                "corrected": single,
                "reason": pick(payload, "reason", "原因", default=""),
            })
        return sections

    def list_errata(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        rows = flow_store.all("flow_errata", order_by="issued_at")
        filters = filters or {}
        for key in ("case_no", "output_id", "status", "assignee", "errata_id"):
            value = filters.get(key)
            if value:
                rows = [r for r in rows if str(r.get(key, "")) == str(value)]
        return {"items": rows, "total": len(rows)}

    def get_errata(self, errata_id: str) -> dict[str, Any]:
        errata = flow_store.get("flow_errata", str(errata_id))
        if errata is None:
            raise FlowError(f"勘误单「{errata_id}」不存在", status_code=404)
        return errata

    def assign_errata(self, errata_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        errata = self.get_errata(errata_id)
        assignee = pick(payload, "assignee", "补验负责人", "补验人", "owner")
        if not assignee:
            raise FlowError("请指定当前补验负责人（assignee）")
        errata["assignee"] = assignee
        errata["updated_at"] = now_str()
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_errata", errata)
        return {"ok": True, "errata": errata,
                "message": f"勘误 {errata_id} 的补验已交由 {assignee} 负责"}

    def submit_verification(self, errata_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        errata = self.get_errata(errata_id)
        result = normalize_result(pick(payload, "result", "verification_result", "补验结果", "确认结果"))
        if result == "pending":
            if "confirmed" in payload:
                result = "confirmed" if as_bool(payload.get("confirmed")) else "rejected"
            else:
                raise FlowError("请提交补验结果：confirmed（确认）/ rejected（不确认）/ partial（部分确认）")
        errata["verification_result"] = result
        errata["verifier"] = pick(payload, "verifier", "补验人", "核验人") or errata.get("assignee")
        errata["verified_at"] = now_str()
        errata["status"] = "补验结果待登记"
        errata["note"] = payload.get("note") or payload.get("备注") or errata.get("note", "")
        errata["updated_at"] = now_str()
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_errata", errata)
        return {"ok": True, "errata": errata,
                "message": f"补验结果（{result}）已提交，等待研究编辑在原成果上登记勘误确认状态"}

    def register_confirmation(self, errata_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        errata = self.get_errata(errata_id)
        if "confirmed" in payload:
            confirmed = as_bool(payload.get("confirmed"))
        else:
            confirmed = normalize_result(pick(payload, "result", "确认", "confirmed")) == "confirmed"
        editor = pick(payload, "editor", "registered_by", "编辑", "登记人") or "研究编辑"
        now = now_str()
        errata["confirmed"] = 1 if confirmed else 0
        errata["status"] = "已确认" if confirmed else "未确认"
        errata["editor_registered_by"] = editor
        errata["editor_registered_at"] = now
        errata["updated_at"] = now

        # 在原成果上登记勘误确认结果（只加登记字段，绝不改动版本与归档指向）。
        registration = {
            "errata_id": errata["errata_id"],
            "confirmed": confirmed,
            "registered_by": editor,
            "registered_at": now,
            "revision_version_uid": errata.get("revision_version_uid"),
            "base_version_uid": errata.get("base_version_uid"),
        }
        with flow_store.transaction() as conn:
            flow_store.save(conn, "flow_errata", errata)
        output_row = None
        with store.edit("research_output"):
            records = store.rows("research_output")
            output_row = next((r for r in records if r["id"] == errata["output_id"]), None)
            if output_row is None:
                raise FlowError(f"原研究成果 id={errata['output_id']} 不存在，勘误确认无法登记")
            output_row["勘误登记"] = registration
            output_row["勘误确认状态"] = "已确认" if confirmed else "未确认"
        return {"ok": True, "errata": errata, "output_id": errata["output_id"],
                "errata_registration": registration,
                "message": (f"研究编辑 {editor} 已在原成果登记勘误 {errata_id}："
                            f"{'已确认' if confirmed else '未确认'}；原归档所用版本保持不变")}

    # ------------------------------------------------------------------
    # 合作方结题详情页 / 待签材料 / 回执回查
    # ------------------------------------------------------------------
    def case_detail(self, case_no: str) -> dict[str, Any]:
        case = self.get_case(str(case_no))
        project = self._project_row(case.get("project_id"))
        output = self._output_row(case.get("output_id"))
        versions = sorted(flow_store.find("flow_versions", output_id=case["output_id"]),
                          key=lambda v: v.get("created_at", ""))
        ledgers = flow_store.find("flow_ledger", case_no=case["case_no"])
        receipt = self._valid_receipt(case["case_no"])
        errata_rows = sorted(flow_store.find("flow_errata", case_no=case["case_no"]),
                             key=lambda e: e.get("issued_at", ""))
        app = self._application(case["case_no"])
        record = self._archive_record(case["case_no"])
        original_version = self._original_version(case)
        original_ledger = self._original_ledger(case)

        received = bool(original_ledger and original_ledger.get("stage") in ("已实收", "已签收"))
        pending_materials = [e for e in errata_rows if e.get("status") == "待确认"]
        revisions = [
            {
                "errata_id": e["errata_id"], "title": e["title"], "issued_by": e["issued_by"],
                "issued_at": e["issued_at"], "status": e["status"], "assignee": e["assignee"],
                "sections": e["sections"], "revision_version_uid": e.get("revision_version_uid"),
            }
            for e in errata_rows
        ]
        verification_owners = [
            {"errata_id": e["errata_id"], "title": e["title"], "assignee": e.get("assignee"),
             "status": e.get("status"), "verification_result": e.get("verification_result")}
            for e in errata_rows
        ]
        view = {
            "已收稿": {
                "received": received,
                "stage": original_ledger.get("stage") if original_ledger else "未发送",
                "received_at": original_ledger.get("received_at") if original_ledger else None,
                "ledger_id": original_ledger.get("ledger_id") if original_ledger else None,
                "version_uid": case["original_version_uid"],
                "version_label": original_version.get("version_no"),
                "title": original_version.get("title"),
                "content_fingerprint": original_version.get("content_fingerprint"),
            },
            "修订部分": revisions,
            "待确认材料": pending_materials,
            "签收状态": {
                "signed": receipt is not None,
                "receipt": receipt,
                "signer": receipt.get("signer") if receipt else None,
                "signed_at": receipt.get("signed_at") if receipt else None,
                "can_sign_original": receipt is None,
            },
            "补验责任": verification_owners,
        }
        return {
            "case": case,
            "project": project,
            "output": output,
            "original_version": original_version,
            "versions": versions,
            "ledger": ledgers,
            "receipt": receipt,
            "errata": errata_rows,
            "archive_application": app,
            "archive_record": record,
            "sync": self.sync_state(),
            "view": view,
        }

    def partner_pending(self, partner: str | None = None) -> dict[str, Any]:
        items = []
        for case in flow_store.all("flow_cases", order_by="created_at"):
            detail = self.case_detail(case["case_no"])
            if partner and str(partner).casefold() not in str(case.get("partner", "")).casefold():
                continue
            receipt = detail["receipt"]
            pending_errata = detail["view"]["待确认材料"]
            items.append({
                "case_no": case["case_no"],
                "project_id": case.get("project_id"),
                "project_name": case.get("project_name"),
                "partner": case.get("partner"),
                "output_id": case.get("output_id"),
                "output_title": case.get("output_title"),
                "original_version_uid": case["original_version_uid"],
                "ledger_stage": detail["view"]["已收稿"]["stage"],
                "received": detail["view"]["已收稿"]["received"],
                "pending_sign": receipt is None,
                "signed": receipt is not None,
                "receipt_id": receipt.get("receipt_id") if receipt else None,
                "pending_errata_count": len(pending_errata),
                "pending_materials": pending_errata,
                "verification_owners": detail["view"]["补验责任"],
                "archived": detail["archive_record"] is not None,
                "archive_status": case.get("archive_status"),
            })
        pending_sign = sum(1 for i in items if i["pending_sign"])
        pending_errata = sum(i["pending_errata_count"] for i in items)
        return {"items": items, "total": len(items),
                "pending_sign_total": pending_sign, "pending_errata_total": pending_errata}

    def receipt_trace(self, receipt_id: str) -> dict[str, Any]:
        receipt = flow_store.get("flow_receipts", str(receipt_id))
        if receipt is None:
            raise FlowError(f"签收回执「{receipt_id}」不存在", status_code=404)
        case = self.get_case(receipt["case_no"])
        version = flow_store.get("flow_versions", receipt["version_uid"])
        project = self._project_row(case.get("project_id"))
        output = self._output_row(case.get("output_id"))
        ledger = flow_store.get("flow_ledger", receipt["ledger_id"]) if receipt.get("ledger_id") else None
        errata_rows = flow_store.find("flow_errata", case_no=case["case_no"])
        record = self._archive_record(case["case_no"])
        return {
            "receipt": receipt,
            "case": case,
            "received_version": version,
            "project": project,
            "output": output,
            "ledger": ledger,
            "errata_verification": [
                {"errata_id": e["errata_id"], "title": e["title"], "assignee": e.get("assignee"),
                 "status": e.get("status"), "verification_result": e.get("verification_result"),
                 "editor_registered_at": e.get("editor_registered_at"), "confirmed": e.get("confirmed")}
                for e in errata_rows
            ],
            "archive_record": record,
            "version_trace": {
                "receipt_version_uid": receipt["version_uid"],
                "archive_version_uid": record.get("archived_version_uid") if record else case["original_version_uid"],
                "same_version": (record.get("archived_version_uid") if record else case["original_version_uid"])
                                == receipt["version_uid"],
            },
        }

    def list_versions(self, output_id: int) -> dict[str, Any]:
        rows = sorted(flow_store.find("flow_versions", output_id=int(output_id)),
                      key=lambda v: v.get("created_at", ""))
        return {"items": rows, "total": len(rows)}

    def get_version(self, version_uid: str) -> dict[str, Any]:
        version = flow_store.get("flow_versions", str(version_uid))
        if version is None:
            raise FlowError(f"成果版本「{version_uid}」不存在", status_code=404)
        return version

    def list_ledger(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        rows = flow_store.all("flow_ledger", order_by="created_at")
        filters = filters or {}
        for key in ("case_no", "output_id", "version_uid", "stage", "ledger_id", "receipt_id"):
            value = filters.get(key)
            if value:
                rows = [r for r in rows if str(r.get(key, "")) == str(value)]
        return {"items": rows, "total": len(rows)}

    def list_receipts(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        rows = flow_store.all("flow_receipts", order_by="created_at")
        filters = filters or {}
        for key in ("case_no", "receipt_id", "version_uid", "signer"):
            value = filters.get(key)
            if value:
                rows = [r for r in rows if str(r.get(key, "")) == str(value)]
        return {"items": rows, "total": len(rows)}

    def list_applications(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        rows = flow_store.all("flow_archive_apps", order_by="created_at")
        filters = filters or {}
        for key in ("case_no", "status", "app_id"):
            value = filters.get(key)
            if value:
                rows = [r for r in rows if str(r.get(key, "")) == str(value)]
        return {"items": rows, "total": len(rows)}

    def overview(self) -> dict[str, Any]:
        cases = flow_store.all("flow_cases")
        receipts = flow_store.all("flow_receipts")
        errata = flow_store.all("flow_errata")
        apps = flow_store.all("flow_archive_apps")
        records = flow_store.all("flow_archive_records")
        return {
            "sync": self.sync_state(),
            "case_total": len(cases),
            "case_by_status": {s: sum(1 for c in cases if c.get("status") == s)
                               for s in ("待签收", "签收已完成", "已归档")},
            "receipt_total": len([r for r in receipts if int(r.get("valid", 1)) == 1]),
            "errata_total": len(errata),
            "errata_by_status": {s: sum(1 for e in errata if e.get("status") == s)
                                 for s in ("待确认", "补验结果待登记", "已确认", "未确认")},
            "application_pending": sum(1 for a in apps if a.get("status") == "待核对"),
            "archive_total": len(records),
        }

    # ------------------------------------------------------------------
    # 一键复现题目开场态势（幂等）：原版已实收 + 发送簿已写入实际签收 +
    # 推送被拦截 + 另一位编辑已发出勘误（待合作方确认 / 补验）。
    # 不执行归档，留给档案员按原号核对办理。
    # ------------------------------------------------------------------
    def bootstrap_demo(self) -> dict[str, Any]:
        case_no = "DEMO-JT-2026-001"
        opened = self.open_case({
            "case_no": case_no,
            "project_id": 1,
            "output_id": 1,
            "partner": "中国科学院西北高原生物研究所/印度野生动物研究所（合作方）",
            "created_by": "档案员",
        })
        case = opened["case"]
        self.block_push({"reason": "演示：合作项目归档工作台断线，拦截签收确认"})

        dispatch = self.register_dispatch({"case_no": case_no})
        ledger = dispatch["ledger"]
        if ledger.get("stage") == "已发送":
            self.receive_ledger(ledger["ledger_id"])
            ledger = flow_store.get("flow_ledger", ledger["ledger_id"])

        existing_errata = [e for e in flow_store.find("flow_errata", case_no=case_no)
                           if e.get("title") == "藏羚羊迁徙表3距离数据勘误"]
        if existing_errata:
            errata = existing_errata[0]
            revision = flow_store.get("flow_versions", errata["revision_version_uid"])
        else:
            issued = self.issue_errata({
                "case_no": case_no,
                "title": "藏羚羊迁徙表3距离数据勘误",
                "issued_by": "赵强（研究编辑）",
                "assignee": "合作方补验核验组（印度野生动物研究所） 索南",
                "sections": [
                    {"section": "表3 迁徙路线距离汇总 / 唐古拉山—卓乃湖段",
                     "original": "320km",
                     "corrected": "322km（GPS 轨迹复核修正）",
                     "reason": "原汇总对两段轨迹重叠部分重复扣减，复核后修正 2km"},
                    {"section": "摘要第2段",
                     "original": "迁徙距离约 480km",
                     "corrected": "迁徙距离约 482km",
                     "reason": "与表3修正保持一致"},
                ],
            })
            errata = issued["errata"]
            revision = issued["revision_version"]

        receipt_bundle = None
        if self._valid_receipt(case_no) is None:
            receipt_bundle = self.partner_sign(case_no, {
                "signer": "合作方签收代表 索南",
                "signed_at": now_str(),
            })
        else:
            receipt_bundle = {"receipt": self._valid_receipt(case_no), "duplicate": True}

        return {
            "ok": True,
            "message": "已按题目开场态势就绪：原版已实收且实际签收已写入发送簿，签收确认推送被拦截，勘误已发出待另行确认",
            "case_detail": self.case_detail(case_no),
            "errata": errata,
            "revision_version": revision,
            "signature": receipt_bundle,
        }


def json_dumps(payload: Any) -> str:
    import json
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


completion_flow_service = CompletionFlowService()
