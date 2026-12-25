import assert from 'node:assert/strict'
import { register } from 'node:module'
import { test } from 'node:test'

// 检查时不装 vue，给它一个最小的替身
const vue = 'data:text/javascript,export const ref = value => ({ value }), computed = get => ({ get value () { return get() } })'
register(`data:text/javascript,${encodeURIComponent(`export const resolve = (name, at, next) => name === 'vue' ? { url: ${JSON.stringify(vue)}, shortCircuit: true } : next(name, at)`)}`)
const { searchPlugin, useFind, useSimilar } = await import('./index.js')

const later = () => { let done; const wait = new Promise((ok) => { done = ok }); return { wait, done } }

test('换了关键词，旧结果来晚了也不要', async () => {
  const first = later(), signals = []
  const host = { api: { get: (path, { q }, { signal }) => { signals.push(signal); return q === '一' ? first.wait : Promise.resolve({ items: [{ id: 2 }], names: { note: '便签' } }) } } }
  const it = useFind(host), old = it.run('一')
  assert.equal(it.state.value, 'loading')
  await it.run('二')
  first.done({ items: [{ id: 1 }], names: {} })
  await old
  assert.deepEqual([it.items.value, it.state.value, signals[0].aborted], [[{ id: 2 }], 'ok', true])
  await it.run(' ')
  assert.deepEqual([it.items.value, it.state.value], [[], 'idle'])
})

test('按意思搜：去掉已经列过的，出错不打扰', async () => {
  let fail = false
  const it = useSimilar({ api: { get: async () => { if (fail) throw new Error('断了'); return { state: 'ok', groups: { docs: [{ id: 1 }, { id: 2 }] } } } } })
  await it.run('湖边')
  assert.deepEqual(it.extra('docs', () => [{ id: 1 }]).value, [{ id: 2 }])
  fail = true
  await it.run('湖边')
  assert.deepEqual([it.state.value, it.groups.value], ['error', {}])
  assert.equal(searchPlugin().name, 'search')
})
