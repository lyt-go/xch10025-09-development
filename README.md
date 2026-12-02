# 野生动物追踪与研究系统

生态学家、野外考察队员和数据分析师共同追踪野生动物活动轨迹，记录行为观测数据，分析种群迁徙规律后按研究周期汇总报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/cross_module.py 跨模块链路分析
│   ├── app/routers/completion.py 结题签收/勘误补验/归档核验接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/completion_flow.py 结题签收与勘误补验领域服务
│   ├── app/flow/store.py       签收/发送簿/勘误/归档流程表仓库
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 物种登记 | `species_register` | 物种档案 | 物种名称、保护等级、分布区域 |
| 追踪设备 | `tracking_device` | 设备档案 | 设备编号、设备类型、佩戴对象 |
| 位置记录 | `location_record` | 位置数据 | 设备编号、经纬度、海拔高度 |
| 行为观测 | `behavior_observe` | 观测记录 | 观测对象、行为类型、起止时间 |
| 栖息地调查 | `habitat_survey` | 调查数据 | 调查区域、植被类型、水源距离 |
| 种群普查 | `population_census` | 普查记录 | 普查区域、目标物种、调查方法 |
| 迁徙路线 | `migration_track` | 迁徙路径 | 追踪个体、起点区域、途经区域 |
| 救护记录 | `rescue_record` | 救护档案 | 救护对象、发现地点、伤病情況 |
| 遗传样本 | `genetic_sample` | 样本档案 | 样本编号、来源个体、样本类型 |
| 巡护记录 | `patrol_record` | 巡护日志 | 巡护路线、巡护人员、发现情况 |
| 影像档案 | `photo_archive` | 影像记录 | 拍摄对象、拍摄地点、影像类型 |
| 研究成果 | `research_output` | 研究产出 | 成果标题、研究主题、作者团队 |
| 威胁评估 | `threat_assessment` | 评估报告 | 评估对象、威胁类别、威胁程度 |
| 装备管理 | `equipment_mgmt` | 装备档案 | 装备名称、装备类型、购入日期 |
| 公众宣教 | `public_education` | 宣教资料 | 资料名称、宣教主题、目标受众 |
| 合作项目 | `cooperation_project` | 项目档案 | 项目名称、合作机构、项目周期 |
| 数据分析 | `data_analysis` | 分析记录 | 分析主题、数据来源、分析方法 |
| 年度总结 | `annual_summary` | 总结报告 | 报告年份、覆盖物种、主要发现 |

## 结题签收与勘误补验（新增流程）

合作项目原先只有通用的「结题归档」动作。新增的 **结题签收与勘误补验** 子系统
（后端 `app/services/completion_flow.py` + `app/flow/` 流程表 +
`app/routers/completion.py`，前端 `/completion-flow` 工作台）把题目中的跨端流程
落成可执行、可验收的状态流转：

```text
研究成果端发送簿：登记原版发送 → 登记原版实收 → 写入合作方实际签收（生成唯一回执）
        │  签收确认推送可被「拦截」（模拟合作项目归档工作台断线，事件留 blocked）
        ▼
合作方签收页：确认使用【原版】并提交（重复提交幂等，一次结题只有一份有效回执）
        │
        ├─ 另一位编辑发出勘误（修订部分 + 补验负责人）→ 合作方另行确认 / 补验
        │      └─ 研究编辑收到补验结果后在【原成果】登记勘误是否确认
        │
        ▼
档案员按【原结题号】核对发送簿里实际完成的签收：
  · signed（原版正式签收 + 有效回执）→ 凭原版凭据归档，合作项目置「已结题」，
    归档记录锁定原版版本 uid，未确认勘误继续留补验；
  · received_only / sent_only（只有实收、没有正式签收）→ 归档被拒，
    项目不得贴成已归档，合作方仍可在待签材料中找到原请求；
  · unavailable（暂时取不到对方签收结果）→ 归档申请按原号登记为「待核对」，
    通道恢复后从同一原号「续办」，不重复建档。
```

关键不变量：

- 一个原结题号至多一份有效签收回执（`flow_receipts.case_no` 唯一约束 + 服务幂等）。
- 回执只绑定合作方实际收到的原版版本（版本快照不可变），声明不采用尚未确认的更正；
  勘误产生后续版本，但归档版本永远指向原版，编辑登记勘误不改写归档版本。
- 已签收历史成果始终可按原版本查询：`GET /api/completion/versions/{version_uid}`、
  `GET /api/completion/outputs/{output_id}/versions`。
- 合作方可从回执回查具体版本与补验负责人：
  `GET /api/completion/receipts/{receipt_id}/trace`。

主要接口（均为 `/api/completion` 前缀，动作类接口业务失败仍返回 HTTP 200 与
`{ok:false,message}`，与既有资源动作约定一致；`GET /api/completion` 返回完整接口目录）：

| 环节 | 接口 |
| --- | --- |
| 通道断线/恢复 | `POST /state`（GET）、`/sync/block`、`/sync/restore`、`/sync/query-availability` |
| 结题案卷 | `GET/POST /cases`、`GET /cases/{case_no}`（合作方结题详情聚合：已收稿/修订部分/待确认材料/补验责任） |
| 合作方签收 | `POST /cases/{case_no}/sign`（确认使用原版）、`GET /cases/{case_no}/receipt` |
| 发送簿 | `GET/POST /ledger`、`POST /ledger/{ledger_id}/receive`（登记实收）、`POST /ledger/{ledger_id}/sign`（分发端写入实际签收） |
| 档案归档 | `GET /cases/{case_no}/archive-check`（按原结题号核对实际签收）、`POST /cases/{case_no}/archive`、`POST /cases/{case_no}/archive/resume` |
| 待签材料 | `GET /partner/pending?partner=` |
| 勘误补验 | `GET/POST /errata`、`POST /errata/{id}/assign`（分派补验人）、`POST /errata/{id}/verify`（提交补验结果）、`POST /errata/{id}/register-result`（编辑在原成果登记确认） |
| 回执/版本回查 | `GET /receipts`、`GET /receipts/{id}/trace`、`GET /versions/{uid}`、`GET /outputs/{id}/versions` |
| 归档申请 | `GET /archive-applications` |
| 演示态势 | `POST /demo/seed`（幂等复现题目开场：原版已签收写入发送簿、推送被拦截、勘误待确认） |

合作项目视角的嵌套别名：`GET /api/cooperation_project/{project_id}/completion-case`、
`POST .../completion-sign`、`POST .../completion-archive`、
`POST .../completion-archive/resume`。此外通用动作
`POST /api/cooperation_project/{id}/actions {"action":"结题归档"}` 在项目已建立
签收案卷时同样走上述签收闸门（流程表写入复用模块事务连接）。

验收测试（覆盖题目全部时序与不变量，使用独立临时数据库）：

```bash
cd backend && .venv/bin/python -m pytest tests/ -q
```

前端入口：左侧导航「结题签收勘误」（`/completion-flow`），合作项目列表每行另有
「结题签收核验」链接直达该案卷。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
