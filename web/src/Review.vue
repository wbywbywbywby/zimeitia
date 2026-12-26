<script setup>
import { computed, reactive, ref, watch } from 'vue'

const props = defineProps({
  draft: { type: Object, required: true },
  versions: { type: Array, required: true },
  project: { type: Object, required: true },
  busy: Boolean,
})
const emit = defineEmits(['decision', 'error'])
const versionId = ref(props.draft.id)
const history = computed(() => versionId.value === props.draft.id
  ? null : props.versions.find(item => item.id === versionId.value))
const storageKey = 'workbench:review:' + props.draft.id
const editor = reactive({ title: props.draft.title, body: props.draft.body, feedback: '' })
const saved = ref(false)

try {
  const previous = JSON.parse(sessionStorage.getItem(storageKey) || localStorage.getItem(storageKey))
  if (previous && Object.keys(editor).every(key => typeof previous[key] === 'string')) {
    Object.assign(editor, previous)
    sessionStorage.setItem(storageKey, JSON.stringify(editor))
    localStorage.removeItem(storageKey)
    saved.value = true
  }
} catch {
  emit('error', '无法读取本地草稿，请检查浏览器存储权限。')
}

const titleChanged = computed(() => editor.title !== props.draft.title)
const bodyChanged = computed(() => editor.body !== props.draft.body)
const edited = computed(() => titleChanged.value || bodyChanged.value)
const allowed = computed(() => props.project.pending_action?.allowed_actions ?? [])
const issues = computed(() => props.draft.check_result?.issues ?? [])
const passed = computed(() => props.draft.check_result?.passed === true)
const blockedIds = [...new Set(issues.value.map(issue => issue.claim_id).filter(Boolean))]

watch(editor, () => {
  try {
    saved.value = edited.value || Boolean(editor.feedback)
    if (saved.value) sessionStorage.setItem(storageKey, JSON.stringify(editor))
    else sessionStorage.removeItem(storageKey)
  } catch {
    saved.value = false
    emit('error', '本地保存失败，请检查浏览器存储空间。')
  }
}, { flush: 'sync' })

function restore() {
  editor.title = props.draft.title
  editor.body = props.draft.body
}

function submit(action, feedback = null, sources = []) {
  if (versionId.value !== props.draft.id || props.project.pending_action?.target_id !== props.draft.id) return
  if (props.busy || !allowed.value.includes(action)) return
  if (action === 'approve' && (edited.value || !passed.value)) return
  emit('decision', {
    action,
    draft_version_id: props.draft.id,
    source_set_id: props.draft.source_set_id,
    feedback,
    sources,
  })
}

function revise() {
  if (!editor.title.trim() || !editor.body.trim()) {
    emit('error', '请填写标题和正文。')
    return
  }
  const instructions = []
  if (titleChanged.value) instructions.push('请把标题和正文首行改为「' + editor.title.trim() + '」。')
  if (bodyChanged.value) instructions.push('请以这份手改稿为基础修订正文，保留我的修改。\n' + editor.body.trim())
  if (editor.feedback.trim()) instructions.push(editor.feedback.trim())
  if (!instructions.length) {
    emit('error', '请先修改稿件或填写修改意见。')
    return
  }
  submit('revise', instructions.join('\n\n'))
}

const evidence = reactive({
  title: '', url: '', type: 'veterinary_guideline', date: '',
  species: props.project.brief?.species ?? '', locator: '', excerpt: '', scope: '',
})
const selected = ref([...blockedIds])
function claimText(id) {
  return props.draft.claims?.find(claim => claim.id === id)?.text
}

function supplement() {
  const species = evidence.species.split(/[、,，/]/).map(item => item.trim()).filter(Boolean)
  if (!selected.value.length || !species.length) {
    emit('error', '请选择资料支持的主张并填写适用物种。')
    return
  }
  const source = {
    title: evidence.title, url: evidence.url || null, source_type: evidence.type,
    published_at: evidence.date, excerpt: evidence.excerpt, locator: evidence.locator,
    applicable_species: species, verified: true,
  }
  const sources = selected.value.map(claim_id => ({
    claim_id, source, locator: evidence.locator, scope: evidence.scope,
  }))
  submit('supplement', null, sources)
}
</script>

