import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'
import { reactive, ref } from 'vue'
import { createRequestState } from '../src/lib/requestState.js'

const source = readFileSync(new URL('../src/components/SupportAdmin.vue', import.meta.url), 'utf8')
const script = source.split('<script setup>')[1].split('</script>')[0].replace(/^import .*$/gm, '')

function supportConsole() {
  const calls = []
  const settings = { backend: 'python', pythonToken: 'synthetic-support', endpoints: { python: '/' } }
  const context = vm.runInNewContext(`${script}
    globalThis.testInterface = { form, usage, notice, edit, save, observedTokens, cacheReadTokens }
  `, {
    defineProps: () => ({ settings }), onMounted: () => {}, onBeforeUnmount: () => {},
    reactive, ref, createRequestState,
    deskRequest: async (_, path, method, body) => {
      if (method) calls.push({ path, method, body })
      return {}
    },
  })
  return { ...context, calls }
}

test('model form submits an integer context window and cache write price, then clears their saved values', async () => {
  const console = supportConsole()
  assert.match(source, /v-model\.number="form\.context_window_tokens"/)
  assert.match(source, /v-model="form\.prices\.cache_write_input"/)
  Object.assign(console.form, { name: 'demo', model: 'offline', context_window_tokens: 64000 })
  console.form.prices.cache_write_input = '0.25'
  await console.save()
  const [created] = console.calls
  assert.equal(created.path, '/admin/models')
  assert.equal(created.method, 'POST')
  assert.equal(created.body.context_window_tokens, 64000)
  assert.equal(created.body.prices.cache_write_input, '0.25')

  console.edit({ ...created.body, id: 'profile-1', revision: 2 })
  assert.equal(console.form.api_key, '')
  assert.equal(console.form.context_window_tokens, 64000)
  assert.equal(console.form.prices.cache_write_input, '0.25')
  console.form.context_window_tokens = ''
  console.form.prices.cache_write_input = ''
  await console.save()
  const [, updated] = console.calls
  assert.equal(updated.path, '/admin/models/profile-1')
  assert.equal(updated.method, 'PUT')
  assert.equal(updated.body.revision, 2)
  assert.equal(updated.body.context_window_tokens, null)
  assert.equal(updated.body.prices.cache_write_input, '')
})

test('model form rejects an invalid context window before issuing a request', async () => {
  const console = supportConsole()
  console.form.context_window_tokens = 12.5
  await console.save()
  assert.equal(console.calls.length, 0)
  assert.match(console.notice.value, /上下文窗口/)
})

test('usage summaries and old rows distinguish measured zero from missing counters', () => {
  const console = supportConsole()
  assert.equal(console.observedTokens(0, 0), '—')
  console.usage.value = { observed_calls: 2 }
  assert.equal(console.observedTokens(0, 2), '未知')
  assert.equal(console.observedTokens(0, 1), 0)
  assert.equal(console.observedTokens(20, 1), 20)
  assert.equal(console.cacheReadTokens({ cached_tokens: 0, token_accounting_version: null }), '未知')
  assert.equal(console.cacheReadTokens({ cached_tokens: 0, token_accounting_version: 1 }), 0)
  assert.equal(console.cacheReadTokens({ cache_write_tokens: 5 }), '未知')
})
