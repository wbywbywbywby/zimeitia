<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { PawPrint, Plus, Folder, FilePenLine, ListChecks, BookOpenCheck, Images, Package, Check, ArrowRight, RefreshCw, LoaderCircle, CircleAlert, PanelLeft, ChevronRight } from '@lucide/vue'
import { api, loadTask, nodeLabel, progress, projects, storage, downloadZip } from './api'
import Credentials from './Credentials.vue'
import Brief from './Brief.vue'
import Review from './Review.vue'
import Preview from './Preview.vue'
import Publications from './Publications.vue'

const steps = [
  ['创作要求', FilePenLine, 'brief'], ['选题', ListChecks, 'topics'], ['审稿', BookOpenCheck, 'draft'],
  ['成品预览', Images, 'preview'], ['导出与发布', Package, 'publications']
]
const list = ref([])
const brands = ref(null)
const briefForm = ref(null)
const projectId = ref('')
const active = ref(localStorage.getItem(storage + ':active') || '')
const authorized = ref(false)
const listLoading = ref(false)
const listError = ref('')
const health = ref(null)
const project = ref(null)
// 生成中 JSON 还不完整，只提取已经收到的文案。
const previewText = computed(() => {
  const text = project.value?.stream_text || ''
  const fields = text.matchAll(/"(?:title|angle|reason|body|text|caption|visual_brief|source_excerpt)"\s*:\s*"((?:\\.|[^"\\])*)/g)
  return Array.from(fields, match => match[1].replace(/\\n/g, '\n').replace(/\\"/g, '"')).join('\n').trim()
})
const content = ref({})
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const collapsed = ref(false)
const narrowScreen = window.matchMedia('(max-width: 600px)')
function fitComparison() {
  if (content.value.versions?.length > 1) collapsed.value = narrowScreen.matches
}
watch(() => content.value.versions?.length > 1, fitComparison)
const task = computed(() => project.value?.pending_action)
const canRollback = computed(() => !busy.value && !loading.value &&
  ['awaiting_decision', 'awaiting_export', 'failed'].includes(project.value?.status))
const summary = computed(() => list.value.find(item => item.id === active.value))
const stage = computed(() => {
  if (!active.value) return [0, '新建项目']
  const current = project.value || summary.value
  return current ? progress(current) : [1, '读取项目中']
})
const title = computed(() => project.value?.latest_manuscript?.title || summary.value?.title ||
  project.value?.brief.requirements || (active.value ? '打开项目' : '新建项目'))
const failedPages = computed(() => content.value.xhs?.error?.failed_pages || task.value?.payload?.xhs_failed_pages || [])
let timer
let backgroundTimer
let request = 0
let listRequest = 0
let session = 0

async function refreshSidebar() {
  const current = ++listRequest
  listLoading.value = true
  try {
    const { items } = await api(projects)
    if (current !== listRequest) return
    list.value = items
    listError.value = ''
    authorized.value = true
  } catch (err) {
    if (current !== listRequest) return
    listError.value = err.message
    if (err.status === 401) {
      authorized.value = false
      list.value = []
      brands.value = null
      project.value = null
      content.value = {}
      clearTimeout(timer)
      request++
      loading.value = false
    }
  } finally {
    if (current === listRequest) listLoading.value = false
  }
}

