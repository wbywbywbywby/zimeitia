<script setup>
import { computed, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, Download, Send, X } from '@lucide/vue'
import { api, projects, channels, fetchAsset } from './api'

const props = defineProps({ preview: Object, projectId: String, busy: Boolean, mock: Boolean })
const emit = defineEmits(['decision', 'error'])
const tab = ref('xhs')
const viewed = ref(false)
const page = ref(0)
const images = computed(() => [...props.preview.xhs.images].sort((a,b) => a.page_no - b.page_no))
const imageUrl = ref('')
watch(() => images.value[page.value].id, async (id, previous, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => {
    controller.abort()
    if (imageUrl.value) URL.revokeObjectURL(imageUrl.value)
    imageUrl.value = ''
  })
  try {
    const { blob } = await fetchAsset(id, controller.signal)
    if (!controller.signal.aborted) imageUrl.value = URL.createObjectURL(blob)
  } catch (error) {
    if (!controller.signal.aborted) emit('error', error.message)
  }
}, { immediate: true })
const dialog = ref(null)
const mode = ref('manual')
const selected = ref(Object.keys(channels))
const accounts = ref({ xhs: [], wechat: [] })
const accountIds = ref({})
const confirmed = ref(false)
const loading = ref(false)
const canSubmit = computed(() => selected.value.length > 0 && (mode.value === 'manual' ||
  (confirmed.value && selected.value.every(channel => accountIds.value[channel]))))

async function confirmRelease(action) {
  if (!viewed.value) {
    tab.value = 'wechat'
    viewed.value = true
    window.scrollTo(0, 0)
    return
  }
  mode.value = action
  confirmed.value = false
  if (action === 'auto') {
    loading.value = true
    try {
      const { items } = await api(projects + '/' + props.projectId + '/accounts')
      for (const channel of Object.keys(channels)) {
        const available = items.filter(item => item.channel === channel && item.authorized)
        accounts.value[channel] = available
        accountIds.value[channel] = available.length === 1 ? available[0].id : ''
      }
    } catch (error) {
      emit('error', error.message)
      return
    } finally {
      loading.value = false
    }
  }
  dialog.value?.showModal()
}

function submit() {
  if (!canSubmit.value || props.busy) return
  const auto = mode.value === 'auto'
  const account_ids = {}
  if (auto) {
    for (const channel of selected.value) account_ids[channel] = accountIds.value[channel]
  }
  dialog.value.close()
  emit('decision', {
    action: mode.value, release_id: props.preview.id, channels: selected.value,
    previewed: true, previewed_product_ids: [props.preview.xhs_product_id, props.preview.wechat_product_id],
    confirm: auto && confirmed.value, account_ids
  })
}
</script>

<template>
  <section class="panel">
    <div class="row between">
      <h2>成品预览</h2>
      <div class="row tabs">
        <button id="tab-xhs" :class="{ active: tab === 'xhs' }" @click="tab = 'xhs'">小红书</button>
        <button id="tab-wechat" :class="{ active: tab === 'wechat' }" @click="tab = 'wechat'; viewed = true">微信公众号</button>
      </div>
    </div>
    <div v-if="tab === 'xhs'" class="cards">
      <div class="viewer">
        <img v-if="imageUrl" :src="imageUrl" :alt="'小红书卡片第 ' + (page + 1) + ' 页'">
        <div class="row">
          <button aria-label="上一页" :disabled="page === 0" @click="page--"><ChevronLeft /></button>
          {{ page + 1 }} / {{ images.length }}
          <button aria-label="下一页" :disabled="page === images.length - 1" @click="page++"><ChevronRight /></button>
        </div>
      </div>
      <div class="caption">
        <h3>{{ preview.xhs.title }}</h3>
        <p>{{ preview.xhs.caption }}</p>
        <div class="tags">{{ preview.xhs.tags?.join(' ') }}</div>
      </div>
    </div>
    <iframe v-else title="公众号文章预览" sandbox :srcdoc="preview.wechat.article_html"></iframe>
    <div class="actions">
      <span v-if="!viewed" class="muted">请先预览微信公众号文章</span>
      <button id="auto-btn" :disabled="busy || loading" @click="confirmRelease('auto')"><Send />{{ mock ? '模拟发布' : '自动发布' }}</button>
      <button id="manual-btn" class="primary" :disabled="busy || loading" @click="confirmRelease('manual')"><Download />确认并导出</button>
    </div>
    <dialog ref="dialog">
      <div class="row between">
        <h2>{{ mode === 'manual' ? '确认导出内容' : mock ? '确认模拟发布' : '确认自动发布' }}</h2>
        <button class="ghost" aria-label="关闭" @click="dialog.close()"><X /></button>
      </div>
      <div v-for="(name, channel) in channels" :key="channel">
        <label class="choice">
          <input type="checkbox" v-model="selected" :value="channel" @change="confirmed = false">
          <span><strong>{{ name }}</strong><small>{{ preview[channel].title }}</small></span>
        </label>
        <label v-if="mode === 'auto'" class="account">
          {{ name }}账号
          <select :id="'account-' + channel" v-model="accountIds[channel]" :disabled="!selected.includes(channel) || !accounts[channel].length"
                  @change="confirmed = false">
            <option value="" disabled>{{ accounts[channel].length ? '请选择账号' : '无已授权账号' }}</option>
            <option v-for="account in accounts[channel]" :key="account.id" :value="account.id">
              {{ account.name }} · {{ account.provider }}
            </option>
          </select>
        </label>
      </div>
      <label v-if="mode === 'auto'" class="choice">
        <input type="checkbox" id="publish-confirm" v-model="confirmed">
        我已核对平台、账号和内容，确认{{ mock ? '模拟' : '' }}发布
      </label>
      <div class="actions">
        <button @click="dialog.close()">取消</button>
        <button id="confirm-btn" class="primary" :disabled="busy || !canSubmit" @click="submit">
          {{ mode === 'manual' ? '确认导出' : mock ? '模拟发布' : '确认发布' }}
        </button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.tabs { background: #f2f4f4; padding: 4px; border-radius: 9px; gap: 2px }
.tabs button { background: transparent; border: 0; height: 34px; color: #626c70 }
.tabs .active { background: white; color: var(--accent); box-shadow: 0 1px 3px #182b3220 }
.cards { display: grid; grid-template-columns: minmax(260px, 44%) 1fr; gap: 36px; margin-top: 24px }
.viewer { text-align: center; background: #f5f6f6; padding: 16px; border-radius: 10px; align-self: start; position: sticky; top: 16px }
.viewer img { width: 100%; height: min(50vh, 480px); object-fit: contain }
.viewer .row { justify-content: center; margin-top: 12px }
.viewer button { padding: 8px; height: 34px }
.caption p { white-space: pre-wrap; line-height: 1.9; margin: 16px 0 }
.tags { color: var(--accent) }
iframe { width: 100%; height: 58vh; margin-top: 20px; border: 1px solid var(--line); border-radius: 8px }
dialog { border: none; border-radius: 14px; width: 490px; padding: 28px; color: var(--ink) }
dialog::backdrop { background: #15252966 }
.choice { display: flex; gap: 12px; margin-top: 20px; align-items: flex-start }
.choice small { display: block; margin-top: 6px; color: #687578 }
.account { margin: 10px 0 0 28px; color: #526368 }
</style>