<template>
  <section class="panel review">
    <div class="row between">
      <div class="row">
        <h2>审稿</h2>
        <select v-if="versions.length > 1" id="version-select" v-model="versionId" aria-label="稿件版本" :disabled="busy">
          <option v-for="item in versions" :key="item.id" :value="item.id">
            第 {{ item.version_no }} 版 · {{ item.id === draft.id ? '当前待审' : '历史只读' }}
          </option>
        </select>
        <span v-else class="muted">第 {{ draft.version_no }} 版</span>
        <template v-if="!history">
          <span v-if="passed" class="ok">原稿核查通过</span>
          <span v-else class="warn">原稿核查未通过</span>
        </template>
      </div>
      <button v-if="history" class="ghost" @click="versionId = draft.id">返回当前待审版</button>
      <div v-else class="row">
        <span v-if="saved" class="muted" role="status">已保存到当前标签页</span>
        <button v-if="edited" class="ghost" :disabled="busy" @click="restore">恢复原稿</button>
      </div>
    </div>

    <article v-if="history" class="history">
      <h3 id="history-title">{{ history.title }}</h3>
      <p id="history-body">{{ history.body }}</p>
    </article>
    <template v-else>
    <div v-if="issues.length" class="issues">
      <div v-for="(issue, index) in issues" :key="index">
        <p v-if="claimText(issue.claim_id)">{{ claimText(issue.claim_id) }}</p>
        <p class="warn">{{ issue.message || issue.code }}</p>
      </div>
      <details v-if="allowed.includes('supplement') && blockedIds.length">
        <summary>补充兽医依据</summary>
        <form @submit.prevent="supplement">
          <h3>这份资料支持哪些主张？</h3>
          <label v-for="id in blockedIds" :key="id" class="check">
            <input v-model="selected" type="checkbox" :value="id" />
            {{ claimText(id) || id }}
          </label>
          <div class="grid">
            <label>资料标题<input v-model.trim="evidence.title" required /></label>
            <label>资料链接（选填）<input v-model.trim="evidence.url" type="url" /></label>
            <label>资料类型
              <select v-model="evidence.type">
                <option value="veterinary_guideline">兽医指南</option>
                <option value="veterinary_institution">兽医机构</option>
                <option value="peer_reviewed">同行评审</option>
              </select>
            </label>
            <label>发布或修订日期<input v-model="evidence.date" type="date" required /></label>
            <label>适用物种<input v-model.trim="evidence.species" required /></label>
            <label>原文位置<input v-model.trim="evidence.locator" placeholder="章节或页码" required /></label>
          </div>
          <label>原文摘录<textarea v-model.trim="evidence.excerpt" rows="3" required /></label>
          <label>适用范围<input v-model.trim="evidence.scope" required /></label>
          <label class="check"><input type="checkbox" required />我已核对原始资料</label>
          <button type="submit" :disabled="busy">提交依据，重新核查</button>
        </form>
      </details>
    </div>

    <div class="paper">
      <input id="draft-title" v-model="editor.title" aria-label="标题" placeholder="标题" :disabled="busy" />
      <textarea id="draft-body" v-model="editor.body" aria-label="正文" placeholder="正文" :disabled="busy" />
    </div>
    <label for="feedback">修改意见</label>
    <textarea id="feedback" v-model="editor.feedback" rows="2" :disabled="busy"
      placeholder="例如，补充出门前的准备清单" />
    <div class="row between actions">
      <p class="muted" aria-live="polite">
        {{ edited ? '手改内容会作为修改意见交给 AI。请核对新稿，重新核查通过后再批准。' : '可以直接编辑标题和正文，或填写意见让 AI 改稿。' }}
      </p>
      <div class="row">
        <button id="revise-btn" :class="{ primary: edited || !passed }"
          :disabled="busy || !allowed.includes('revise') || (!edited && !editor.feedback.trim())"
          @click="revise">AI 改稿</button>
        <button id="approve-btn" class="primary"
          :disabled="busy || edited || !passed || !allowed.includes('approve')"
          @click="submit('approve')">批准并制作成品</button>
      </div>
    </div>
    </template>
  </section>
</template>

<style scoped>
.review, form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.review .row {
  align-items: center;
  flex-wrap: wrap;
}
#version-select { width: auto; max-width: 100%; margin: 0 }
.history { border-top: 1px solid var(--line); padding-top: 20px; min-width: 0 }
.history h3 { font-size: 21px }
.history p { margin-top: 16px; white-space: pre-wrap; line-height: 1.9; overflow-wrap: anywhere }
.issues {
  display: grid;
  gap: 12px;
  padding: 16px;
  background: #fff9ef;
  border-radius: 10px;
  overflow-wrap: anywhere;
}
summary {
  color: var(--accent);
  cursor: pointer;
  font-weight: 600;
}
form {
  margin-top: 16px;
}
.check {
  display: flex;
  gap: 8px;
  align-items: start;
}
.check input {
  width: auto;
  accent-color: var(--accent);
}
.paper {
  border-block: 1px solid var(--line);
  padding: 18px 0;
}
.paper input, .paper textarea {
  border: 0;
  background: transparent;
  color: var(--ink);
  padding: 6px 0;
  box-shadow: none;
}
.paper input {
  font-size: 22px;
  font-weight: 650;
  margin-bottom: 12px;
}
.paper textarea {
  font-size: 16px;
  min-height: 300px;
  height: 48vh;
  line-height: 1.9;
  resize: vertical;
}
@supports (field-sizing: content) {
  .paper textarea {
    field-sizing: content;
    height: auto;
    max-height: 56vh;
  }
}
.paper :focus-visible {
  outline: 1px solid var(--accent);
  outline-offset: 5px;
}
#feedback {
  margin-top: -8px;
}
.actions p {
  flex: 1 1 240px;
  line-height: 1.6;
}
</style>
