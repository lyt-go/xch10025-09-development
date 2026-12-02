/** 结题签收与勘误补验流程的前端接口封装。 */
import { request } from './client'

export type FlowDict = Record<string, any>

async function call<T = FlowDict>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const data = (await response.json().catch(() => ({}))) as FlowDict
  if (!response.ok) {
    const detail = data?.detail
    throw new Error(typeof detail === 'string' ? detail : `接口返回 ${response.status}，操作未完成`)
  }
  return data as T
}

function post(path: string, body?: unknown): Promise<FlowDict> {
  return call(path, { method: 'POST', body: JSON.stringify(body ?? {}) })
}

export const completionApi = {
  overview: () => call<FlowDict>('/api/completion/overview'),
  state: () => call<FlowDict>('/api/completion/state'),
  blockPush: (reason = '工作台断线，拦截签收确认') =>
    post('/api/completion/sync/block', { reason }),
  restorePush: () => post('/api/completion/sync/restore'),
  setQueryAvailable: (available: boolean) =>
    post('/api/completion/sync/query-availability', { available }),

  listCases: () => call<{ items: FlowDict[]; total: number }>('/api/completion/cases'),
  createCase: (body: FlowDict) => post('/api/completion/cases', body),
  caseDetail: (caseNo: string) =>
    call<FlowDict>(`/api/completion/cases/${encodeURIComponent(caseNo)}`),
  partnerSign: (caseNo: string, body: FlowDict) =>
    post(`/api/completion/cases/${encodeURIComponent(caseNo)}/sign`, body),
  archiveCheck: (caseNo: string) =>
    call<FlowDict>(`/api/completion/cases/${encodeURIComponent(caseNo)}/archive-check`),
  archive: (caseNo: string, body: FlowDict = {}) =>
    post(`/api/completion/cases/${encodeURIComponent(caseNo)}/archive`, body),
  resume: (caseNo: string, body: FlowDict = {}) =>
    post(`/api/completion/cases/${encodeURIComponent(caseNo)}/archive/resume`, body),
  partnerPending: (partner?: string) =>
    call<{
      items: FlowDict[]
      total: number
      pending_sign_total?: number
      pending_errata_total?: number
    }>(
      `/api/completion/partner/pending${partner ? `?partner=${encodeURIComponent(partner)}` : ''}`,
    ),

  listLedger: (caseNo?: string) =>
    call<{ items: FlowDict[]; total: number }>(
      `/api/completion/ledger${caseNo ? `?case_no=${encodeURIComponent(caseNo)}` : ''}`,
    ),
  registerDispatch: (body: FlowDict) => post('/api/completion/ledger', body),
  receiveLedger: (ledgerId: string) =>
    post(`/api/completion/ledger/${encodeURIComponent(ledgerId)}/receive`),
  signLedger: (ledgerId: string, body: FlowDict = {}) =>
    post(`/api/completion/ledger/${encodeURIComponent(ledgerId)}/sign`, body),

  listVersions: (outputId: number | string) =>
    call<{ items: FlowDict[]; total: number }>(`/api/completion/outputs/${outputId}/versions`),
  getVersion: (versionUid: string) =>
    call<FlowDict>(`/api/completion/versions/${encodeURIComponent(versionUid)}`),
  traceReceipt: (receiptId: string) =>
    call<FlowDict>(`/api/completion/receipts/${encodeURIComponent(receiptId)}/trace`),

  listErrata: (caseNo?: string) =>
    call<{ items: FlowDict[]; total: number }>(
      `/api/completion/errata${caseNo ? `?case_no=${encodeURIComponent(caseNo)}` : ''}`,
    ),
  issueErrata: (body: FlowDict) => post('/api/completion/errata', body),
  assignErrata: (errataId: string, assignee: string) =>
    post(`/api/completion/errata/${encodeURIComponent(errataId)}/assign`, { assignee }),
  verifyErrata: (errataId: string, body: FlowDict) =>
    post(`/api/completion/errata/${encodeURIComponent(errataId)}/verify`, body),
  registerErrataResult: (errataId: string, body: FlowDict) =>
    post(`/api/completion/errata/${encodeURIComponent(errataId)}/register-result`, body),

  listApplications: () => call<{ items: FlowDict[]; total: number }>('/api/completion/archive-applications'),
  demoSeed: () => post('/api/completion/demo/seed'),

  projectCase: (projectId: number | string) =>
    call<FlowDict>(`/api/cooperation_project/${projectId}/completion-case`),
  projectArchive: (projectId: number | string, body: FlowDict = {}) =>
    post(`/api/cooperation_project/${projectId}/completion-archive`, body),
}
