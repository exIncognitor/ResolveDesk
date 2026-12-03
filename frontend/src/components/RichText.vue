<template>
  <div class="rich-text" v-html="html" @click="openCitation"></div>
</template>

<script setup>
import { computed } from 'vue'
import { renderRichText } from '../lib/richText.js'

const props = defineProps({ text: { type: String, default: '' }, citationLabels: { type: Object, default: () => ({}) } })
const emit = defineEmits(['citation'])
const html = computed(() => renderRichText(props.text, props.citationLabels))

function openCitation(event) {
  const citation = event.target.closest('button[data-citation]')?.dataset.citation
  if (citation) emit('citation', citation)
}
</script>
