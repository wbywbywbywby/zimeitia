<script setup>
import { ref } from 'vue'
import { ArrowRight, Sparkles } from '@lucide/vue'
import { api } from './api'

defineProps({ busy: Boolean, mock: Boolean })
const emit = defineEmits(['create', 'error'])
const columns = ['科学养宠知识','宠物健康科普','宠物行为与训练','宠物营养与饮食','宠物用品与产品测评','宠物生活方式','宠物行业动态']
const brand = ref('宠物研究所')
const brief = ref({
  brand_config_version: 'demo-v1', column: columns[0], species: '猫',
  audience: '第一次养猫的读者', requirements: '', tone: '温和、清楚、不制造焦虑', references: []
})

async function example() {
  try {
    const { example_request } = await api('/demo')
    brand.value = example_request.brand_name
    brief.value = example_request.brief
  } catch (error) {
    emit('error', error.message)
  }
}

function submit() {
  if (!brief.value.requirements) return emit('error', '请填写题目或创作要求')
  emit('create', { brand_name: brand.value, brief: brief.value })
}
</script>

<template>
  <form class="panel brief" @submit.prevent="submit">
    <div class="row between">
      <h2>新建项目</h2>
      <button v-if="mock" type="button" class="ghost" :disabled="busy" @click="example"><Sparkles />填入示例</button>
    </div>
    <label>题目 / 创作要求 <span class="required">*</span>
      <textarea id="requirements" v-model.trim="brief.requirements" rows="5" required
        placeholder="例如，写一篇关于猫咪半夜跑酷的科普，解释原因，并给出三个实用建议。"></textarea>
    </label>
    <div class="grid">
      <label>品牌名<input id="brand" v-model.trim="brand" required></label>
      <label>栏目<select id="column" v-model="brief.column"><option v-for="column in columns" :key="column">{{ column }}</option></select></label>
      <label>物种<input id="species" v-model.trim="brief.species" required></label>
      <label>目标读者<input id="audience" v-model.trim="brief.audience" required></label>
    </div>
    <label>写作语气<input id="tone" v-model.trim="brief.tone"></label>
    <div class="actions">
      <button id="start-btn" class="primary" :disabled="busy">{{ busy ? '正在创建…' : '开始创作' }}<ArrowRight /></button>
    </div>
  </form>
</template>
