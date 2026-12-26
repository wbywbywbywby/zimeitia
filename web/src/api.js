export const storage = 'studio:' + (import.meta.env.VITE_API_ORIGIN || 'http://127.0.0.1:8000')
const credentialsKey = storage + ':credentials'

export function getCredentials() {
  return JSON.parse(sessionStorage.getItem(credentialsKey) || '{}')
}

export function setCredentials(operatorId, apiKey) {
  if (operatorId || apiKey) sessionStorage.setItem(credentialsKey, JSON.stringify({ operatorId, apiKey }))
  else sessionStorage.removeItem(credentialsKey)
}

async function request(path, body, signal) {
  const { operatorId, apiKey } = getCredentials()
  const headers = {}
  if (operatorId) headers['X-Operator-Id'] = operatorId
  if (apiKey) headers['X-API-Key'] = apiKey
  const options = { headers, signal, cache: 'no-store' }
  if (body !== undefined) {
    options.method = 'POST'
    headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(body)
  }
  const response = await fetch(path, options)
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const detail = data?.detail?.[0]
    let message = data?.error?.message || detail?.msg?.replace(/^Value error, /, '') || '请求失败（HTTP ' + response.status + '）'
    if (response.status === 401) message = '凭据无效或未填写'
    if (response.status === 403 && body?.action === 'supplement' && body.sources?.some(item => item.source.verified)) {
      message = '核验资料需要 veterinary 或 admin 权限'
    }
    const error = new Error(message)
    error.status = response.status
    const location = detail?.loc || []
    const index = location.indexOf('references')
    if (index >= 0) {
      error.referenceIndex = location[index + 1]
      error.field = location[index + 2]
    } else if (body?.brief && data?.error?.details?.source_index !== undefined) {
      error.referenceIndex = data.error.details.source_index
      error.field = 'verified'
    }
    throw error
  }
  return response
}

export async function api(path, body) {
  const response = await request(path, body)
  return response.json()
}

export async function fetchAsset(id, signal) {
  const response = await request('/api/v1/assets/' + encodeURIComponent(id) + '/download', undefined, signal)
  return { blob: await response.blob(), disposition: response.headers.get('Content-Disposition') }
}

function filename(disposition, fallback) {
  const encoded = disposition?.match(/filename\*\s*=\s*UTF-8'[^']*'([^;]+)/i)
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1].trim())
    } catch {
      // 继续尝试普通 filename。
    }
  }
  const plain = disposition?.match(/filename\s*=\s*(?:"([^"]+)"|([^;]+))/i)
  return plain?.[1] || plain?.[2]?.trim() || fallback
}

export async function downloadZip(id, channel) {
  const { blob, disposition } = await fetchAsset(id)
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename(disposition, channels[channel] + '-素材包.zip')
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const projects = '/api/v1/projects'
export const channels = { xhs: '小红书', wechat: '微信公众号' }

const stages = {
  created: [1, '等待生成选题'],
  propose_topics: [1, '生成选题中'],
  topic_selection: [1, '待选题'],
  resume_topic_selection: [1, '处理选题'],
  prepare_sources: [2, '整理参考资料'],
  write_draft: [2, '撰写初稿'],
  revise_draft: [2, '改写稿件'],
  update_sources: [2, '更新资料'],
  verify_draft: [2, '核查稿件'],
  draft_review: [2, '待审稿'],
  resume_draft_review: [2, '处理审稿决定'],
  approve_version: [3, '确认稿件版本'],
  build_xhs: [3, '制作小红书卡片'],
  build_wechat: [3, '排版公众号文章'],
  collect_outputs: [3, '检查成品'],
  generation_retry: [3, '待重试'],
  resume_generation_retry: [3, '准备重试'],
  repair_outputs: [3, '重试失败项'],
  prepare_preview: [3, '准备预览'],
  release_preview: [3, '待确认'],
  resume_release_preview: [4, '登记发布计划'],
  register_publications: [4, '登记发布计划'],
  reopen_preview: [3, '重新准备预览'],
  publications_registered: [4, '导出与发布']
}

export function progress(project) {
  if (project.status === 'failed') return [stages[project.current_stage]?.[0] ?? 1, '任务失败']
  if (project.status === 'published') return [4, '已发布']
  if (project.status === 'publishing') return [4, '发布中']
  if (project.status === 'awaiting_export') return [4, '待导出']
  return stages[project.current_stage] || [1, '处理中']
}

export async function loadTask(project) {
  const base = projects + '/' + project.id
  const task = project.pending_action
  if (project.current_stage === 'publications_registered') {
    const { items } = await api(base + '/publications')
    return { publications: items.filter(item => item.release_id === project.latest_release.id) }
  }
  if (!task) return {}
  if (task.type === 'release_preview') {
    return { preview: await api('/api/v1/releases/' + task.target_id + '/preview') }
  }
  const endpoint = { topic_selection: 'topics', draft_review: 'manuscripts', generation_retry: 'outputs' }[task.type]
  if (!endpoint) throw new Error('未知待办类型')
  const { items } = await api(base + '/' + endpoint)
  if (task.type === 'generation_retry') {
    const products = items.filter(item => item.source_version_id === task.target_id)
    const latest = channel => products.filter(item => item.channel === channel).sort((a,b) => b.version_no - a.version_no)[0]
    return { xhs: latest('xhs'), wechat: latest('wechat') }
  }
  const target = items.find(item => item.id === task.target_id)
  if (!target) throw new Error('待办已更新，请刷新项目')
  return task.type === 'draft_review' ? { draft: target, versions: items } : { batch: target }
}
