<template>
  <section class="page completion-flow" data-testid="completion-flow-page">
    <header class="page-head">
      <div>
        <h2>结题签收与勘误补验</h2>
        <p class="page-desc">
          合作方在待签收期核对研究成果原版并保留结题签收回执；勘误由合作方另行确认、留档补验；
          档案员按原结题号核对发送簿实际签收后，凭原版凭据办理结题归档。
        </p>
      </div>
      <div class="page-actions flow-toolbar">
        <label class="role-pick">
          <span>视角</span>
          <select v-model="roleFilter" data-testid="role-filter">
            <option value="">全部角色</option>
            <option value="partner">合作方</option>
            <option value="distributor">研究成果分发端</option>
            <option value="editor">研究编辑</option>
            <option value="archivist">档案员</option>
          </select>
        </label>
        <button class="btn" data-testid="refresh-all" type="button" :disabled="loading" @click="refreshAll">刷新</button>
        <button class="btn primary" data-testid="demo-seed" type="button" :disabled="busy !== ''" @click="loadDemo">
          载入题目演示态势
        </button>
      </div>
    </header>

    <p v-if="notice" class="flow-notice" :class="notice.type" role="status" data-testid="flow-notice">
      {{ notice.text }}
      <button class="link" type="button" @click="notice = null">关闭</button>
    </p>

    <!-- 通道 / 断线控制 -->
    <article class="flow-card sync-card" data-testid="sync-card">
      <div class="sync-chips">
        <span class="chip" :class="sync.push_blocked ? 'chip-warn' : 'chip-ok'" data-testid="chip-push">
          签收确认推送：{{ sync.push_blocked ? '已拦截（工作台断线）' : '通道正常' }}
        </span>
        <span class="chip" :class="sync.ledger_query_available === false ? 'chip-warn' : 'chip-ok'" data-testid="chip-query">
          发送簿签收核对：{{ sync.ledger_query_available === false ? '暂时取不到' : '可按原号核对' }}
        </span>
        <span class="chip chip-muted">被拦截事件 {{ sync.blocked_event_count ?? 0 }}</span>
        <span class="chip chip-muted">案卷 {{ overview.case_total ?? 0 }} · 有效回执 {{ overview.receipt_total ?? 0 }} ·
          待核对申请 {{ overview.application_pending ?? 0 }} · 已归档 {{ overview.archive_total ?? 0 }}</span>
      </div>
      <div class="sync-actions" v-if="showFor(['distributor', 'archivist', ''])">
        <button class="btn" type="button" data-testid="sync-block" :disabled="busy === 'block'" @click="doBlock">
          拦住发往合作项目的签收确认
        </button>
        <button class="btn" type="button" data-testid="sync-restore" :disabled="busy === 'restore'" @click="doRestore">
          恢复通道并送达拦截事件
        </button>
        <button class="btn" type="button" data-testid="query-off" :disabled="busy === 'queryOff'" @click="setQuery(false)">
          模拟发送簿查询中断
        </button>
        <button class="btn" type="button" data-testid="query-on" :disabled="busy === 'queryOn'" @click="setQuery(true)">
          恢复发送簿查询
        </button>
      </div>
    </article>

    <div class="flow-grid">
      <!-- 左：案卷列表与建档 -->
      <div class="flow-col">
        <article class="flow-card">
          <h3>结题案卷（原请求 / 原结题号）</h3>
          <div class="table-scroll">
            <table class="data-table" data-testid="case-table">
              <thead>
                <tr><th>结题号</th><th>合作项目</th><th>合作方</th><th>原版</th><th>签收</th><th>勘误</th><th>归档</th></tr>
              </thead>
              <tbody>
                <tr v-for="c in cases" :key="c.case_no" :data-testid="`case-row-${c.case_no}`"
                    :class="{ 'row-selected': c.case_no === selectedNo }" @click="selectCase(c.case_no)">
                  <td><button class="link" type="button" :data-testid="`select-case-${c.case_no}`">{{ c.case_no }}</button></td>
                  <td>{{ c.project_name }}</td>
                  <td>{{ c.partner }}</td>
                  <td class="mono">{{ c.original_version_uid }}</td>
                  <td><span class="status-badge" :class="c.signed ? 'badge-green' : 'badge-amber'">{{ c.signed ? '已签收' : (c.ledger_stage || '待发送') }}</span></td>
                  <td>{{ c.pending_errata }} 待补 / {{ c.errata_total }} 共</td>
                  <td><span class="status-badge" :class="c.archived ? 'badge-green' : 'badge-gray'">{{ c.archived ? '已归档' : (c.archive_status || '未申请') }}</span></td>
                </tr>
                <tr v-if="!cases.length"><td colspan="7" class="empty-state">暂无结题案卷，可建档或载入演示态势</td></tr>
              </tbody>
            </table>
          </div>
        </article>

        <article class="flow-card" v-if="showFor(['archivist', ''])">
          <h3>新建结题案卷</h3>
          <form class="case-form" @submit.prevent="createCase">
            <label><span>原结题号（留空自动生成）</span>
              <input v-model="createForm.case_no" data-testid="create-case-no" placeholder="如 JT-2026-001" />
            </label>
            <label><span>合作项目</span>
              <select v-model="createForm.project_id" data-testid="create-project">
                <option value="">请选择合作项目</option>
                <option v-for="p in projects" :key="p.id" :value="String(p.id)">{{ p.id }} · {{ p['项目名称'] }}</option>
              </select>
            </label>
            <label><span>原研究成果</span>
              <select v-model="createForm.output_id" data-testid="create-output">
                <option value="">请选择研究成果（原版）</option>
                <option v-for="o in outputs" :key="o.id" :value="String(o.id)">{{ o.id }} · {{ o['成果标题'] }}</option>
              </select>
            </label>
            <label><span>合作方（留空取项目合作机构）</span>
              <input v-model="createForm.partner" data-testid="create-partner" />
            </label>
            <button class="btn primary" type="submit" data-testid="submit-create-case" :disabled="busy === 'createCase'">建立原请求</button>
          </form>
        </article>

        <article class="flow-card">
          <h3>合作方待签材料</h3>
          <button class="btn" type="button" data-testid="load-pending" :disabled="busy === 'pending'" @click="loadPending">查询待签 / 待确认</button>
          <ul v-if="pendingList.length" class="pending-list" data-testid="pending-list">
            <li v-for="p in pendingList" :key="p.case_no">
              <button class="link" type="button" @click="selectCase(p.case_no)">{{ p.case_no }}</button>
              <span>{{ p.output_title }}</span>
              <span class="status-badge" :class="p.pending_sign ? 'badge-amber' : 'badge-green'">
                {{ p.pending_sign ? '待原版签收' : '原版已签收' }}
              </span>
              <span class="chip chip-warn" v-if="p.pending_errata_count">勘误待确认 {{ p.pending_errata_count }}</span>
              <span class="owner-line" v-for="o in p.verification_owners" :key="o.errata_id">
                补验：{{ o.assignee }}（{{ o.status }}）
              </span>
            </li>
          </ul>
          <p v-else class="empty-state">点击查询，或选中案卷查看详情</p>
        </article>
      </div>

      <!-- 右：案卷详情工作台 -->
      <div class="flow-col flow-detail-col">
        <p v-if="!detail" class="flow-card empty-state detail-placeholder" data-testid="detail-placeholder">
          从左侧选择一个原结题号，打开结题详情 / 签收页 / 发送簿 / 勘误补验 / 归档办理台。
        </p>

        <template v-else>
          <article class="flow-card detail-head-card" data-testid="case-detail">
            <div class="detail-title-row">
              <div>
                <h3 data-testid="detail-case-no">{{ detail.case.case_no }}</h3>
                <p class="muted">{{ detail.case.project_name }} ｜ 合作方：{{ detail.case.partner }}</p>
                <p class="muted">原成果：#{{ detail.case.output_id }} {{ detail.case.output_title }}</p>
              </div>
              <div class="detail-badges">
                <span class="status-badge" :class="detail.receipt ? 'badge-green' : 'badge-amber'" data-testid="detail-sign-badge">
                  {{ detail.receipt ? '原版已签收' : '待签收期' }}
                </span>
                <span class="status-badge" :class="detail.archive_record ? 'badge-green' : 'badge-gray'" data-testid="detail-archive-badge">
                  {{ detail.archive_record ? '已归档' : (detail.case.archive_status || '未归档') }}
                </span>
              </div>
            </div>

            <!-- 合作方结题详情页：已收稿 / 修订部分 / 待确认材料 -->
            <div class="detail-section" data-testid="partner-detail-sections">
              <h4>结题详情（合作方视图）</h4>
              <div class="received-box" data-testid="received-box">
                <span class="status-badge" :class="received.received ? 'badge-green' : 'badge-gray'">
                  {{ received.received ? '已收稿' : '尚未实收' }}
                </span>
                <span>发送簿阶段：{{ received.stage }}</span>
                <span v-if="received.received_at">实收时间：{{ received.received_at }}</span>
                <span>收到版本：<b class="mono">{{ received.version_uid }}</b>（{{ received.version_label }}）</span>
                <button class="link" type="button" data-testid="view-original-version" @click="showVersion(detail.original_version?.version_uid)">查看原版版本快照</button>
              </div>

              <div class="revision-block" v-if="revisions.length" data-testid="revisions-block">
                <h5>修订部分（勘误）</h5>
                <div v-for="rev in revisions" :key="rev.errata_id" class="errata-card" :data-testid="`revision-${rev.errata_id}`">
                  <div class="errata-head">
                    <b>{{ rev.errata_id }} · {{ rev.title }}</b>
                    <span class="status-badge badge-amber">{{ rev.status }}</span>
                  </div>
                  <p class="muted">发出编辑：{{ rev.issued_by }} ｜ 发出时间：{{ rev.issued_at }} ｜ 当前补验负责人：<b data-testid="errata-owner">{{ rev.assignee }}</b></p>
                  <table class="data-table section-table">
                    <thead><tr><th>章节 / 位置</th><th>原文</th><th>修订后</th><th>依据</th></tr></thead>
                    <tbody>
                      <tr v-for="(s, i) in rev.sections" :key="i">
                        <td>{{ s.section || '—' }}</td><td>{{ s.original || '—' }}</td>
                        <td class="corrected">{{ s.corrected }}</td><td>{{ s.reason || '—' }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <div class="pending-materials" data-testid="pending-materials">
                <h5>这次待确认的材料（勘误须另行确认，不并入原版签收）</h5>
                <p v-if="!pendingMaterials.length" class="empty-state">当前没有待合作方确认的勘误材料</p>
                <div v-for="e in pendingMaterials" :key="e.errata_id" class="material-card" :data-testid="`pending-material-${e.errata_id}`">
                  <b>{{ e.errata_id }} · {{ e.title }}</b>
                  <span class="chip chip-warn">待合作方确认</span>
                  <span class="owner-line">补验负责人：{{ e.assignee }}</span>
                  <div class="material-actions" v-if="showFor(['partner', 'editor', ''])">
                    <input v-model="verifyNotes[e.errata_id]" :data-testid="`verify-note-${e.errata_id}`" placeholder="补验说明（可选）" />
                    <button class="btn primary" type="button" :data-testid="`verify-confirm-${e.errata_id}`"
                            :disabled="busy === `verify-${e.errata_id}`" @click="submitVerify(e.errata_id, 'confirmed')">合作方确认</button>
                    <button class="btn" type="button" :data-testid="`verify-partial-${e.errata_id}`"
                            :disabled="busy === `verify-${e.errata_id}`" @click="submitVerify(e.errata_id, 'partial')">部分确认</button>
                    <button class="btn" type="button" :data-testid="`verify-reject-${e.errata_id}`"
                            :disabled="busy === `verify-${e.errata_id}`" @click="submitVerify(e.errata_id, 'rejected')">不确认</button>
                  </div>
                </div>
              </div>
            </div>
          </article>

          <!-- 原版签收页 / 回执 -->
          <article class="flow-card" data-testid="sign-card">
            <h3>合作方签收页：确认使用原版并提交</h3>
            <div v-if="!detail.receipt" class="sign-form-wrap">
              <form class="case-form" @submit.prevent="partnerSign">
                <label><span>签收人</span>
                  <input v-model="signForm.signer" data-testid="signer-input" placeholder="合作方签收代表姓名" />
                </label>
                <p class="sign-hint">
                  本次签收仅确认收到并采用 <b>{{ detail.original_version.version_no }}</b>
                  《{{ detail.original_version.title }}》（{{ detail.original_version.version_uid }}）作为结题版本；
                  未确认的勘误不会写入回执。
                </p>
                <button class="btn primary" type="submit" data-testid="partner-sign-submit" :disabled="busy === 'partnerSign'">
                  确认使用原版并提交签收
                </button>
              </form>
            </div>
            <div v-else class="receipt-box" data-testid="receipt-box">
              <div class="receipt-head">
                <h4>结题签收回执 {{ detail.receipt.receipt_id }}</h4>
                <span class="status-badge badge-green">有效（唯一）</span>
              </div>
              <p class="receipt-statement" data-testid="receipt-statement">{{ detail.receipt.statement }}</p>
              <dl class="receipt-meta">
                <dt>签收版本</dt><dd class="mono">{{ detail.receipt.version_uid }}（{{ detail.receipt.version_label }}）指纹 {{ detail.receipt.version_fingerprint }}</dd>
                <dt>签收人 / 时间</dt><dd>{{ detail.receipt.signer }} ｜ {{ detail.receipt.signed_at }}</dd>
                <dt>已采用勘误</dt><dd>{{ detail.receipt.adopted_errata.length ? detail.receipt.adopted_errata.join('、') : '无（未确认更正不声称采用）' }}</dd>
                <dt>在途勘误</dt><dd>{{ detail.receipt.pending_errata.join('、') || '无' }}</dd>
              </dl>
              <button class="btn" type="button" data-testid="trace-receipt" @click="showTrace(detail.receipt.receipt_id)">
                从签收结果回查本次成果版本与补验负责人
              </button>
            </div>
          </article>

          <!-- 发送簿 -->
          <article class="flow-card" v-if="showFor(['distributor', 'archivist', ''])">
            <h3>研究成果端 · 原版发送簿</h3>
            <div class="card-actions">
              <button class="btn primary" type="button" data-testid="register-dispatch" :disabled="busy === 'dispatch'" @click="registerDispatch">
                登记原版发送
              </button>
            </div>
            <div class="table-scroll">
              <table class="data-table" data-testid="ledger-table">
                <thead><tr><th>发送簿号</th><th>版本</th><th>阶段</th><th>发送时间</th><th>实收时间</th><th>签收时间/签收人</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-for="l in detail.ledger" :key="l.ledger_id" :data-testid="`ledger-row-${l.ledger_id}`">
                    <td class="mono">{{ l.ledger_id }}</td>
                    <td class="mono">{{ l.version_uid }}</td>
                    <td><span class="status-badge" :class="l.stage === '已签收' ? 'badge-green' : l.stage === '已实收' ? 'badge-amber' : 'badge-gray'">{{ l.stage }}</span></td>
                    <td>{{ l.sent_at || '—' }}</td>
                    <td>{{ l.received_at || '—' }}</td>
                    <td>{{ l.signed_at ? `${l.signed_at} / ${l.signer}` : '—' }}</td>
                    <td class="row-actions">
                      <button v-if="l.stage === '已发送'" class="link" type="button" :data-testid="`receive-${l.ledger_id}`"
                              :disabled="busy === `receive-${l.ledger_id}`" @click="receiveLedger(l.ledger_id)">登记原版实收</button>
                      <button v-if="l.stage === '已实收'" class="link" type="button" :data-testid="`ledger-sign-${l.ledger_id}`"
                              :disabled="busy === `ledger-sign-${l.ledger_id}`" @click="signLedger(l.ledger_id)">写入实际签收</button>
                      <span v-if="l.stage === '已签收'" class="muted">{{ l.receipt_id }}</span>
                    </td>
                  </tr>
                  <tr v-if="!detail.ledger.length"><td colspan="7" class="empty-state">发送簿暂无记录</td></tr>
                </tbody>
              </table>
            </div>
          </article>

          <!-- 勘误发出与补验登记 -->
          <article class="flow-card" v-if="showFor(['editor', 'partner', ''])">
            <h3>勘误发出与补验登记</h3>
            <form class="errata-form" @submit.prevent="issueErrata">
              <div class="errata-form-row">
                <label><span>勘误标题</span><input v-model="errataForm.title" data-testid="errata-title" placeholder="如：表3距离数据勘误" /></label>
                <label><span>发出编辑（另一位编辑）</span><input v-model="errataForm.issued_by" data-testid="errata-issued-by" /></label>
                <label><span>当前补验负责人</span><input v-model="errataForm.assignee" data-testid="errata-assignee" placeholder="合作方补验组 / 补验人" /></label>
              </div>
              <div v-for="(s, i) in errataForm.sections" :key="i" class="section-edit-row">
                <input v-model="s.section" :data-testid="`section-${i}-name`" placeholder="章节/位置" />
                <input v-model="s.original" :data-testid="`section-${i}-original`" placeholder="原文" />
                <input v-model="s.corrected" :data-testid="`section-${i}-corrected`" placeholder="修订后内容" />
                <input v-model="s.reason" :data-testid="`section-${i}-reason`" placeholder="依据/原因" />
                <button class="btn ghost" type="button" @click="removeSection(i)">删除</button>
              </div>
              <div class="card-actions">
                <button class="btn" type="button" data-testid="add-section" @click="addSection">+ 新增修订部分</button>
                <button class="btn primary" type="submit" data-testid="issue-errata-submit" :disabled="busy === 'issueErrata'">发出勘误（须合作方另行确认）</button>
              </div>
            </form>

            <div class="errata-list" data-testid="errata-list">
              <div v-for="e in errataRows" :key="e.errata_id" class="errata-admin-card" :data-testid="`errata-admin-${e.errata_id}`">
                <div class="errata-head">
                  <b>{{ e.errata_id }} · {{ e.title }}</b>
                  <span class="status-badge" :class="e.status === '已确认' ? 'badge-green' : e.status === '未确认' ? 'badge-red' : 'badge-amber'">{{ e.status }}</span>
                </div>
                <p class="muted">发出：{{ e.issued_by }}（{{ e.issued_at }}）｜ 补验结果：{{ e.verification_result || '未提交' }}（{{ e.verifier || '—' }}）
                  ｜ 编辑登记：{{ e.editor_registered_by ? `${e.editor_registered_by} @ ${e.editor_registered_at}：${e.confirmed ? '已确认' : '未确认'}` : '待研究编辑登记' }}</p>
                <div class="assign-row">
                  <input v-model="assignForms[e.errata_id]" :data-testid="`assign-input-${e.errata_id}`" :placeholder="`当前补验负责人：${e.assignee}`" />
                  <button class="btn" type="button" :data-testid="`assign-submit-${e.errata_id}`"
                          :disabled="busy === `assign-${e.errata_id}`" @click="assignErrata(e.errata_id)">分派 / 变更补验人</button>
                </div>
                <div class="material-actions">
                  <button class="btn" type="button" :data-testid="`register-yes-${e.errata_id}`"
                          :disabled="busy === `register-${e.errata_id}`" @click="registerResult(e.errata_id, true)">研究编辑登记：勘误已确认</button>
                  <button class="btn" type="button" :data-testid="`register-no-${e.errata_id}`"
                          :disabled="busy === `register-${e.errata_id}`" @click="registerResult(e.errata_id, false)">研究编辑登记：勘误未确认</button>
                </div>
              </div>
            </div>
          </article>

          <!-- 档案员归档台 -->
          <article class="flow-card archive-card" v-if="showFor(['archivist', ''])">
            <h3>档案员 · 原结题归档办理</h3>
            <form class="case-form archive-form" @submit.prevent="archive">
              <label><span>档案员</span><input v-model="archiveForm.archivist" data-testid="archivist-input" /></label>
              <button class="btn" type="button" data-testid="archive-check-btn" :disabled="busy === 'check'" @click="archiveCheck">按原结题号核对发送簿签收</button>
              <button class="btn primary" type="submit" data-testid="archive-submit" :disabled="busy === 'archive'">办理原结题归档（凭原版凭据）</button>
              <button class="btn" type="button" data-testid="archive-resume" :disabled="busy === 'resume'" @click="resume">从原号续办归档申请</button>
            </form>
            <div v-if="checkResult" class="check-box" :class="checkResult.can_archive ? 'check-ok' : 'check-warn'" data-testid="check-result">
              <b>核对结果：{{ checkResult.verification }}</b>
              <p>{{ checkResult.message }}</p>
            </div>
            <div v-if="detail.archive_application" class="app-box" data-testid="archive-application">
              <h4>归档申请 {{ detail.archive_application.app_id }}</h4>
              <p>状态：<b>{{ detail.archive_application.status }}</b> ｜ 续办次数：{{ detail.archive_application.resume_count }}
                ｜ 申请档案员：{{ detail.archive_application.requested_by }}</p>
            </div>
            <div v-if="detail.archive_record" class="archive-record-box" data-testid="archive-record">
              <h4>归档记录 {{ detail.archive_record.archive_record_id }}</h4>
              <dl class="receipt-meta">
                <dt>归档版本（锁定，不得改为后来版本）</dt>
                <dd class="mono">{{ detail.archive_record.archived_version_uid }}（{{ detail.archive_record.archived_version_label }}）</dd>
                <dt>原版凭据</dt><dd>{{ detail.archive_record.credential_summary }}</dd>
                <dt>留补验勘误</dt><dd>{{ (detail.archive_record.pending_errata || []).join('、') || '无' }}</dd>
                <dt>已完成勘误</dt><dd>{{ (detail.archive_record.completed_errata || []).join('、') || '无' }}</dd>
                <dt>档案员 / 时间</dt><dd>{{ detail.archive_record.archivist }} ｜ {{ detail.archive_record.archived_at }}</dd>
              </dl>
            </div>
          </article>
        </template>
      </div>
    </div>

    <!-- 版本快照弹窗 -->
    <div v-if="versionView" class="modal-backdrop" data-testid="version-modal" @click.self="versionView = null">
      <div class="modal">
        <h3>成果版本快照 {{ versionView.version_uid }}</h3>
        <p class="muted">{{ versionView.version_no }} ｜ {{ versionView.kind }} ｜ 指纹 {{ versionView.content_fingerprint }}</p>
        <pre class="json-block">{{ JSON.stringify(versionView.content ?? versionView, null, 2) }}</pre>
        <div class="page-actions"><button class="btn primary" type="button" @click="versionView = null">关闭</button></div>
      </div>
    </div>

    <!-- 回执回查弹窗 -->
    <div v-if="trace" class="modal-backdrop" data-testid="trace-modal" @click.self="trace = null">
      <div class="modal modal-wide">
        <h3>签收结果回查</h3>
        <p><b>本次收到的具体版本：</b><span class="mono">{{ trace.received_version?.version_uid }}</span>
          （{{ trace.received_version?.version_no }}）《{{ trace.received_version?.title }}》</p>
        <p><b>归档版本一致性：</b>{{ trace.version_trace?.same_version ? '回执版本与归档版本一致（原版）' : '不一致' }}</p>
        <h4>更正目前由谁补验</h4>
        <ul>
          <li v-for="e in trace.errata_verification" :key="e.errata_id">
            {{ e.errata_id }}《{{ e.title }}》→ 补验负责人：<b>{{ e.assignee }}</b> ｜ 状态：{{ e.status }}
          </li>
          <li v-if="!trace.errata_verification.length" class="empty-state">该签收无关联勘误</li>
        </ul>
        <pre class="json-block">{{ JSON.stringify(trace, null, 2) }}</pre>
        <div class="page-actions"><button class="btn primary" type="button" @click="trace = null">关闭</button></div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import { completionApi, type FlowDict } from '@/api/completion'
import { listEntries } from '@/api/backend-service'

const route = useRoute()

const loading = ref(false)
const busy = ref('')
const notice = ref<{ type: 'ok' | 'err'; text: string } | null>(null)

const sync = ref<FlowDict>({})
const overview = ref<FlowDict>({})
const cases = ref<FlowDict[]>([])
const selectedNo = ref('')
const detail = ref<FlowDict | null>(null)
const checkResult = ref<FlowDict | null>(null)
const trace = ref<FlowDict | null>(null)
const versionView = ref<FlowDict | null>(null)
const pendingList = ref<FlowDict[]>([])

const projects = ref<FlowDict[]>([])
const outputs = ref<FlowDict[]>([])

const roleFilter = ref('')
const createForm = reactive({ case_no: '', project_id: '', output_id: '', partner: '' })
const signForm = reactive({ signer: '合作方签收代表' })
const archiveForm = reactive({ archivist: '档案员' })
const errataForm = reactive<{
  title: string
  issued_by: string
  assignee: string
  sections: { section: string; original: string; corrected: string; reason: string }[]
}>({
  title: '',
  issued_by: '赵强（研究编辑）',
  assignee: '',
  sections: [{ section: '', original: '', corrected: '', reason: '' }],
})
const assignForms = reactive<Record<string, string>>({})
const verifyNotes = reactive<Record<string, string>>({})

const errataRows = computed<FlowDict[]>(() => detail.value?.errata ?? [])
const receipt = computed<FlowDict | null>(() => detail.value?.receipt ?? null)
const received = computed<FlowDict>(() => detail.value?.view?.['已收稿'] ?? {})
const revisions = computed<FlowDict[]>(() => detail.value?.view?.['修订部分'] ?? [])
const pendingMaterials = computed<FlowDict[]>(() => detail.value?.view?.['待确认材料'] ?? [])

function showFor(roles: string[]): boolean {
  return roleFilter.value === '' || roles.includes(roleFilter.value)
}

function flash(type: 'ok' | 'err', text: string) {
  notice.value = { type, text }
}

async function runAction(key: string, fn: () => Promise<FlowDict>, after?: () => Promise<void> | void): Promise<FlowDict | null> {
  busy.value = key
  try {
    const result = await fn()
    if (result && result.ok === false) {
      flash('err', result.message || '操作未完成')
    } else {
      flash('ok', result?.message || '操作完成')
    }
    await refreshAll()
    if (selectedNo.value) await loadDetail()
    if (after) await after()
    return result
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '操作失败')
    return null
  } finally {
    busy.value = ''
  }
}

