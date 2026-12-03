import MarkdownIt from 'markdown-it'

const citationPattern = /\[(C-[a-f0-9]{24})\]/g
const markdown = new MarkdownIt({ html: false, breaks: true }).disable('image')

export function citationIds(text) {
  return [...text.matchAll(citationPattern)].map(match => match[1])
}

export function citationLabel(source) {
  const title = source?.title?.trim() || ''
  const section = source?.section?.split(/\s+(?:>|\/)\s+/).at(-1)?.trim()
  const label = section && section !== '正文' ? section : title
  return label.length > 24 ? `${label.slice(0, 23)}…` : label || '查看资料'
}

markdown.inline.ruler.before('link', 'desk_citation', (state, silent) => {
  if (state.linkLevel > 0) return false
  const match = /^\[(C-[a-f0-9]{24})\](?![([])/.exec(state.src.slice(state.pos))
  if (!match) return false
  if (!silent) state.push('desk_citation', '', 0).content = match[1]
  state.pos += match[0].length
  return true
})

markdown.renderer.rules.desk_citation = (tokens, index, _options, env) => {
  const id = tokens[index].content
  const source = env.citationLabels[id]
  const label = source === null ? '来源不可用' : citationLabel(source)
  const escaped = markdown.utils.escapeHtml(label)
  return `<button type="button" class="citation-chip" data-citation="${id}">${escaped}</button>`
}

export function renderRichText(text, citationLabels = {}) {
  return markdown.render(text || '', { citationLabels })
}
