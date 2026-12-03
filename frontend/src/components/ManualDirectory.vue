<template>
  <details class="manual-directory" @toggle="toggle">
    <summary>章节目录</summary>
    <form class="search-line" @submit.prevent="load(0, query.trim())">
      <input v-model="query" aria-label="章节、标题或错误码" maxlength="500" placeholder="查标题、章号或错误码，如 3.4.8、错误码 266" />
      <button type="submit">查找章节</button>
    </form>
    <p v-if="loading" role="status">正在读取目录…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <template v-else-if="page">
      <p v-if="!page.total">{{ applied ? '没有匹配的章节。可清空搜索框查看全部章节。' : '这份文档没有章节标题。' }}</p>
      <ul v-else>
        <li v-for="item in page.items" :key="item.citation">
          <button class="text-button" @click="$emit('read', item.citation)">{{ item.path }}</button>
        </li>
      </ul>
      <nav v-if="offset || page.next_offset !== null" aria-label="章节目录翻页">
        <button class="quiet-button" :disabled="!offset" @click="load(Math.max(0, offset - 20), applied)">上一页目录</button>
        <span>{{ offset + 1 }}–{{ offset + page.items.length }} / {{ page.total }}</span>
        <button class="quiet-button" :disabled="page.next_offset === null" @click="load(page.next_offset, applied)">下一页目录</button>
      </nav>
    </template>
  </details>
</template>

<script setup>
import { onBeforeUnmount, ref } from 'vue'
import { deskRequest } from '../lib/resolvedesk'
import { createRequestState } from '../lib/requestState'

defineEmits(['read'])
const props = defineProps({
  settings: { type: Object, required: true }, documentId: { type: String, required: true },
  version: { type: String, required: true }
})
const requests = createRequestState(props.settings)
const page = ref(null), error = ref(''), loading = ref(false)
const query = ref(''), applied = ref(''), offset = ref(0)

async function load(start, heading) {
  const r = requests.begin('directory')
  loading.value = true
  error.value = ''
  page.value = null
  const params = new URLSearchParams({ offset: String(start), version: props.version })
  if (heading) params.set('heading', heading)
  try {
    const result = await deskRequest(r.settings, '/knowledge/documents/' + encodeURIComponent(props.documentId) + '/sections?' + params)
    if (!r.isCurrent()) return
    offset.value = start
    applied.value = heading
    page.value = result
  } catch {
    if (r.isCurrent()) error.value = '目录暂不可读，请刷新文档后重试。'
  } finally {
    if (r.isCurrent()) loading.value = false
  }
}
function toggle(event) {
  if (event.target.open) load(0, query.value.trim())
  else { requests.invalidate(); page.value = null; loading.value = false }
}
onBeforeUnmount(() => requests.invalidate())
</script>

<style scoped>
.manual-directory { margin: 12px 0; }
summary { cursor: pointer; font-weight: 600; }
form, nav { margin-top: 10px; }
ul { list-style: none; padding: 0; margin: 8px 0; max-height: 20rem; overflow: auto; }
li button { white-space: normal; text-align: left; overflow-wrap: anywhere; }
nav { display: flex; align-items: center; gap: .75rem; flex-wrap: wrap; }
</style>