async function refreshAll() {
  loading.value = true
  try {
    const [state, ov, casePage] = await Promise.all([
      completionApi.state(),
      completionApi.overview(),
      completionApi.listCases(),
    ])
    sync.value = state
    overview.value = ov
    cases.value = casePage.items
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '数据加载失败')
  } finally {
    loading.value = false
  }
}

async function loadDetail() {
  if (!selectedNo.value) {
    detail.value = null
    return
  }
  try {
    detail.value = await completionApi.caseDetail(selectedNo.value)
    for (const e of detail.value.errata ?? []) {
      if (assignForms[e.errata_id] === undefined) assignForms[e.errata_id] = e.assignee || ''
      if (verifyNotes[e.errata_id] === undefined) verifyNotes[e.errata_id] = ''
    }
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '详情加载失败')
  }
}

async function selectCase(caseNo: string) {
  selectedNo.value = caseNo
  checkResult.value = null
  await loadDetail()
}

async function loadPending() {
  busy.value = 'pending'
  try {
    const page = await completionApi.partnerPending()
    pendingList.value = page.items
    flash('ok', `查到 ${page.total} 个案卷，其中待原版签收 ${page.pending_sign_total} 个、勘误待确认 ${page.pending_errata_total} 项`)
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '待签材料查询失败')
  } finally {
    busy.value = ''
  }
}

