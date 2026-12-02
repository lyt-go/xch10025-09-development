"""结题签收与勘误补验接口。

主前缀 ``/api/completion`` 覆盖：
- 结题案卷（原请求）与合作方结题详情页聚合；
- 研究成果端发送簿（发送 → 实收 → 正式签收）与唯一签收回执；
- 通道拦截 / 恢复 / 发送簿查询可用性（模拟工作台断线）；
- 勘误发出、补验分派、补验结果提交、研究编辑在原成果登记确认；
- 档案员按原结题号核对签收、办理归档、归档申请续办、回执版本回查。

另外在 ``/api/cooperation_project/{project_id}/...`` 下提供语义嵌套别名，
方便档案员从合作项目视角直接办理。路由在 ``routers/__init__`` 中先于通用
资源路由注册，避免 ``/api/{module}/{entry_id}`` 把两段式路径误吞。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.services.completion_flow import FlowError, completion_flow_service

router = APIRouter(prefix="/api/completion", tags=["结题签收与勘误补验"])
project_router = APIRouter(prefix="/api/cooperation_project", tags=["合作项目结题流程"])


def _action(fn, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """动作类接口统一把业务规则错误转成 {ok:false,message}（HTTP 200，与既有动作接口一致）。"""
    try:
        return fn(*args, **kwargs)
    except FlowError as exc:
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail=exc.message)
        return {"ok": False, "message": exc.message}


# ── 总览与通道状态 ──────────────────────────────────────────────
@router.get("")
def workflow_overview() -> dict[str, Any]:
    """流程工作台总览与接口索引。"""
    return {
        **completion_flow_service.overview(),
        "endpoints": [
            "GET  /api/completion/overview",
            "GET  /api/completion/state",
            "POST /api/completion/sync/block",
            "POST /api/completion/sync/restore",
            "POST /api/completion/sync/query-availability",
            "GET  /api/completion/cases",
            "POST /api/completion/cases",
            "GET  /api/completion/cases/{case_no}",
            "POST /api/completion/cases/{case_no}/sign",
            "GET  /api/completion/cases/{case_no}/receipt",
            "GET  /api/completion/cases/{case_no}/archive-check",
            "POST /api/completion/cases/{case_no}/archive",
            "POST /api/completion/cases/{case_no}/archive/resume",
            "GET  /api/completion/partner/pending",
            "GET  /api/completion/ledger",
            "POST /api/completion/ledger",
            "POST /api/completion/ledger/{ledger_id}/receive",
            "POST /api/completion/ledger/{ledger_id}/sign",
            "GET  /api/completion/versions/{version_uid}",
            "GET  /api/completion/outputs/{output_id}/versions",
            "GET  /api/completion/receipts",
            "GET  /api/completion/receipts/{receipt_id}/trace",
            "GET  /api/completion/errata",
            "POST /api/completion/errata",
            "GET  /api/completion/errata/{errata_id}",
            "POST /api/completion/errata/{errata_id}/assign",
            "POST /api/completion/errata/{errata_id}/verify",
            "POST /api/completion/errata/{errata_id}/register-result",
            "GET  /api/completion/archive-applications",
            "POST /api/completion/demo/seed",
        ],
    }


@router.get("/overview")
def overview() -> dict[str, Any]:
    return completion_flow_service.overview()


@router.get("/state")
def sync_state() -> dict[str, Any]:
    return completion_flow_service.sync_state()


@router.post("/sync/block")
def block_push(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.block_push, payload)


@router.post("/sync/restore")
def restore_push() -> dict[str, Any]:
    return completion_flow_service.restore_push()


@router.post("/sync/query-availability")
def query_availability(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.set_query_availability, payload)


# ── 结题案卷 ───────────────────────────────────────────────────
@router.get("/cases")
def list_cases(
    case_no: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    archive_status: str | None = Query(default=None),
    partner: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {k: v for k, v in locals().items() if v is not None and k != "filters"}
    return completion_flow_service.list_cases(filters)


@router.post("/cases")
def open_case(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.open_case, payload)


@router.get("/cases/{case_no}")
def case_detail(case_no: str) -> dict[str, Any]:
    return _action(completion_flow_service.case_detail, case_no)


# 语义别名：结题详情页 / 原请求详情
@router.get("/requests/{case_no}")
def request_detail(case_no: str) -> dict[str, Any]:
    return _action(completion_flow_service.case_detail, case_no)


@router.post("/cases/{case_no}/sign")
def partner_sign(case_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.partner_sign, case_no, payload)


@router.post("/signatures")
def sign_by_case(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    case_no = payload.get("case_no") or payload.get("结题号")
    if not case_no:
        return {"ok": False, "message": "缺少 case_no / 结题号"}
    return _action(completion_flow_service.partner_sign, str(case_no), payload)


@router.get("/cases/{case_no}/receipt")
def case_receipt(case_no: str) -> dict[str, Any]:
    try:
        receipt = completion_flow_service._valid_receipt(case_no)  # noqa: SLF001
    except FlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    if receipt is None:
        return {"ok": True, "signed": False, "receipt": None,
                "message": "该结题号尚未完成原版签收，暂无签收回执"}
    return {"ok": True, "signed": True, "receipt": receipt}


@router.get("/cases/{case_no}/archive-check")
def archive_check(case_no: str) -> dict[str, Any]:
    return _action(completion_flow_service.verify_signature, case_no)


@router.post("/cases/{case_no}/archive")
def archive_case(case_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.archive_case, case_no, payload)


@router.post("/cases/{case_no}/archive/resume")
def resume_archive(case_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.resume_archive, case_no, payload)


# ── 合作方待签材料 ──────────────────────────────────────────────
@router.get("/partner/pending")
def partner_pending(partner: str | None = Query(default=None)) -> dict[str, Any]:
    return completion_flow_service.partner_pending(partner)


# ── 发送簿 ──────────────────────────────────────────────────────
@router.get("/ledger")
def list_ledger(
    case_no: str | None = Query(default=None),
    output_id: str | None = Query(default=None),
    version_uid: str | None = Query(default=None),
    stage: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {k: v for k, v in locals().items() if v is not None}
    return completion_flow_service.list_ledger(filters)


@router.post("/ledger")
def register_dispatch(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.register_dispatch, payload)


@router.post("/ledger/dispatch")
def register_dispatch_alias(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.register_dispatch, payload)


@router.post("/ledger/receive")
def receive_for_case(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    case_no = payload.get("case_no") or payload.get("结题号")
    if not case_no:
        return {"ok": False, "message": "缺少 case_no / 结题号"}
    return _action(completion_flow_service.receive_for_case, str(case_no))


@router.post("/ledger/{ledger_id}/receive")
def receive_ledger(ledger_id: str) -> dict[str, Any]:
    return _action(completion_flow_service.receive_ledger, ledger_id)


@router.post("/ledger/{ledger_id}/sign")
def sign_ledger(ledger_id: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.record_ledger_signature, ledger_id, payload)


# ── 成果版本与回执回查 ──────────────────────────────────────────
@router.get("/outputs/{output_id}/versions")
def list_versions(output_id: int) -> dict[str, Any]:
    return _action(completion_flow_service.list_versions, output_id)


@router.get("/versions/{version_uid}")
def get_version(version_uid: str) -> dict[str, Any]:
    return _action(completion_flow_service.get_version, version_uid)


@router.get("/receipts")
def list_receipts(
    case_no: str | None = Query(default=None),
    version_uid: str | None = Query(default=None),
    signer: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {k: v for k, v in locals().items() if v is not None}
    return completion_flow_service.list_receipts(filters)


@router.get("/receipts/{receipt_id}/trace")
def receipt_trace(receipt_id: str) -> dict[str, Any]:
    return _action(completion_flow_service.receipt_trace, receipt_id)


# ── 勘误与补验 ──────────────────────────────────────────────────
@router.get("/errata")
def list_errata(
    case_no: str | None = Query(default=None),
    output_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    assignee: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {k: v for k, v in locals().items() if v is not None}
    return completion_flow_service.list_errata(filters)


@router.post("/errata")
def issue_errata(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.issue_errata, payload)


@router.post("/errata/issue")
def issue_errata_alias(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.issue_errata, payload)


@router.get("/errata/{errata_id}")
def get_errata(errata_id: str) -> dict[str, Any]:
    return _action(completion_flow_service.get_errata, errata_id)


@router.post("/errata/{errata_id}/assign")
def assign_errata(errata_id: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.assign_errata, errata_id, payload)


@router.post("/errata/{errata_id}/verify")
def verify_errata(errata_id: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.submit_verification, errata_id, payload)


@router.post("/errata/{errata_id}/register-result")
def register_errata_result(errata_id: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return _action(completion_flow_service.register_confirmation, errata_id, payload)


# ── 归档申请续办 ──────────────────────────────────────────────
@router.get("/archive-applications")
def list_applications(status: str | None = Query(default=None),
                      case_no: str | None = Query(default=None)) -> dict[str, Any]:
    filters = {k: v for k, v in {"status": status, "case_no": case_no}.items() if v is not None}
    return completion_flow_service.list_applications(filters)


# ── 演示态势一键就绪 ──────────────────────────────────────────
@router.post("/demo/seed")
def demo_seed() -> dict[str, Any]:
    return _action(completion_flow_service.bootstrap_demo)


# ── 合作项目视角的嵌套语义别名 ─────────────────────────────────
@project_router.get("/{project_id}/completion-case")
def project_completion_case(project_id: int) -> dict[str, Any]:
    case = completion_flow_service.case_for_project(project_id)
    if case is None:
        raise HTTPException(status_code=404,
                            detail=f"合作项目 {project_id} 尚未建立结题签收案卷（/api/completion/cases）")
    return completion_flow_service.case_detail(case["case_no"])


@project_router.post("/{project_id}/completion-sign")
def project_completion_sign(project_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    case = completion_flow_service.case_for_project(project_id)
    if case is None:
        return {"ok": False, "message": f"合作项目 {project_id} 尚未建立结题签收案卷"}
    return _action(completion_flow_service.partner_sign, case["case_no"], payload)


@project_router.post("/{project_id}/completion-archive")
def project_completion_archive(project_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    case = completion_flow_service.case_for_project(project_id)
    if case is None:
        return {"ok": False, "message": f"合作项目 {project_id} 尚未建立结题签收案卷，请先按原结题号建档"}
    case_no = payload.get("case_no") or payload.get("结题号") or case["case_no"]
    return _action(completion_flow_service.archive_case, str(case_no), payload)


@project_router.post("/{project_id}/completion-archive/resume")
def project_completion_resume(project_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    case = completion_flow_service.case_for_project(project_id)
    if case is None:
        return {"ok": False, "message": f"合作项目 {project_id} 尚未建立结题签收案卷"}
    return _action(completion_flow_service.resume_archive, case["case_no"], payload)
