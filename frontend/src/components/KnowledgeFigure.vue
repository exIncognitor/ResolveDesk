<template>
  <figure class="knowledge-figure">
    <button type="button" class="text-button" :disabled="loading" @click="toggle">
      {{ loading ? '正在读取图示…' : url ? '收起图示' : '查看图示' }} · {{ figure.caption }}
    </button>
    <p v-if="notice" role="status">{{ notice }}</p>
    <img v-if="url" :src="url" :alt="figure.caption" />
  </figure>
</template>

<script setup>
import { onBeforeUnmount, ref, watch } from 'vue'
import { backendMeta } from '../lib/resolvedesk.js'

const props = defineProps({ figure: { type: Object, required: true }, settings: { type: Object, required: true }, review: Object })
const url = ref(''), notice = ref(''), loading = ref(false)
let controller
function clear() {
  controller?.abort()
  controller = undefined
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = notice.value = ''
  loading.value = false
}
watch(() => [props.figure.id, props.figure.citation, props.review?.document_id, props.review?.version, props.settings.pythonToken, props.settings.endpoints.python], clear, { flush: 'sync' })
onBeforeUnmount(clear)
async function toggle() {
  if (url.value) { clear(); return }
  clear()
  const request = new AbortController()
  controller = request
  loading.value = true
  const { citation, id } = props.figure
  try {
    const base = backendMeta('python', props.settings).baseUrl
    const parent = props.review
      ? '/knowledge/publications/' + encodeURIComponent(props.review.document_id) + '/versions/' + encodeURIComponent(props.review.version)
      : '/knowledge/citations/' + encodeURIComponent(citation)
    const response = await fetch(base + parent + '/figures/' + encodeURIComponent(id), {
      headers: { Authorization: 'Bearer ' + props.settings.pythonToken }, cache: 'no-store',
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(15000)])
    })
    if (!response.ok || response.headers.get('content-type') !== 'image/png') throw new Error()
    const image = await response.blob()
    if (controller === request) url.value = URL.createObjectURL(image)
  } catch {
    if (controller === request) notice.value = '图示暂不可读，请刷新文档后重试。'
  } finally {
    if (controller === request) loading.value = false
  }
}
</script>

<style scoped>
.knowledge-figure { margin: .6rem 0; }
.knowledge-figure img { display: block; max-width: 100%; height: auto; margin-top: .6rem; }
</style>