async function loadDemo() {
  busy.value = 'demo'
  try {
    const result = await completionApi.demoSeed()
    flash('ok', result.message || '演示态势已就绪')
    await refreshAll()
    const no = result.case_detail?.case?.case_no || 'DEMO-JT-2026-001'
    await selectCase(no)
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '演示数据载入失败')
  } finally {
    busy.value = ''
  }
}

async function createCase() {
  const body: FlowDict = {
    case_no: createForm.case_no || undefined,
    project_id: createForm.project_id ? Number(createForm.project_id) : undefined,
    output_id: createForm.output_id ? Number(createForm.output_id) : undefined,
    partner: createForm.partner || undefined,
  }
  const result = await runAction('createCase', () => completionApi.createCase(body))
  if (result?.ok) {
    createForm.case_no = ''
    createForm.project_id = ''
    createForm.output_id = ''
    createForm.partner = ''
    await selectCase(result.case.case_no)
  }
}

async function doBlock() {
  await runAction('block', () => completionApi.blockPush())
}
async function doRestore() {
  await runAction('restore', () => completionApi.restorePush())
}
async function setQuery(available: boolean) {
  await runAction(available ? 'queryOn' : 'queryOff', () => completionApi.setQueryAvailable(available))
}

async function registerDispatch() {
  await runAction('dispatch', () => completionApi.registerDispatch({ case_no: selectedNo.value }))
}
async function receiveLedger(ledgerId: string) {
  await runAction(`receive-${ledgerId}`, () => completionApi.receiveLedger(ledgerId))
}
async function signLedger(ledgerId: string) {
  await runAction(`ledger-sign-${ledgerId}`, () =>
    completionApi.signLedger(ledgerId, { signer: signForm.signer }))
}
async function partnerSign() {
  await runAction('partnerSign', () =>
    completionApi.partnerSign(selectedNo.value, { signer: signForm.signer }))
}

