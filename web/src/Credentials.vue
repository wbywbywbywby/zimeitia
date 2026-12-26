<script setup>
import { ref } from 'vue'
import { KeyRound, X } from '@lucide/vue'
import { getCredentials, setCredentials } from './api'

defineProps({ busy: Boolean })
const emit = defineEmits(['change'])
const dialog = ref(null)
const operatorId = ref('')
const apiKey = ref('')

function open() {
  const saved = getCredentials()
  operatorId.value = saved.operatorId || ''
  apiKey.value = saved.apiKey || ''
  dialog.value.showModal()
}

function save(clear = false) {
  setCredentials(clear ? '' : operatorId.value.trim(), clear ? '' : apiKey.value)
  dialog.value.close()
  emit('change')
}
</script>

<template>
  <button id="credentials-btn" class="ghost" :disabled="busy" @click="open"><KeyRound />访问凭据</button>
  <dialog ref="dialog" aria-labelledby="credentials-title">
    <form autocomplete="off" @submit.prevent="save()">
      <div class="row between">
        <h2 id="credentials-title">访问凭据</h2>
        <button class="ghost" type="button" aria-label="关闭" @click="dialog.close()"><X /></button>
      </div>
      <p class="muted">仅在当前标签页保存。无鉴权的本地模拟服务可留空。</p>
      <label>操作人编号（X-Operator-Id）
        <input id="operator-id" v-model="operatorId" autocomplete="off">
      </label>
      <label>API Key（X-API-Key）
        <input id="api-key" v-model="apiKey" type="password" autocomplete="new-password">
      </label>
      <div class="actions">
        <button id="clear-credentials" type="button" @click="save(true)">清除凭据</button>
        <button id="save-credentials" class="primary" type="submit">保存凭据</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
dialog { border: 0; border-radius: 14px; width: 440px; padding: 28px; color: var(--ink) }
dialog::backdrop { background: #15252966 }
label { margin-top: 20px }
</style>
