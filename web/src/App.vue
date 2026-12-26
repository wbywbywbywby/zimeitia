<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { PawPrint, Plus, Folder, FilePenLine, ListChecks, BookOpenCheck, Images, Package, Check, ArrowRight, RefreshCw, LoaderCircle, CircleAlert, Sparkles, PanelLeft, ChevronRight } from '@lucide/vue'
import { api, loadTask, progress, projects, channels } from './api'
import Brief from './Brief.vue'
import Review from './Review.vue'
import Preview from './Preview.vue'

const steps = [
  ['创作要求', FilePenLine], ['选题', ListChecks], ['审稿', BookOpenCheck],
  ['成品预览', Images], ['导出与发布', Package]
]
const statusText = {
  pending_export: '待导出', awaiting_backfill: '已导出', succeeded: '已完成',
  processing: '处理中', failed: '失败', queued: '等待发布'
}
const storage = 'studio:' + (import.meta.env.VITE_API_ORIGIN || 'http://127.0.0.1:8000')
const list = ref(JSON.parse(localStorage.getItem(storage + ':projects') || '[]'))
const active = ref(localStorage.getItem(storage + ':active') || '')
const health = ref(null)
const project = ref(null)
const content = ref({})
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const collapsed = ref(false)
const task = computed(() => project.value?.pending_action)
const stage = computed(() => {
  if (project.value) return progress(project.value)
  if (!active.value) return [0, '新建项目']
  const entry = list.value.find(item => item.id === active.value)
  return [entry?.step ?? 1, entry?.status || '读取项目中']
})
const title = computed(() => list.value.find(item => item.id === active.value)?.title || '新建项目')
const failedPages = computed(() => content.value.xhs?.error?.failed_pages || task.value?.payload?.xhs_failed_pages || [])
let timer
let backgroundTimer
let request = 0

watch(list, () => localStorage.setItem(storage + ':projects', JSON.stringify(list.value)), { deep: true })

function remember(p) {
  const entry = list.value.find(item => item.id === p.id)
  if (!entry) return
  entry.title = p.latest_manuscript?.title || p.brief.requirements
  const [step, status] = progress(p)
  entry.step = step
  entry.status = status
  entry.failed = p.status === 'failed' || p.current_stage === 'generation_retry'
  entry.running = ['queued', 'running', 'publishing'].includes(p.status)
  if (p.status === 'awaiting_export' && p.id === active.value &&
      content.value.publications?.length && content.value.publications.every(pub => pub.export_asset_id)) {
    entry.status = '已导出'
  }
}

async function refresh() {
  clearTimeout(timer)
  const current = ++request
  const id = active.value
  if (!id) return
  loading.value = !project.value
  let found = false
  try {
    const p = await api(projects + '/' + id)
    found = true
    if (current !== request) return
    const changed = p.pending_action?.id !== task.value?.id || p.current_stage !== project.value?.current_stage
    const publishing = p.current_stage === 'publications_registered'
    if (changed || publishing) {
      const details = await loadTask(p)
      if (current !== request) return
      content.value = details
    }
    project.value = p
    remember(p)
    if (!p.pending_action && p.status !== 'failed' && (!publishing || content.value.publications.some(pub => ['queued','processing'].includes(pub.status)))) {
      timer = setTimeout(refresh, 1100)
    }
  } catch (err) {
    if (current !== request) return
    if (err.status === 404 && !found) {
      list.value = list.value.filter(item => item.id !== id)
      openProject(list.value[0]?.id || '')
      error.value = '原项目已失效。模拟服务重启后会清空项目。'
    } else {
      error.value = err.message
    }
  } finally {
    if (current === request) loading.value = false
  }
}

function openProject(id, name) {
  if (busy.value) return
  const entry = list.value.find(item => item.id === id) || { id, title: name, status: '准备中', running: true }
  if (id) list.value = [entry, ...list.value.filter(item => item.id !== id)]
  active.value = id
  localStorage.setItem(storage + ':active', id)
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
  try {
    await action()
  } catch (err) {
    error.value = err.message
    window.scrollTo(0, 0)
  } finally {
    busy.value = false
  }
}

async function create(body) {
  let result
  await run(async () => { result = await api(projects, body) })
  if (result) openProject(result.project_id, body.brief.requirements)
}

function decide(endpoint, body) {
  run(async () => {
    await api(projects + '/' + active.value + '/' + endpoint + '/' + task.value.id + '/decision', body)
    const entry = list.value.find(item => item.id === active.value)
    if (body.action === 'approve') entry.step = 3
    if (endpoint === 'releases') entry.step = 4
    project.value = null
    content.value = {}
    window.scrollTo(0, 0)
    await refresh()
  })
}

