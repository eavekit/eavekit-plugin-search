// 检索插件的前端逻辑。页面和样式由站点自己写，这里只管什么时候请求、换了关键词怎么丢掉旧结果。
import { computed, ref } from 'vue'
import { definePlugin } from 'eavekit-web'

// blocks 由站点给：检索页是站点自己的页面
export const searchPlugin = ({ blocks = [] } = {}) => definePlugin({ name: 'search', protocol: '0.1', blocks })

// 只留最后一次的结果。ask(q, signal) 去要，take(结果) 收下，empty() 清空
function latest(ask, take, empty) {
  const state = ref('idle')
  let ctl = null

  function clear() {
    ctl?.abort()
    ctl = null
    state.value = 'idle'
    empty()
  }

  async function run(q) {
    clear()
    if (!q?.trim()) return
    const mine = (ctl = new AbortController())
    state.value = 'loading'
    try {
      const got = await ask(q, mine.signal)
      if (mine !== ctl) return
      state.value = got.state ?? 'ok'
      take(got)
    } catch {
      if (mine === ctl) state.value = 'error'
    }
  }

  return { state, run, clear }
}

// 按关键词和拼音搜，给 { state, items, names, run, clear }。kinds 是只搜哪几种，names 是 { 种类: 中文名 }
// state：idle 没搜过、loading 正在搜、ok、error
export function useFind(host, { path = '/search/find', limit = 20, kinds = [] } = {}) {
  const items = ref([]), names = ref({})
  const ask = (q, signal) => host.api.get(path, { q, limit, ...(kinds.length && { kinds: kinds.join(',') }) }, { signal })
  return { items, names, ...latest(ask, (got) => { items.value = got.items; names.value = got.names }, () => { items.value = [] }) }
}

// 按意思搜。关键词结果出来以后调 run(q)，算好了补在后面；出错或算不了时 groups 为空，不打扰人。
// state：idle 没搜过、loading 正在算、ok、offline 没有显卡节点在线、off 设置里关了、skip 这种词不适合、error
export function useSimilar(host, { path = '/search/similar', limit = 12 } = {}) {
  const groups = ref({})
  const ask = (q, signal) => host.api.get(path, { q, limit }, { signal })
  // 关键词已经找到的不再列一遍。shown 是一个返回已显示条目的函数
  const extra = (name, shown = () => []) => computed(() => {
    const ids = new Set((shown() || []).map((x) => x.id))
    return (groups.value[name] || []).filter((x) => !ids.has(x.id))
  })
  return { groups, extra, ...latest(ask, (got) => { groups.value = got.groups || {} }, () => { groups.value = {} }) }
}
