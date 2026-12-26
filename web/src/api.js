export async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    const error = new Error(data?.error?.message || data?.detail?.[0]?.msg || '请求失败（HTTP ' + response.status + '）')
    error.status = response.status
    throw error
  }
  return data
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
  return task.type === 'draft_review' ? { draft: target } : { batch: target }
}
