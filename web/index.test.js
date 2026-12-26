import assert from 'node:assert/strict'
import { test } from 'node:test'
import './testing.js'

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

test('语义搜索：去掉已经列过的，出错不打扰', async () => {
  let fail = false
  const it = useSimilar({ api: { get: async () => { if (fail) throw new Error('断了'); return { state: 'ok', groups: { docs: [{ id: 1 }, { id: 2 }] } } } } })
  await it.run('湖边')
  assert.deepEqual(it.extra('docs', () => [{ id: 1 }]).value, [{ id: 2 }])
  fail = true
  await it.run('湖边')
  assert.deepEqual([it.state.value, it.groups.value], ['error', {}])
  assert.equal(searchPlugin().name, 'search')
})

test('真的框架收得下，页面的地址没变', async () => {
  const { createKit } = await import('eavekit-web')
  const page = { id: 'page', path: '/here', title: '这一页', component: {}, fits: ['page'] }
  const [block] = createKit({ host: {}, plugins: [searchPlugin({ blocks: [page] })], strict: true }).blocks
  assert.deepEqual([block.key, block.at], ['search:/here', ['page']])
  assert.deepEqual(createKit({ host: {}, plugins: [searchPlugin()], strict: true }).blocks, [])
})
