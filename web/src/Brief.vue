<script setup>
import { nextTick, ref, watch } from 'vue'
import { ArrowRight, Sparkles } from '@lucide/vue'
import { api, storage } from './api'

const props = defineProps({ busy: Boolean, mock: Boolean, brands: Array })
const emit = defineEmits(['create', 'error'])
const columns = ['科学养宠知识','宠物健康科普','宠物行为与训练','宠物营养与饮食','宠物用品与产品测评','宠物生活方式','宠物行业动态']
const brandId = ref('')
const brand = ref('宠物研究所')
const appearance = ref('')
const references = ref([])
const form = ref(null)
let nextId = 0

function addReference() {
  references.value.push({
    id: nextId++, title: '', url: '', source_type: 'other', published_at: '',
    excerpt: '', locator: '', applicable_species: '', verified: false, error: ''
  })
}

async function showReferenceError(index, field, message) {
  const item = references.value[index]
  if (!item) return emit('error', message)
  item.error = message
  await nextTick()
  const row = form.value.querySelectorAll('.reference')[index]
  const input = row.querySelector('[name="' + field + '"]') || row.querySelector('input')
  input.focus()
  row.scrollIntoView({ block: 'nearest' })
}

defineExpose({ showReferenceError })

function validateReference(event, index) {
  const input = event.target
  const message = input.name === 'url' ? '请输入有效的 HTTP(S) 链接'
    : input.name === 'published_at' ? '请输入有效日期，格式为 YYYY-MM-DD'
    : '请填写资料标题'
  showReferenceError(index, input.name, message)
}
watch(() => props.brands, brands => {
  const lastId = localStorage.getItem(storage + ':brand')
  if (brands.some(item => item.id === lastId)) brandId.value = lastId
  else {
    localStorage.removeItem(storage + ':brand')
    brandId.value = brands[0]?.id || ''
  }
}, { immediate: true })
const brief = ref({
  brand_config_version: 'demo-v1', column: columns[0], species: '猫',
  audience: '第一次养猫的读者', requirements: '', tone: '温和、清楚、不制造焦虑'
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
  const identity = brandId.value ? { brand_id: brandId.value } : { brand_name: brand.value }
  const payload = { ...brief.value }
  if (appearance.value) payload.pet_appearance = appearance.value
  payload.references = references.value.map(({ id, error, ...item }) => ({
    ...item, url: item.url || null, published_at: item.published_at || null,
    locator: item.locator || null,
    applicable_species: item.applicable_species.split(/[、,，/]/).map(s => s.trim()).filter(Boolean)
  }))
  emit('create', { ...identity, brief: payload })
}
</script>

<template>
  <form ref="form" class="panel brief" @submit.prevent="submit">
    <div class="row between">
      <h2>新建项目</h2>
      <button v-if="mock" type="button" class="ghost" :disabled="busy" @click="example"><Sparkles />填入示例</button>
    </div>
    <label>题目 / 创作要求 <span class="required">*</span>
      <textarea id="requirements" v-model.trim="brief.requirements" rows="5" required
        placeholder="例如，写一篇关于猫咪半夜跑酷的科普，解释原因，并给出三个实用建议。"></textarea>
    </label>
    <div class="grid">
      <label>品牌
        <select id="brand" v-model="brandId">
          <option v-for="item in brands" :key="item.id" :value="item.id">{{ item.name }}</option>
          <option value="">新建品牌</option>
        </select>
      </label>
      <label>栏目<select id="column" v-model="brief.column"><option v-for="column in columns" :key="column">{{ column }}</option></select></label>
      <label v-if="!brandId">新品牌名称<input id="brand-name" v-model.trim="brand" required></label>
      <label>物种<input id="species" v-model.trim="brief.species" required></label>
      <label>目标读者<input id="audience" v-model.trim="brief.audience" required></label>
    </div>
    <label>写作语气<input id="tone" v-model.trim="brief.tone"></label>
    <label>宠物形象（选填）
      <input id="pet-appearance" v-model.trim="appearance" maxlength="240" placeholder="例如，奶油色虎斑猫，戴浅绿色项圈">
      <small v-if="brandId">仅用于本次创作，留空沿用品牌形象。原品牌配置保持不变。</small>
    </label>
    <section class="references">
      <div class="row between">
        <h3>参考资料（选填）</h3>
        <button id="add-reference" type="button" :disabled="busy" @click="addReference">添加资料</button>
      </div>
      <p v-if="references.length" class="muted">仅在核对原文后勾选已核验。普通 operator 角色无权标记已核验。</p>
      <fieldset v-for="(item, index) in references" :key="item.id" class="reference" :disabled="busy"
                @input="item.error = ''" @invalid.capture="validateReference($event, index)">
        <div class="row between">
          <h3>资料 {{ index + 1 }}</h3>
          <button type="button" class="ghost remove-reference" @click="references.splice(index, 1)">移除</button>
        </div>
        <div class="grid">
          <label>标题 <span class="required">*</span>
            <input name="title" v-model.trim="item.title" required pattern=".*\S.*">
          </label>
          <label>资料类型
            <select name="source_type" v-model="item.source_type">
              <option value="other">其他</option>
              <option value="veterinary_guideline">兽医指南</option>
              <option value="veterinary_institution">兽医机构</option>
              <option value="peer_reviewed">同行评审</option>
            </select>
          </label>
          <label>资料链接
            <input name="url" v-model.trim="item.url" type="url" pattern="https?://[^\s\/]+[^\s]*" placeholder="https://">
          </label>
          <label>发布或修订日期
            <input name="published_at" v-model="item.published_at" type="date" max="9999-12-31">
          </label>
          <label>原文位置<input name="locator" v-model.trim="item.locator" placeholder="章节或页码"></label>
          <label>适用物种<input name="applicable_species" v-model.trim="item.applicable_species" placeholder="例如，猫、狗"></label>
        </div>
        <label>原文摘录<textarea name="excerpt" v-model.trim="item.excerpt" rows="3"></textarea></label>
        <label class="row"><input name="verified" type="checkbox" v-model="item.verified">我已核对原始资料</label>
        <p v-if="item.error" class="warn" role="alert">资料 {{ index + 1 }} · {{ item.error }}</p>
      </fieldset>
    </section>
    <div class="actions">
      <button id="start-btn" class="primary" :disabled="busy">{{ busy ? '正在创建…' : '开始创作' }}<ArrowRight /></button>
    </div>
  </form>
</template>

<style scoped>
small { display: block; margin-top: 6px; font-weight: 400 }
.references { display: grid; gap: 12px }
.reference { display: grid; gap: 16px; min-width: 0; margin: 0; border: 1px solid var(--line); border-radius: 10px; padding: 16px 20px }
.reference .row input { margin: 0 }
</style>
