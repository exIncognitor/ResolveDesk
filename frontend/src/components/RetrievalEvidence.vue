<template>
  <section v-if="report.evidence_counts" class="evidence-breakdown" aria-label="检索证据来源">
    <h3>哪些章节达到了回答门槛？</h3>
    <p>目标章节 {{ counts.target }} 题 · 仅其他章节 {{ counts.other_only }} 题 · 均未达标 {{ counts.none }} 题</p>
    <p v-if="counts.unmeasured">有 {{ counts.unmeasured }} 题缺少逐条证据记录。</p>
    <details v-if="exceptions.length">
      <summary>查看需要核对的题目（{{ exceptions.length }}）</summary>
      <article v-for="row in exceptions" :key="row.test_id">
        <strong>{{ row.question }}</strong>
        <p>期望来源：{{ row.evidence.expected_document }} · {{ row.evidence.expected_section }}</p>
        <p v-if="row.evidence.status === 'none'">本次返回的片段均未达到证据门槛。</p>
        <ul v-else>
          <li v-for="witness in row.evidence.witnesses" :key="witness.citation">
            第 {{ witness.rank }} 条 · {{ witness.document }} · {{ witness.section }}
          </li>
        </ul>
      </article>
    </details>
  </section>
</template>

<script setup>
import { computed } from 'vue'
const props = defineProps({ report: { type: Object, required: true } })
const counts = computed(() => props.report.evidence_counts)
const exceptions = computed(() => (props.report.results || []).filter(row => ['none','other_only'].includes(row.evidence?.status)))
</script>

<style scoped>
.evidence-breakdown { margin-top: 1.25rem; }
summary { cursor: pointer; }
article { margin-top: .8rem; }
</style>