function choose(topic) {
  decide('topics', { action: topic ? 'select' : 'regenerate', batch_id: content.value.batch.id, topic_id: topic?.id })
}

function exportZip(pub) {
  run(async () => {
    const result = await api('/api/v1/publications/' + pub.id + '/export', {})
    pub.export_asset_id = result.asset.id
    pub.status = result.status
    remember(project.value)
  })
}

async function refreshSidebar(all = false) {
  for (const entry of [...list.value]) {
    if (entry.id === active.value || (!all && !entry.running)) continue
    try {
      const p = await api(projects + '/' + entry.id)
      if (entry.id !== active.value && !(p.status === 'awaiting_export' && entry.status === '已导出')) remember(p)
    } catch (err) {
      if (err.status === 404 && entry.id !== active.value) list.value = list.value.filter(item => item.id !== entry.id)
    }
  }
}

async function connect() {
  try {
    health.value = await api('/health')
    await refreshSidebar(true)
  } catch {
    health.value = null
  }
}

onMounted(() => {
  connect()
  refresh()
  backgroundTimer = setInterval(() => refreshSidebar(), 4000)
})
onUnmounted(() => {
  clearTimeout(timer)
  clearInterval(backgroundTimer)
  request++
})
</script>

<template>
  <div class="layout" :class="{ collapsed }">
    <aside>
      <div class="brand"><span><PawPrint :size="22" /></span>宠物创作工作台</div>
      <button id="new-btn" class="primary" :disabled="busy" @click="openProject('')"><Plus />新建项目</button>
      <div class="list-heading">最近项目</div>
      <div class="project-list">
        <button v-for="item in list" :key="item.id" class="project" :class="{ selected: item.id === active }"
                :disabled="busy" @click="openProject(item.id)">
          <Folder /><span><strong>{{ item.title }}</strong><small :class="{ warn: item.failed }">{{ item.status }}</small></span>
        </button>
        <p v-if="!list.length" class="empty muted">新建的项目会显示在这里</p>
      </div>
      <div class="connection">
        <div class="row"><i :class="{ online: health }"></i>{{ health?.database === 'mock' ? '本地模拟服务' : health ? '服务已连接' : '服务未连接' }}</div>
        <small v-if="health?.database === 'mock'">{{ health.llm === 'local' ? '离线写稿' : health.llm }} · {{ health.image_model === 'local' || !health.image_model ? '模板配图' : health.image_model }}</small>
        <small v-if="health?.database === 'mock'">重启模拟服务会清空项目</small>
        <button v-if="!health" class="ghost" @click="connect(); refresh()">重新连接</button>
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
          <div v-for="([label, icon], index) in steps" :key="label" :class="{ current: stage[0] === index, done: stage[0] > index }">
            <span><Check v-if="stage[0] > index" /><component :is="icon" v-else /></span>{{ label }}
          </div>
        </nav>
        <div v-if="error" class="notice warn" role="alert"><CircleAlert />{{ error }}</div>
        <Brief v-if="!active" :busy="busy" :mock="health?.database === 'mock'" @create="create" @error="error = $event" />
        <div v-else-if="loading" class="panel waiting"><LoaderCircle class="spin" />读取项目中</div>
        <div v-else-if="!project" class="panel waiting"><button @click="refresh">重新加载</button></div>
        <div v-else-if="project.status === 'failed'" class="panel"><h2>任务失败</h2><p class="warn">{{ project.last_error }}</p></div>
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
        <Review v-else-if="content.draft" :key="task.id" :draft="content.draft" :project="project" :busy="busy"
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
                 :mock="health?.database === 'mock'" @decision="decide('releases', $event)" @error="error = $event" />
        <section v-else-if="content.publications" class="panel">
          <h2>{{ content.publications[0]?.mode === 'manual' ? '导出素材包' : health?.database === 'mock' ? '模拟发布结果' : '发布结果' }}</h2>
          <article v-for="pub in content.publications" :key="pub.id" class="topic">
            <div><h3>{{ channels[pub.channel] }}</h3><p class="muted">{{ statusText[pub.status] || pub.status }} {{ pub.error?.message }}</p></div>
            <a v-if="pub.export_asset_id" class="button primary" :href="'/api/v1/assets/' + pub.export_asset_id + '/download'" download>下载 ZIP</a>
            <button v-else-if="pub.mode === 'manual'" class="primary" :data-export="pub.id" :disabled="busy" @click="exportZip(pub)">生成 ZIP</button>
          </article>
        </section>
        <section v-else class="panel waiting" role="status">
          <LoaderCircle class="spin" /><h2>{{ stage[1] }}…</h2>
          <p class="muted">可切换项目，进度会自动更新</p>
        </section>
      </div>
    </main>
  </div>
</template>