async function refresh() {
  clearTimeout(timer)
  const current = ++request
  const id = active.value
  if (!id || !authorized.value) return
  loading.value = !project.value
  let found = false
  try {
    const p = await api(projects + '/' + encodeURIComponent(id))
    found = true
    if (current !== request) return
    const changed = p.thread_id !== project.value?.thread_id ||
      p.pending_action?.id !== task.value?.id || p.current_stage !== project.value?.current_stage
    const publishing = p.current_stage === 'publications_registered'
    if (changed || publishing) {
      const details = await loadTask(p)
      if (current !== request) return
      content.value = details
    }
    project.value = p
    if (changed) refreshSidebar()
    if (!p.pending_action && !['failed', 'editing'].includes(p.status) && (!publishing || content.value.publications.some(pub => ['queued','processing'].includes(pub.status)))) {
      timer = setTimeout(refresh, p.stream_text ? 450 : 1100)
    }
  } catch (err) {
    if (current !== request) return
    if (err.status === 404 && !found) {
      active.value = ''
      localStorage.removeItem(storage + ':active')
      project.value = null
      content.value = {}
      refreshSidebar()
      error.value = '项目不存在，已移除本机失效记录。'
    } else {
      error.value = err.message
    }
  } finally {
    if (current === request) loading.value = false
  }
}

function openProject(id) {
  if (busy.value) return
  active.value = id
  if (id) localStorage.setItem(storage + ':active', id)
  else localStorage.removeItem(storage + ':active')
  projectId.value = ''
  error.value = ''
  project.value = null
  content.value = {}
  loading.value = false
  refresh()
  window.scrollTo(0, 0)
}

async function run(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  let failure
  try {
    return await action()
  } catch (err) {
    failure = err
  } finally {
    busy.value = false
  }
  if (Number.isInteger(failure.referenceIndex) && briefForm.value) {
    briefForm.value.showReferenceError(failure.referenceIndex, failure.field, failure.message)
  } else {
    error.value = failure.message
    window.scrollTo(0, 0)
  }
}

async function create(body) {
  if (project.value?.status === 'editing') {
    return run(async () => {
      await api(projects + '/' + active.value + '/brief', { thread_id: project.value.thread_id, brief: body.brief })
      await refresh()
    })
  }
  const result = await run(() => api(projects, body))
  if (result) {
    localStorage.setItem(storage + ':brand', result.brand_id)
    openProject(result.project_id)
    refreshSidebar()
    if (!body.brand_id) refreshBrands()
  }
}

function rollback(label, target) {
  if (!window.confirm(`回到「${label}」？该阶段之后的数据会清除，旧待办会失效。`)) return
  run(async () => {
    await api(projects + '/' + active.value + '/rollback', {
      stage: target, thread_id: project.value.thread_id
    })
    project.value = null
    content.value = {}
    await refresh()
  })
}

function decide(endpoint, body) {
  run(async () => {
    await api(projects + '/' + active.value + '/' + endpoint + '/' + task.value.id + '/decision', body)
    project.value = null
    content.value = {}
    window.scrollTo(0, 0)
    await refresh()
  })
}

function choose(topic) {
  decide('topics', { action: topic ? 'select' : 'regenerate', batch_id: content.value.batch.id, topic_id: topic?.id })
}

function publicationAction(pub, action, body) {
  run(async () => {
    await api('/api/v1/publications/' + pub.id + '/' + action, body || {})
    await refresh()
  })
}

function replan(reason) {
  run(async () => {
    await api('/api/v1/projects/' + active.value + '/releases/' + project.value.latest_release.id + '/replan', { reason })
    project.value = null
    content.value = {}
    await refresh()
  })
}

async function refreshBrands() {
  const current = session
  try {
    const { items } = await api('/api/v1/brands')
    if (current === session) brands.value = items
  } catch (err) {
    if (current === session) error.value = err.message
  }
}

async function refreshList() {
  if (!authorized.value) return connect()
  await refreshSidebar()
  if (authorized.value) refresh()
}

async function connect() {
  const current = ++session
  clearTimeout(timer)
  request++
  authorized.value = false
  project.value = null
  content.value = {}
  list.value = []
  brands.value = null
  listError.value = ''
  error.value = ''
  api('/health').then(data => { health.value = data }).catch(() => { health.value = null })
  await refreshSidebar()
  if (current !== session || !authorized.value) return
  refreshBrands()
  refresh()
}