async function archiveCheck() {
  busy.value = 'check'
  try {
    checkResult.value = await completionApi.archiveCheck(selectedNo.value)
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '核对失败')
  } finally {
    busy.value = ''
  }
}
async function archive() {
  const result = await runAction('archive', () =>
    completionApi.archive(selectedNo.value, { archivist: archiveForm.archivist }))
  if (result?.ok) checkResult.value = await completionApi.archiveCheck(selectedNo.value).catch(() => null)
}
async function resume() {
  await runAction('resume', () => completionApi.resume(selectedNo.value, { archivist: archiveForm.archivist }))
}

function addSection() {
  errataForm.sections.push({ section: '', original: '', corrected: '', reason: '' })
}
function removeSection(index: number) {
  errataForm.sections.splice(index, 1)
}
async function issueErrata() {
  const sections = errataForm.sections
    .filter((s) => s.corrected.trim())
    .map((s) => ({ section: s.section, original: s.original, corrected: s.corrected, reason: s.reason }))
  if (!sections.length) {
    flash('err', '请至少填写一条修订后内容')
    return
  }
  const result = await runAction('issueErrata', () => completionApi.issueErrata({
    case_no: selectedNo.value,
    title: errataForm.title || undefined,
    issued_by: errataForm.issued_by,
    assignee: errataForm.assignee || undefined,
    sections,
  }))
  if (result?.ok) {
    errataForm.title = ''
    errataForm.assignee = ''
    errataForm.sections = [{ section: '', original: '', corrected: '', reason: '' }]
  }
}
async function assignErrata(errataId: string) {
  const assignee = assignForms[errataId]?.trim()
  if (!assignee) {
    flash('err', '请填写补验负责人')
    return
  }
  await runAction(`assign-${errataId}`, () => completionApi.assignErrata(errataId, assignee))
}
async function submitVerify(errataId: string, result2: string) {
  await runAction(`verify-${errataId}`, () => completionApi.verifyErrata(errataId, {
    result: result2,
    note: verifyNotes[errataId] || '',
  }))
}
async function registerResult(errataId: string, confirmed: boolean) {
  await runAction(`register-${errataId}`, () =>
    completionApi.registerErrataResult(errataId, { confirmed, editor: '研究编辑（工作台）' }))
}

