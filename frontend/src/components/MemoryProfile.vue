<template>
  <section class="workspace-card">
    <div class="card-heading"><h2>我的长期记忆</h2></div>
    <p class="muted">从历史交流提炼的使用偏好，只有当前账号可见。</p>
    <p v-if="!groups.length && !data.summaries && !data.episodes" class="workspace-empty">{{ loaded ? '目前还没有形成长期记忆。' : '正在读取个人记忆…' }}</p>
    <dl v-else class="memory-profile">
      <div v-for="group in groups" :key="group.label">
        <dt>{{ group.label }}</dt>
        <dd><span v-for="item in group.values" :key="item" class="soft-tag">{{ item }}</span></dd>
      </div>
    </dl>
    <div v-if="loaded" class="memory-counts">
      <span><strong>{{ data.summaries || 0 }}</strong> 份会话摘要</span>
      <span><strong>{{ data.episodes || 0 }}</strong> 条相关经历</span>
    </div>
  </section>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({ data: { type: Object, required: true }, loaded: Boolean })
const preferenceNames = { normal: '常规回复', short: '简洁回复', detailed: '详细回复', concise: '简洁回复' }
const groups = computed(() => {
  const profile = props.data.profile || {}
  return [
    { label: '开发工具', values: [profile.ide] },
    { label: '操作系统', values: [profile.os] },
    { label: '回复偏好', values: (profile.preferences || []).map(item => preferenceNames[item] || item) },
    { label: '常提到的资源与产品', values: profile.entities?.products || [] },
    { label: '关注的问题', values: profile.entities?.problem_types || [] }
  ].map(group => ({ ...group, values: group.values.filter(Boolean) })).filter(group => group.values.length)
})
</script>