onMounted(() => {
  narrowScreen.addEventListener('change', fitComparison)
  localStorage.removeItem(storage + ':projects')
  connect()
  backgroundTimer = setInterval(() => {
    if (!listLoading.value && list.value.some(item => ['queued', 'running', 'publishing'].includes(item.status))) {
      refreshSidebar()
    }
  }, 4000)
})
onUnmounted(() => {
  narrowScreen.removeEventListener('change', fitComparison)
  clearTimeout(timer)
  clearInterval(backgroundTimer)
  request++
  listRequest++
  session++
})
</script>

<template>
  <div class="layout" :class="{ collapsed }">
    <aside>
      <div class="brand"><span><PawPrint :size="22" /></span>宠物创作工作台</div>
      <button id="new-btn" class="primary" :disabled="busy" @click="openProject('')"><Plus />新建项目</button>
      <form class="open-project" @submit.prevent="openProject(projectId)">
        <input id="project-id" v-model.trim="projectId" aria-label="项目 ID" placeholder="粘贴项目 ID" required pattern="[A-Za-z0-9_\-]+">
        <button id="open-project" :disabled="busy || !authorized">打开</button>
      </form>
      <div class="list-heading row between">
        最近项目
        <button id="refresh-projects" aria-label="刷新项目列表" title="刷新项目列表" class="ghost" :disabled="listLoading || busy" @click="refreshList"><RefreshCw /></button>
      </div>
      <div class="project-list">
        <button v-for="item in list" :key="item.id" class="project" :class="{ selected: item.id === active }"
                :disabled="busy" @click="openProject(item.id)">
          <Folder /><span><strong>{{ item.title }}</strong><small>{{ item.brand_name }} · {{ progress(item)[1] }}</small></span>
        </button>
        <p v-if="!list.length && !listError && !listLoading" class="empty muted">暂无项目，点击「新建项目」开始创作</p>
      </div>
      <Credentials :busy="busy" @change="connect" />
      <div class="connection">
        <div class="row"><i :class="{ online: health }"></i>{{ health ? '服务已连接' : '服务未连接' }}</div>
        <button v-if="!health" class="ghost" @click="connect">重新连接</button>
      </div>
    </aside>
    <main>
      <header>
        <button class="ghost" aria-label="切换侧栏" @click="collapsed = !collapsed"><PanelLeft /></button>
        <span class="muted">工作台</span><ChevronRight :size="15" class="muted" />
        <strong>{{ title }}</strong>
        <button v-if="active" class="ghost refresh" :disabled="busy || loading" @click="refresh"><RefreshCw />刷新</button>
      </header>
      <div class="workspace">
        <nav aria-label="创作进度">
          <div v-for="([label, icon, target], index) in steps" :key="label" :class="{ current: stage[0] === index, done: stage[0] > index }">
            <button :disabled="!canRollback || !project?.rollback_stages?.includes(target)"
                    :aria-current="stage[0] === index ? 'step' : undefined" :title="'回到' + label"
                    @click="rollback(label, target)">
              <span><Check v-if="stage[0] > index" /><component :is="icon" v-else /></span>{{ label }}
            </button>
          </div>
        </nav>
        <details v-if="project" :key="project.id" class="node-stats">
          <summary>节点耗时与 Token 用量</summary>
          <table v-if="project.node_stats?.length">
            <thead><tr><th>节点</th><th>耗时</th><th>Token</th></tr></thead>
            <tbody>
              <tr v-for="(run, index) in project.node_stats" :key="index">
                <td>{{ nodeLabel(run.node) }} <small>{{ run.node }}</small></td>
                <td>{{ run.duration_ms }} ms</td>
                <td v-if="run.incomplete && !run.tokens">未上报</td>
                <td v-else>{{ run.incomplete ? '≥ ' : '' }}{{ run.tokens.toLocaleString() }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else class="muted">暂无节点执行记录</p>
        </details>
        <div v-if="listError || error" class="notice warn" role="alert"><CircleAlert />{{ listError || error }}</div>
        <section v-if="!authorized" class="panel waiting">
          <p v-if="listError">请检查侧边栏的访问凭据，或刷新项目列表。</p>
          <LoaderCircle v-else class="spin" />
        </section>
        <Brief v-else-if="brands && (!active || project?.status === 'editing')" ref="briefForm"
               :project="project" :brands="brands" :busy="busy" @create="create" @error="error = $event" />
        <div v-else-if="!active" class="panel waiting"><button @click="refreshBrands">重新加载品牌</button></div>
        <div v-else-if="loading" class="panel waiting"><LoaderCircle class="spin" />读取项目中</div>
        <div v-else-if="!project" class="panel waiting"><button @click="refresh">重新加载</button></div>
        <div v-else-if="project.status === 'failed'" class="panel">
          <h2>任务失败</h2><p class="warn">{{ project.last_error }}</p>
          <div class="actions">
            <button :disabled="busy || loading" @click="refresh">刷新状态</button>
            <button @click="collapsed = false">返回项目列表</button>
            <button class="primary" @click="openProject('')">新建项目</button>
          </div>
        </div>
        <section v-else-if="content.batch" class="panel">
          <div class="row between">
            <h2>选择一个选题</h2>
            <button id="regen-btn" :disabled="busy" @click="choose()"><RefreshCw />换一批</button>
          </div>
          <article v-for="topic in content.batch.topics" :key="topic.id" class="topic">
            <div>
              <h3>{{ topic.title }}</h3>
              <p>{{ topic.angle }}</p><p class="muted">{{ topic.reason }}</p>
            </div>
            <button :data-topic="topic.id" :disabled="busy" @click="choose(topic)">选用此题<ArrowRight /></button>
          </article>
        </section>
        <Review v-else-if="content.draft" :key="task.id" :draft="content.draft" :versions="content.versions" :project="project" :busy="busy"
                @decision="decide('drafts', $event)" @error="error = $event" />
        <section v-else-if="task?.type === 'generation_retry'" class="panel">
          <h2>部分成品制作失败</h2>
          <div v-for="page in failedPages" :key="page" class="notice warn">
            <CircleAlert />小红书第 {{ page }} 页 · {{ content.xhs?.error?.reasons?.[page] || '生成失败' }}
          </div>
          <div v-if="!failedPages.length && task.payload?.xhs_ready === false" class="notice warn">
            <CircleAlert />小红书制作失败 {{ content.xhs?.error?.message }}
          </div>
          <div v-if="content.wechat?.status === 'failed' || task.payload?.wechat_ready === false" class="notice warn">
            <CircleAlert />公众号制作失败 {{ content.wechat?.error?.message }}
          </div>
          <p class="muted">已成功的页面和成品会保留。</p>
          <button id="retry-btn" class="primary" :disabled="busy" @click="decide('retries', { action: 'retry', approved_version_id: task.target_id })">
            <RefreshCw />{{ failedPages.length === 1 && task.payload?.wechat_ready ? '重试第 ' + failedPages[0] + ' 页' : '重试全部失败项' }}
          </button>
        </section>
        <Preview v-else-if="content.preview" :key="task.id" :preview="content.preview" :project-id="active" :busy="busy"
                 @decision="decide('releases', $event)" @error="error = $event" />
        <Publications v-else-if="content.publications" :items="content.publications" :busy="busy"
                      @action="publicationAction"
                      @download="pub => run(() => downloadZip(pub.export_asset_id, pub.channel))"
                      @replan="replan" />
        <section v-else class="panel waiting" role="status">
          <LoaderCircle class="spin" /><h2>{{ stage[1] }}…</h2>
          <div v-if="previewText" class="stream-preview" aria-live="off">
            <div>{{ previewText }}</div>
          </div>
          <p class="muted">可切换项目，进度会自动更新</p>
        </section>
      </div>
    </main>
  </div>
</template>
