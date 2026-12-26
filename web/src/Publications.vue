<script setup>
import { ref, reactive, watch } from 'vue'
import { Download, RefreshCw, ExternalLink } from '@lucide/vue'
import { channels } from './api'

const props = defineProps({ items: Array, busy: Boolean, mock: Boolean })
const emit = defineEmits(['action', 'download', 'replan'])
const statuses = {
  pending_export: '待导出', awaiting_backfill: '已导出，待回填', succeeded: '已完成',
  queued: '等待发布', processing: '平台处理中', result_unknown: '结果未知',
  failed: '发布失败', invalidated: '确认已失效', cancelled: '已取消'
}
const messages = {
  platform_authorization_missing: '账号授权失效', platform_permission_denied: '平台权限不足',
  platform_rejected: '平台拒绝提交', receipt_check_failed: '回执核对失败',
  stale_confirmation: '发布确认已失效', replan_required: '需要重新预览'
}
const links = reactive({})
const errors = reactive({})
const retry = ref(null)
const retryDialog = ref(null)
const replanDialog = ref(null)
const reason = ref('')

watch(() => props.items, items => {
  for (const pub of items) {
    if (links[pub.id] === undefined) links[pub.id] = pub.manual_url || ''
  }
}, { immediate: true })

function receiptSummary(receipt) {
  if (!receipt) return ''
  if (receipt.method === 'manual_backfill') return '已登记作品链接' + (receipt.verified_by ? ' · 操作人 ' + receipt.verified_by : '')
  if (receipt.message) return receipt.message
  if (receipt.verified) return '平台回执已核实'
  if (receipt.accepted) return '平台已受理'
  if (receipt.publish_status !== undefined) return ['发布成功', '处理中', '发布失败'][receipt.publish_status] || '平台返回失败或待核实结果'
  return '已收到平台回执'
}

function canRetry(pub) {
  return pub.mode === 'auto' && pub.status === 'failed' && !pub.platform_task_id
}

function saveLink(pub) {
  const url = links[pub.id].trim()
  let parsed
  try {
    parsed = new URL(url)
  } catch {
    errors[pub.id] = '请填写完整的 HTTPS 作品链接'
    return
  }
  if (!/^https:\/\//i.test(url) || /[\s\\]/.test(url) || parsed.username || parsed.password || parsed.port) {
    errors[pub.id] = '请填写有效的 HTTPS 作品链接'
    return
  }
  const domains = pub.channel === 'xhs' ? ['xiaohongshu.com', 'xhslink.com'] : ['mp.weixin.qq.com']
  if (!domains.some(domain => parsed.hostname === domain || parsed.hostname.endsWith('.' + domain))) {
    errors[pub.id] = '链接与' + channels[pub.channel] + '的域名不匹配'
    return
  }
  errors[pub.id] = ''
  emit('action', pub, 'backfill', { url })
}

function confirmRetry() {
  const current = props.items.find(pub => pub.id === retry.value.id)
  retryDialog.value.close()
  if (current && canRetry(current)) emit('action', current, 'retry')
}

function submitReplan() {
  if (!reason.value.trim()) return
  replanDialog.value.close()
  emit('replan', reason.value.trim())
}
</script>

<template>
  <section class="panel">
    <div class="row between">
      <h2>{{ mock ? '导出与模拟发布' : '导出与发布' }}</h2>
      <button id="replan-btn" :disabled="busy" @click="replanDialog.showModal()"><RefreshCw />重新预览</button>
    </div>
    <article v-for="pub in items" :key="pub.id" :data-publication="pub.id" :data-channel="pub.channel">
      <div class="row between">
        <div class="row">
          <h3>{{ channels[pub.channel] }}</h3>
          <span class="muted">{{ pub.mode === 'manual' ? '手动发布' : mock ? '模拟自动发布' : '自动发布' }}</span>
          <span :class="{ warn: ['failed', 'result_unknown'].includes(pub.status), ok: pub.status === 'succeeded' }">
            {{ statuses[pub.status] || '待核实' }}
          </span>
        </div>
        <button v-if="pub.export_asset_id" class="primary" :data-download="pub.id" :disabled="busy" @click="emit('download', pub)">
          <Download />下载 ZIP
        </button>
        <button v-else-if="pub.mode === 'manual' && pub.status === 'pending_export'" class="primary"
                :data-export="pub.id" :disabled="busy" @click="emit('action', pub, 'export')">生成 ZIP</button>
        <button v-if="pub.mode === 'auto' && ['processing', 'result_unknown'].includes(pub.status)"
                :data-receipt="pub.id" :disabled="busy" @click="emit('action', pub, 'receipt')">核对回执</button>
        <button v-if="canRetry(pub)" :data-retry="pub.id" :disabled="busy"
                @click="retry = pub; retryDialog.showModal()">重试此渠道</button>
      </div>
      <p v-if="pub.status === 'result_unknown'" class="notice warn" role="alert">平台结果未知，先核对回执，不要重复发送</p>
      <p v-if="pub.error" class="warn">{{ pub.error.message || messages[pub.error.code] || '请核对当前发布状态' }}</p>
      <p v-if="pub.platform_task_id" class="muted">平台任务号 {{ pub.platform_task_id }}</p>
      <p v-if="pub.receipt" class="muted">回执 · {{ receiptSummary(pub.receipt) }}</p>
      <a v-if="pub.manual_url" :href="pub.manual_url" target="_blank" rel="noopener noreferrer">
        <ExternalLink />{{ pub.manual_url }}
      </a>
      <form v-if="pub.mode === 'manual' && ['awaiting_backfill', 'succeeded'].includes(pub.status)"
            @submit.prevent="saveLink(pub)">
        <label>作品链接
          <input v-model="links[pub.id]" type="url" name="manual_url" required placeholder="https://"
                 :disabled="busy" @input="errors[pub.id] = ''">
        </label>
        <button class="primary" :disabled="busy" :data-backfill="pub.id">
          {{ pub.status === 'succeeded' ? '修改链接' : '回填链接' }}
        </button>
      </form>
      <p v-if="errors[pub.id]" role="alert" class="warn">{{ errors[pub.id] }}</p>
    </article>
    <dialog ref="retryDialog">
      <h2>确认重试{{ channels[retry?.channel] }}？</h2>
      <p>将再次提交此渠道的内容。请确认平台尚未受理。</p>
      <div class="actions">
        <button @click="retryDialog.close()">取消</button>
        <button id="confirm-retry" class="primary" :disabled="busy" @click="confirmRetry">确认重试</button>
      </div>
    </dialog>
    <dialog ref="replanDialog">
      <form class="replan" @submit.prevent="submitReplan">
        <h2>重新预览</h2>
        <p>旧确认将失效，已成功发布的内容仍保留在平台上。</p>
        <label>重新预览原因<textarea id="replan-reason" v-model="reason" rows="3" required></textarea></label>
        <div class="actions">
          <button type="button" @click="replanDialog.close()">取消</button>
          <button id="confirm-replan" class="primary" :disabled="busy || !reason.trim()">确认重新预览</button>
        </div>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
article { border-top: 1px solid var(--line); margin-top: 20px; padding-top: 20px }
article .row { flex-wrap: wrap }
article p, article a, article form, dialog p, dialog label { margin-top: 12px }
article form { display: flex; gap: 12px; align-items: flex-end }
article form label { flex: 1; min-width: 0 }
article a { display: inline-flex; align-items: center; gap: 8px; color: var(--accent); overflow-wrap: anywhere }
dialog { border: 0; border-radius: 14px; padding: 28px; width: 460px; color: var(--ink) }
dialog::backdrop { background: #15252966 }
</style>
