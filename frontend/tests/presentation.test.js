import assert from 'node:assert/strict'
import test from 'node:test'
import { intakeExamples } from '../src/lib/intakeExamples.js'
import { renderRichText } from '../src/lib/richText.js'

test('assistant formats Chinese Markdown and exposes an escaped short citation label', () => {
  const id = 'C-3bef84778c7ff15d9c92fa70'
  const output = renderRichText(`**1. 核对凭据输入**\n\n- 核对账号 [${id}]`, {
    [id]: { title: 'VPN 排障', section: 'VPN 排障 / 凭据核对' }
  })
  assert.match(output, /<strong>1\. 核对凭据输入<\/strong>/)
  assert.match(output, /<ul>/)
  assert.match(output, /data-citation="C-[a-f0-9]+">凭据核对<\/button>/)
  const unsafe = renderRichText(`[${id}] <img src=x onerror=alert(1)> [链接](javascript:alert%281%29)`, { [id]: { title: '<img src=x>' } })
  assert.doesNotMatch(unsafe, /<img|href="javascript:/)
  assert.match(unsafe, /&lt;img/)
})

test('access examples reflect the resource permissions and retain provided fields', () => {
  const catalog = { resources: { 'docs-internal': { name: '内部技术文档', levels: ['read'], max_days: 30 } } }
  const partial = { task: { workflow: 'access_request', consent: true }, entities: { duration_days: [9] } }
  assert.match(intakeExamples(catalog, partial)[0].text, /docs-internal 的只读权限，使用 9 天/)
  assert.deepEqual(intakeExamples(catalog, { ...partial, entities: { access_level: ['write'] } }), [])
  assert.deepEqual(intakeExamples(catalog, { ...partial, task: { ...partial.task, consent: false } }), [])
})
