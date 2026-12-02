"""结题签收与勘误补验流程的验收测试。

运行：
    cd backend && .venv/bin/python -m pytest tests/test_completion_flow.py -q

每个测试进程使用独立临时 SQLite，避免污染 runtime/workbench.sqlite3 种子库。
覆盖题目中的全部关键不变量与时序：
  1. 发送簿先登记原版实收、拦截发往合作项目的签收确认；
  2. 合作方签收页确认原版 → 唯一回执（重复提交不产生第二份）；
  3. 勘误另行发出、合作方详情可见已收稿/修订部分/待确认材料/补验负责人；
  4. 档案员按原结题号核对发送簿实际签收，签收完备才归档并锁定原版凭据；
  5. 仅实收未正式签收 → 归档被拒、项目不得置为已结题、合作方仍可找到待签材料；
  6. 发送簿查询暂时不可用 → 归档申请按原号登记、可续办；恢复后续办成功；
  7. 回执只声明原版，不声称采用未确认更正；历史版本按原版本可查；
  8. 研究编辑在原成果登记勘误确认，不改变归档所用版本；
  9. 通用动作接口 POST /api/cooperation_project/{id}/actions 同样受闸门约束；
 10. 专用路由先于通用资源路由注册，/api/cross/* 两段式路径不再被 422 吞掉。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

_FLOW_DB = Path(tempfile.mkdtemp(prefix="flow-pytest-")) / "workbench.sqlite3"
os.environ["WORKBENCH_DB"] = str(_FLOW_DB)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _create_case(client, case_no: str, project_id: int, output_id: int, partner: str | None = None):
    body = {"结题号": case_no, "project_id": project_id, "output_id": output_id}
    if partner:
        body["合作方"] = partner
    r = client.post("/api/completion/cases", json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True, data
    return data["case"]


def _dispatch_receive_sign(client, case_no: str, signer: str = "合作方签收代表 索南"):
    d = client.post("/api/completion/ledger", json={"case_no": case_no})
    assert d.json()["ok"] is True, d.text
    ledger_id = d.json()["ledger"]["ledger_id"]
    r = client.post(f"/api/completion/ledger/{ledger_id}/receive")
    assert r.json()["ok"] is True, r.text
    s = client.post(f"/api/completion/cases/{case_no}/sign", json={"signer": signer})
    assert s.json()["ok"] is True, s.text
    return s.json()


def _issue_errata(client, case_no: str, assignee: str = "合作方补验核验组（印度野生动物研究所） 索南"):
    r = client.post("/api/completion/errata", json={
        "case_no": case_no,
        "title": "藏羚羊迁徙表3距离数据勘误",
        "issued_by": "赵强（研究编辑）",
        "assignee": assignee,
        "sections": [
            {"section": "表3 唐古拉山—卓乃湖段", "original": "320km",
             "corrected": "322km（GPS轨迹复核）", "reason": "重叠扣减修正"},
            {"section": "摘要第2段", "original": "约480km", "corrected": "约482km",
             "reason": "与表3一致"},
        ],
    })
    assert r.json()["ok"] is True, r.text
    return r.json()["errata"]


# ── 场景一：拦截推送 + 勘误 + 签收完备 → 档案归档 → 合作方重开详情 ──
def test_happy_path_blocked_sync_errata_archive_and_reopen(client):
    case_no = "JT-ACCEPT-A-001"
    case = _create_case(client, case_no, project_id=1, output_id=1)
    original_uid = case["original_version_uid"]
    assert original_uid.startswith("VER-1-")

    # 拦住发往合作项目的签收确认（工作台断线）
    blocked = client.post("/api/completion/sync/block", json={"reason": "测试断线"})
    assert blocked.json()["push_blocked"] is True

    # 发送簿先登记原版发送、再登记原版实收
    d = client.post("/api/completion/ledger", json={"case_no": case_no})
    ledger = d.json()["ledger"]
    assert ledger["stage"] == "已发送" and ledger["version_uid"] == original_uid
    recv = client.post(f"/api/completion/ledger/{ledger['ledger_id']}/receive").json()
    assert recv["ledger"]["stage"] == "已实收"
    assert recv["ledger"]["received_at"]

    # 另一位编辑发出勘误（在签收前后均可；此处按开场叙事：签收前已在途亦可）
    errata = _issue_errata(client, case_no)
    assert errata["status"] == "待确认"
    assert "索南" in errata["assignee"]
    revision_uid = errata["revision_version_uid"]
    assert revision_uid != original_uid

    # 合作方从签收页确认使用原版并提交
    sign = client.post(f"/api/completion/cases/{case_no}/sign",
                       json={"signer": "合作方签收代表 索南"}).json()
    assert sign["ok"] is True and sign["duplicate"] is False
    assert sign["blocked"] is True  # 推送被拦截
    receipt = sign["receipt"]
    assert receipt["version_uid"] == original_uid
    assert receipt["adopted_errata"] == []          # 回执不得采用未确认更正
    assert errata["errata_id"] in receipt["pending_errata"]
    assert "原版" in receipt["statement"] and "尚未经合作方另行确认" in receipt["statement"]

    # 工作台侧确实没有收到推送确认
    detail = client.get(f"/api/completion/cases/{case_no}").json()
    assert detail["case"]["confirmation_received"] == 0
    assert detail["sync"]["blocked_event_count"] >= 1

    # 一次结题的有效签收不能有两份：重复提交幂等返回同一回执
    again = client.post(f"/api/completion/cases/{case_no}/sign",
                        json={"signer": "合作方签收代表 索南"}).json()
    assert again["ok"] is True and again["duplicate"] is True
    assert again["receipt"]["receipt_id"] == receipt["receipt_id"]
    receipts = client.get("/api/completion/receipts", params={"case_no": case_no}).json()
    assert receipts["total"] == 1

    # 档案员按原结题号核对发送簿实际完成的签收
    check = client.get(f"/api/completion/cases/{case_no}/archive-check").json()
    assert check["verification"] == "signed" and check["can_archive"] is True
    assert check["receipt"]["receipt_id"] == receipt["receipt_id"]

    # 办理原结题归档：收下原版凭据，勘误留补验
    arch = client.post(f"/api/completion/cases/{case_no}/archive",
                       json={"archivist": "档案员 周档"}).json()
    assert arch["ok"] is True and arch["archived"] is True, arch
    record = arch["archive_record"]
    assert record["archived_version_uid"] == original_uid          # 锁定原版
    assert record["receipt_id"] == receipt["receipt_id"]
    assert record["pending_errata"] == [errata["errata_id"]]       # 勘误仍留补验

    project = client.get("/api/cooperation_project/1").json()
    assert project["status"] == "已结题"
    assert project["结题号"] == case_no
    assert project["归档记录号"] == record["archive_record_id"]
    assert project["归档版本uid"] == original_uid
    assert "留补验 1 项" in project["勘误补验状态"]

    # 重复归档幂等，不产生第二份归档记录
    arch2 = client.post(f"/api/completion/cases/{case_no}/archive",
                         json={"archivist": "档案员 周档"}).json()
    assert arch2["already_archived"] is True
    assert arch2["archive_record"]["archive_record_id"] == record["archive_record_id"]

    # 通用动作接口（合作项目工作台按钮）同样受闸门约束且幂等
    generic = client.post("/api/cooperation_project/1/actions",
                          json={"action": "结题归档", "values": {"档案员": "档案员 周档"}}).json()
    assert generic["ok"] is True, generic
    assert generic["entry"]["status"] == "已结题"

    # 合作方重开结题详情页：已收稿 + 修订部分 + 这次待确认材料 + 补验负责人
    reopened = client.get(f"/api/completion/cases/{case_no}").json()
    view = reopened["view"]
    assert view["已收稿"]["received"] is True
    assert view["已收稿"]["stage"] == "已签收"
    assert view["已收稿"]["version_uid"] == original_uid
    assert len(view["修订部分"]) == 1 and len(view["修订部分"][0]["sections"]) == 2
    pending = view["待确认材料"]
    assert len(pending) == 1 and pending[0]["errata_id"] == errata["errata_id"]
    owners = view["补验责任"]
    assert owners[0]["errata_id"] == errata["errata_id"] and "索南" in owners[0]["assignee"]
    assert view["签收状态"]["signed"] is True

    # 合作方从签收结果回查这一次收到的具体成果版本
    trace = client.get(f"/api/completion/receipts/{receipt['receipt_id']}/trace").json()
    assert trace["received_version"]["version_uid"] == original_uid
    assert trace["received_version"]["title"] == case["output_title"]
    assert trace["version_trace"]["same_version"] is True
    assert trace["errata_verification"][0]["assignee"]

    # 已签收历史成果仍须按原版本查到（版本历史保留原版 + 勘误版）
    versions = client.get("/api/completion/outputs/1/versions").json()
    kinds = {v["kind"] for v in versions["items"]}
    assert "original" in kinds and "errata" in kinds
    original_view = client.get(f"/api/completion/versions/{original_uid}").json()
    assert original_view["immutable"] is True
    assert original_view["content"]["成果标题"] == case["output_title"]
    output_before = client.get("/api/research_output/1").json()
    assert output_before["成果标题"] == "基于GPS追踪的藏羚羊迁徙路径与环境因子关联分析"

    # 补验结果回到研究编辑，在原成果登记勘误是否确认
    ver = client.post(f"/api/completion/errata/{errata['errata_id']}/verify",
                      json={"result": "confirmed", "verifier": "索南"}).json()
    assert ver["errata"]["status"] == "补验结果待登记"
    reg = client.post(f"/api/completion/errata/{errata['errata_id']}/register-result",
                      json={"confirmed": True, "editor": "赵强（研究编辑）"}).json()
    assert reg["ok"] is True
    assert reg["errata"]["status"] == "已确认" and reg["errata"]["confirmed"] == 1
    output_after = client.get("/api/research_output/1").json()
    assert output_after["勘误登记"]["confirmed"] is True
    assert output_after["勘误确认状态"] == "已确认"
    assert output_after["成果标题"] == output_before["成果标题"]  # 原成果不被改写

    # 原归档所用版本仍是原版，没有被后来的勘误版本替换；归档凭据快照保留
    # 归档时“勘误留补验”的事实，后续确认只更新勘误单与原成果登记。
    final_detail = client.get(f"/api/completion/cases/{case_no}").json()
    assert final_detail["archive_record"]["archived_version_uid"] == original_uid
    assert final_detail["archive_record"]["pending_errata"] == [errata["errata_id"]]
    assert final_detail["errata"][0]["status"] == "已确认"


# ── 场景二：只有原版实收、没有正式签收 → 归档被拒，项目不得贴成已归档 ──
def test_received_only_cannot_archive(client):
    case_no = "JT-ACCEPT-B-002"
    case = _create_case(client, case_no, project_id=2, output_id=2)
    original_uid = case["original_version_uid"]

    d = client.post("/api/completion/ledger", json={"case_no": case_no}).json()
    ledger_id = d["ledger"]["ledger_id"]
    client.post(f"/api/completion/ledger/{ledger_id}/receive")  # 仅登记实收

    check = client.get(f"/api/completion/cases/{case_no}/archive-check").json()
    assert check["verification"] == "received_only" and check["can_archive"] is False

    arch = client.post(f"/api/completion/cases/{case_no}/archive",
                       json={"archivist": "档案员 周档"}).json()
    assert arch["ok"] is False and arch["archived"] is False
    assert "正式签收" in arch["message"]

    project = client.get("/api/cooperation_project/2").json()
    assert project["status"] == "进行中"  # 原请求不能被贴成已归档
    assert "结题号" not in project

    # 合作方应能找到待签材料
    pending = client.get("/api/completion/partner/pending",
                         params={"partner": "北京大学生命科学学院"}).json()
    mine = [i for i in pending["items"] if i["case_no"] == case_no]
    assert len(mine) == 1 and mine[0]["pending_sign"] is True
    detail = client.get(f"/api/completion/cases/{case_no}").json()
    assert detail["view"]["签收状态"]["can_sign_original"] is True

    # 勘误发出后，试图把勘误版本当成原版签收必须被拒绝
    errata = _issue_errata(client, case_no, assignee="北大/四川林科院补验联系人 刘洋")
    bad = client.post(f"/api/completion/cases/{case_no}/sign",
                      json={"signer": "合作方", "use_version": errata["revision_version_uid"]}).json()
    assert bad["ok"] is False and "另行确认" in bad["message"]

    # 合作方完成原版正式签收后，归档通道恢复
    sign = client.post(f"/api/completion/cases/{case_no}/sign",
                       json={"signer": "合作方签收代表 李雪茹团队"}).json()
    assert sign["ok"] is True and sign["duplicate"] is False
    arch2 = client.post(f"/api/completion/cases/{case_no}/archive",
                        json={"archivist": "档案员 周档"}).json()
    assert arch2["ok"] is True and arch2["archived"] is True, arch2
    assert arch2["archive_record"]["archived_version_uid"] == original_uid


# ── 场景三：暂时取不到签收结果 → 归档申请按原号续办，恢复后成功 ──
def test_unavailable_then_resume_success(client):
    case_no = "JT-ACCEPT-C-003"
    case = _create_case(client, case_no, project_id=3, output_id=4)
    original_uid = case["original_version_uid"]
    _dispatch_receive_sign(client, case_no, signer="蒙古国自然保护区合作方代表")

    # 发送簿查询通道临时中断（取不到对方签收结果）
    avail = client.post("/api/completion/sync/query-availability", json={"available": False}).json()
    assert avail["ledger_query_available"] is False

    check = client.get(f"/api/completion/cases/{case_no}/archive-check").json()
    assert check["verification"] == "unavailable" and check["can_archive"] is False

    arch = client.post(f"/api/completion/cases/{case_no}/archive",
                       json={"archivist": "档案员 周档"}).json()
    assert arch["ok"] is True and arch["archived"] is False
    assert arch["verification"] == "unavailable"
    app_id = arch["application"]["app_id"]
    assert arch["application"]["case_no"] == case_no and arch["application"]["status"] == "待核对"

    project = client.get("/api/cooperation_project/3").json()
    assert project["status"] == "待立项"  # 申请待核对不等于归档

    # 断线期间续办：仍取不到，申请不重复建立，续办次数累加
    resume1 = client.post(f"/api/completion/cases/{case_no}/archive/resume", json={}).json()
    assert resume1["ok"] is True and resume1["archived"] is False
    assert resume1["application"]["app_id"] == app_id
    assert resume1["application"]["resume_count"] == 1

    # 通道恢复，从原号续办完成归档
    client.post("/api/completion/sync/query-availability", json={"available": True})
    resume2 = client.post(f"/api/completion/cases/{case_no}/archive/resume",
                          json={"archivist": "档案员 周档"}).json()
    assert resume2["ok"] is True and resume2["archived"] is True, resume2
    assert resume2["archive_record"]["archived_version_uid"] == original_uid
    assert resume2["application"]["status"] == "已归档"
    assert resume2["application"]["archive_record_id"] == resume2["archive_record"]["archive_record_id"]

    project3 = client.get("/api/cooperation_project/3").json()
    assert project3["status"] == "已结题" and project3["结题号"] == case_no

    # 合作项目嵌套别名也能查到该案卷
    nested = client.get("/api/cooperation_project/3/completion-case")
    assert nested.status_code == 200 and nested.json()["case"]["case_no"] == case_no


# ── 场景四：中断期间登记的申请，恢复后发现只有实收 → 续办仍被拒 ──
def test_resume_unsighed_after_outage_rejected(client):
    case_no = "JT-ACCEPT-D-004"
    _create_case(client, case_no, project_id=5, output_id=3)
    d = client.post("/api/completion/ledger", json={"case_no": case_no}).json()
    client.post(f"/api/completion/ledger/{d['ledger']['ledger_id']}/receive")

    client.post("/api/completion/sync/query-availability", json={"available": False})
    arch = client.post("/api/completion/cases/{0}/archive".format(case_no),
                       json={"archivist": "档案员"}).json()
    assert arch["archive_status"] == "待核对"
    app_id = arch["application"]["app_id"]

    client.post("/api/completion/sync/query-availability", json={"available": True})
    resume = client.post(f"/api/completion/cases/{case_no}/archive/resume", json={}).json()
    assert resume["ok"] is False and resume["verification"] == "received_only"
    apps = client.get("/api/completion/archive-applications", params={"case_no": case_no}).json()
    assert apps["total"] == 1 and apps["items"][0]["app_id"] == app_id
    assert apps["items"][0]["status"] == "核对未通过"

    # 嵌套归档别名同样拒绝
    nested = client.post("/api/cooperation_project/5/completion-archive", json={}).json()
    assert nested["ok"] is False

    project = client.get("/api/cooperation_project/5").json()
    assert project["status"] == "已立项"


# ── 场景五：演示态势幂等 + 路由顺序修复 ──
def test_demo_seed_idempotent_and_cross_routes_not_shadowed(client):
    r1 = client.post("/api/completion/demo/seed").json()
    assert r1["ok"] is True
    case_no = r1["case_detail"]["case"]["case_no"]
    assert case_no == "DEMO-JT-2026-001"
    receipt_id = r1["signature"]["receipt"]["receipt_id"]

    r2 = client.post("/api/completion/demo/seed").json()
    assert r2["ok"] is True
    assert r2["case_detail"]["receipt"]["receipt_id"] == receipt_id
    receipts = client.get("/api/completion/receipts",
                          params={"case_no": "DEMO-JT-2026-001"}).json()
    assert receipts["total"] == 1

    # 路由注册顺序修复：cross 两段式路径不再被通用资源路由的 int entry_id 吞成 422
    assert client.get("/api/cross/data-links").status_code == 200
    assert client.get("/api/cross/chain-status").status_code == 200
    assert client.get("/api/cross/module-snapshot").status_code == 200
    # 通用资源路由仍然正常
    assert client.get("/api/cooperation_project/1").status_code == 200
    assert client.get("/api/nope-module").status_code == 404


# ── 场景六：补验分派与结果登记的独立路径 ──
def test_errata_assign_and_register_without_verification(client):
    case_no = "JT-ACCEPT-E-005"
    _create_case(client, case_no, project_id=6, output_id=6)
    errata = _issue_errata(client, case_no, assignee="初始补验人")
    assigned = client.post(f"/api/completion/errata/{errata['errata_id']}/assign",
                           json={"assignee": "替补补验人 陈小东"}).json()
    assert assigned["errata"]["assignee"] == "替补补验人 陈小东"

    # 部分确认 + 编辑登记未完全确认
    ver = client.post(f"/api/completion/errata/{errata['errata_id']}/verify",
                      json={"result": "partial", "verifier": "替补补验人 陈小东",
                            "note": "一节修正采纳，另一节待核"}).json()
    assert ver["errata"]["verification_result"] == "partial"
    reg = client.post(f"/api/completion/errata/{errata['errata_id']}/register-result",
                     json={"confirmed": False, "editor": "陈小东"}).json()
    assert reg["errata"]["status"] == "未确认" and reg["errata"]["confirmed"] == 0
    output = client.get("/api/research_output/6").json()
    assert output["勘误确认状态"] == "未确认"


def test_missing_case_returns_404_on_get(client):
    assert client.get("/api/completion/cases/NO-SUCH-CASE").status_code == 404
    assert client.get("/api/completion/receipts/NOPE/trace").status_code == 404
    assert client.get("/api/cooperation_project/999/completion-case").status_code == 404


# ── 场景七：分发端把合作方实际签收写入原版发送簿，随后通道恢复送达确认 ──
def test_distribution_ledger_writes_signature_and_restore(client):
    case_no = "JT-ACCEPT-F-006"
    case = _create_case(client, case_no, project_id=4, output_id=5)
    original_uid = case["original_version_uid"]

    client.post("/api/completion/sync/block", json={"reason": "工作台断线"})
    d = client.post("/api/completion/ledger", json={"case_no": case_no}).json()
    ledger_id = d["ledger"]["ledger_id"]
    client.post(f"/api/completion/ledger/{ledger_id}/receive")

    # 负责分发的研究成果端把合作方的实际签收写入原版发送簿
    signed = client.post(f"/api/completion/ledger/{ledger_id}/sign",
                         json={"signer": "合作方签收代表 扎西"}).json()
    assert signed["ok"] is True and signed["duplicate"] is False
    assert signed["blocked"] is True
    assert signed["receipt"]["version_uid"] == original_uid
    assert signed["ledger"]["stage"] == "已签收"
    assert signed["ledger"]["receipt_id"] == signed["receipt"]["receipt_id"]

    # 档案员按原结题号核对到发送簿里实际完成的签收并归档
    check = client.get(f"/api/completion/cases/{case_no}/archive-check").json()
    assert check["verification"] == "signed"
    arch = client.post(f"/api/completion/cases/{case_no}/archive",
                       json={"archivist": "档案员 周档"}).json()
    assert arch["ok"] and arch["archived"]
    assert arch["archive_record"]["archived_version_uid"] == original_uid

    # 合作方重开原签收（结题详情页）能看到回执与已收稿状态
    reopened = client.get(f"/api/completion/cases/{case_no}").json()
    assert reopened["receipt"]["receipt_id"] == signed["receipt"]["receipt_id"]
    assert reopened["view"]["已收稿"]["stage"] == "已签收"

    # 恢复通道后，被拦截的签收确认送达合作项目工作台
    restored = client.post("/api/completion/sync/restore").json()
    assert restored["push_blocked"] is False
    assert restored["delivered_events"] >= 1
    after = client.get(f"/api/completion/cases/{case_no}").json()
    assert after["case"]["confirmation_received"] == 1


# ── 场景八：合作项目通用「结题归档」动作在有案卷时走签收闸门并同事务落账 ──
def test_generic_cooperation_action_enforces_flow_gate_and_commits(client):
    case_no = "JT-ACCEPT-G-007"
    _create_case(client, case_no, project_id=6, output_id=6)
    _dispatch_receive_sign(client, case_no, signer="合作方签收代表 陈小东团队")

    # 未归档前项目保持进行中
    assert client.get("/api/cooperation_project/6").json()["status"] == "进行中"

    # 档案员从合作项目工作台直接点「结题归档」（携带结题号与档案员）
    resp = client.post("/api/cooperation_project/6/actions", json={
        "action": "结题归档",
        "case_no": case_no,
        "values": {"档案员": "档案员 通用台"},
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True, data
    assert data["entry"]["status"] == "已结题"
    assert data["entry"]["结题号"] == case_no

    detail = client.get(f"/api/completion/cases/{case_no}").json()
    assert detail["case"]["status"] == "已归档"
    record = detail["archive_record"]
    assert record is not None
    assert record["archived_version_uid"] == detail["case"]["original_version_uid"]
    assert record["archivist"] == "档案员 通用台"

    # 未签收的项目走通用动作必须被闸门拒绝（用一个全新项目/案卷：仅登记实收）
    blocked_case = "JT-ACCEPT-H-008"
    _create_case(client, blocked_case, project_id=5, output_id=3)
    hd = client.post("/api/completion/ledger", json={"case_no": blocked_case}).json()
    client.post(f"/api/completion/ledger/{hd['ledger']['ledger_id']}/receive")
    # 项目5 另有 D 案卷（核对未通过）；新案卷成为最新，仅实收未正式签收
    rej = client.post("/api/cooperation_project/5/actions", json={"action": "结题归档"}).json()
    assert rej["ok"] is False and "正式签收" in rej["message"]
    assert client.get("/api/cooperation_project/5").json()["status"] == "已立项"