async function showTrace(receiptId: string) {
  try {
    trace.value = await completionApi.traceReceipt(receiptId)
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '回查失败')
  }
}
async function showVersion(versionUid: string) {
  if (!versionUid) return
  try {
    versionView.value = await completionApi.getVersion(versionUid)
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '版本读取失败')
  }
}

onMounted(async () => {
  try {
    const [projectPage, outputPage] = await Promise.all([
      listEntries('cooperation_project'),
      listEntries('research_output'),
    ])
    projects.value = projectPage.items as unknown as FlowDict[]
    outputs.value = outputPage.items as unknown as FlowDict[]
  } catch {
    // 下拉数据失败不阻断流程台
  }
  await refreshAll()
  const projectId = route.query.projectId
  if (projectId) {
    try {
      const pc = await completionApi.projectCase(String(projectId))
      await selectCase(pc.case.case_no)
      return
    } catch {
      createForm.project_id = String(projectId)
    }
  }
  const caseNo = route.query.caseNo
  if (caseNo && cases.value.some((c) => c.case_no === caseNo)) {
    await selectCase(String(caseNo))
  }
})
</script>

<style scoped>
.completion-flow { --flow-border: #cfdbd5; }
.flow-toolbar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.role-pick { display: flex; align-items: center; gap: 6px; font-size: 13px; color: #50665e; }
.role-pick select { padding: 6px 10px; border: 1px solid #9eafa4; border-radius: 6px; font-size: 13px; }
.flow-notice { padding: 10px 14px; border-radius: 8px; font-size: 13px; display: flex; justify-content: space-between; gap: 12px; align-items: center; }
.flow-notice.ok { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
.flow-notice.err { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
.flow-card { background: #fff; border: 1px solid var(--flow-border); border-radius: 10px; padding: 16px; margin-bottom: 16px; }
.flow-card h3 { margin: 0 0 12px; font-size: 17px; color: #173c32; }
.flow-card h4 { margin: 14px 0 8px; font-size: 15px; color: #173c32; }
.flow-card h5 { margin: 12px 0 8px; font-size: 14px; color: #344e40; }
.flow-grid { display: grid; grid-template-columns: minmax(380px, 460px) 1fr; gap: 16px; align-items: start; }
.flow-col { min-width: 0; }
.flow-detail-col { min-width: 0; }
@media (max-width: 1100px) { .flow-grid { grid-template-columns: 1fr; } }
.sync-card { position: sticky; top: 12px; z-index: 5; }
.sync-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.sync-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.chip { display: inline-flex; align-items: center; padding: 3px 10px; border-radius: 999px; font-size: 12px; border: 1px solid var(--flow-border); background: #f1f5f9; color: #334155; }
.chip-ok { background: #dcfce7; border-color: #86efac; color: #166534; }
.chip-warn { background: #fef3c7; border-color: #fcd34d; color: #92400e; }
.chip-muted { background: #e6ede7; color: #344e40; }
.status-badge { display: inline-block; padding: 2px 9px; border-radius: 10px; font-size: 12px; font-weight: 600; white-space: nowrap; }
.badge-green { background: #dcfce7; color: #166534; }
.badge-amber { background: #fef3c7; color: #92400e; }
.badge-red { background: #fee2e2; color: #991b1b; }
.badge-gray { background: #e2e8f0; color: #475569; }
.mono { font-family: "IBM Plex Mono", monospace; font-size: 12px; word-break: break-all; }
.muted { color: #50665e; font-size: 12px; margin: 4px 0; }
.row-selected { outline: 2px solid #175849; outline-offset: -2px; }
.case-form { display: flex; flex-direction: column; gap: 10px; }
.case-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #50665e; }
.case-form input, .case-form select, .section-edit-row input, .assign-row input, .material-actions input {
  padding: 8px 10px; border: 1px solid #9eafa4; border-radius: 6px; font: inherit; font-size: 13px; width: 100%;
}
.card-actions { display: flex; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
.pending-list { list-style: none; margin: 8px 0 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.pending-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; padding: 8px; border: 1px solid var(--flow-border); border-radius: 8px; background: #fafbfc; }
.owner-line { width: 100%; font-size: 12px; color: #8a5a17; }
.detail-placeholder { padding: 40px 20px; }
.detail-title-row { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.detail-badges { display: flex; gap: 8px; align-items: flex-start; }
.detail-section { border-top: 1px dashed var(--flow-border); margin-top: 14px; padding-top: 6px; }
.received-box { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; font-size: 13px; background: #f4f8f5; border: 1px solid var(--flow-border); border-radius: 8px; padding: 10px 12px; }
.errata-card, .material-card, .errata-admin-card { border: 1px solid var(--flow-border); border-radius: 8px; padding: 12px; margin: 10px 0; background: #fcfdfc; }
.errata-head { display: flex; justify-content: space-between; gap: 8px; align-items: center; flex-wrap: wrap; }
.section-table { margin-top: 8px; }
.section-table .corrected { color: #166534; font-weight: 600; }
.material-card { background: #fffbeb; border-color: #fcd34d; display: flex; flex-direction: column; gap: 8px; }
.material-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.material-actions input { flex: 1 1 180px; }
.sign-hint { font-size: 12px; color: #50665e; background: #f4f8f5; border-radius: 8px; padding: 10px; border: 1px solid var(--flow-border); }
.receipt-box { background: #f0f7f2; border: 1px solid #86b89c; border-radius: 10px; padding: 14px; }
.receipt-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.receipt-statement { font-size: 13px; line-height: 1.8; background: #fff; border: 1px solid var(--flow-border); border-radius: 8px; padding: 12px; }
.receipt-meta { display: grid; grid-template-columns: 130px 1fr; gap: 6px 12px; font-size: 12px; margin: 10px 0; }
.receipt-meta dt { color: #50665e; }
.receipt-meta dd { margin: 0; }
.errata-form-row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 10px; }
.errata-form-row label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #50665e; }
.errata-form-row input { padding: 8px 10px; border: 1px solid #9eafa4; border-radius: 6px; font: inherit; font-size: 13px; }
.section-edit-row { display: grid; grid-template-columns: 1.1fr 1.2fr 1.4fr 1.2fr auto; gap: 8px; margin-bottom: 8px; align-items: center; }
.assign-row { display: flex; gap: 8px; margin: 8px 0; }
.assign-row input { flex: 1; }
.archive-form { display: grid; grid-template-columns: 160px auto auto auto; gap: 10px; align-items: end; }
.archive-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #50665e; }
.archive-form input { padding: 8px 10px; border: 1px solid #9eafa4; border-radius: 6px; font: inherit; }
.check-box, .app-box, .archive-record-box { border-radius: 8px; padding: 12px; margin-top: 10px; font-size: 13px; }
.check-ok { background: #dcfce7; border: 1px solid #86efac; color: #166534; }
.check-warn { background: #fef3c7; border: 1px solid #fcd34d; color: #92400e; }
.app-box { background: #eff6ff; border: 1px solid #bfdbfe; }
.archive-record-box { background: #f0f7f2; border: 1px solid #86b89c; }
.json-block { background: #1e293b; color: #e2e8f0; border-radius: 8px; padding: 12px; font-size: 12px; max-height: 46vh; overflow: auto; white-space: pre-wrap; word-break: break-all; }
.modal-wide { width: min(860px, 100%); }
@media (max-width: 720px) {
  .errata-form-row { grid-template-columns: 1fr; }
  .section-edit-row { grid-template-columns: 1fr; }
  .archive-form { grid-template-columns: 1fr; }
  .receipt-meta { grid-template-columns: 1fr; }
}
</style>
