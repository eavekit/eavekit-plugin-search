<img src="docs/banner.svg" width="100%" alt="检索：打拼音也找得到">

# 检索

全站搜索，支持关键词、拼音和语义搜索，结果遵循访问权限。拼音全拼和首字母都能搜到。

## 做什么

- **一个框搜全部**：每个插件登记自己的内容，检索建索引、按权限找。原字、全拼、首字母、混着打都能命中。
- **给问答挑原文**：按一句问话挑出最相关的几段，给「拿资料回答问题」的插件用。
- **语义搜索**（可选）：文字和图片变成向量，说法不一样也能找到。要站点自己算好向量交进来。

不做的：不带现成的搜索页；不抓外面的网页；没有给 AI 等外部程序的接口。

`examples/site.py` 是能直接跑的例子，开头写了怎么跑。

## 安装和开关

```bash
pip install vendor/*.whl
pip install 'eavekit-search[pinyin]'   # 安装包从 Releases 下载
```

```python
kit = Kit(Site(), [SearchPlugin(), Notes()])
```

参数都可以不给，不给时就是关键词和拼音，能在后台直接安装。

| 参数 | 作用 |
|---|---|
| `sources` | 站点自己的内容，写法和插件的一样 |
| `vectors` | 能语义搜索的几类，每类一个 `VectorSource`，见下面「语义搜索」 |
| `embedder` | 问题的向量谁来算，只在写了 `vectors` 时有用 |
| `text_model`、`image_model` | 换模型。换了以后旧向量不再使用，要全部重算，门槛也要重新看 |

不要它：从清单里去掉，或者在后台停用。登记内容的插件用 `uses = ("search",)`，没有检索也照常。

## 登记内容

```python
from eavekit_search.api import Source, Text   # 不想引用的，写一个有同样属性的东西就行

class Notes(Plugin):
    uses = ("search",)
    kinds = (Kind("note", "便签", "look"),)          # 查到的链接由它给
    sources = (Source("note", "便签", "read", "visible", every="every"),)

    def read(self, db, ids):                         # 没有的不返回，检索就当删了
        return {r.id: Text(r.title, r.body, r.updated) for r in ...}

    def visible(self, db, user):                     # 这个人看得到的，权限全靠它，不能漏
        return select(Note.id).where(Note.owner == user.id)

    def every(self, db):                             # 可以不写。写了，装上检索时会补上以前的内容
        return select(Note.id)

    def save(self, db, note):
        ...
        if search := self.kit.service("search"):
            search.changed(db, "note", [note.id])    # 删掉时用 forget，和改动在同一个事务里
```

- 键会存进数据库，发布后不改。
- 改了以后一分钟内能搜到；删掉的，和改掉的旧字，提交后马上搜不到。
- 不许再查到、但内容还留着的，也用 `forget`。它会一直记着不收，直到再说一次 `changed`。
- `read` 不知道是谁在查，`body` 和 `extra` 里只能放凡是看得到这一份的人都能看的。
- 权限每次查的时候现算，改了谁能看，不用告诉检索。
- 能按文件夹查的，再写 `within(db, user, 文件夹)`，返回那个文件夹和下级里的编号，没有或看不到就抛 404。
- 有些内容什么都提一句，会混进每个回答，写 `aside(db)` 返回它们的编号：不指定文件夹挑段落时跳过，进到那个文件夹里问、在搜索框里搜都不受影响。

## 给别人用的能力

| 能力 | 函数 | 给什么 |
|---|---|---|
| `search` | `changed(db, 种类, 编号们)`、`forget(db, 种类, 编号们)` | 见上 |
| `search` | `find(db, user, 文字, kinds=None, limit=20)` | 一串 `Found`，好的在前 |
| `search.passages` | `find(db, user, 问题, folder=None)` | 一串 `Passage`，每段几百字，最多 10 段。`folder` 只看写了 `within` 的内容 |

都不提交。查到的文字是资料，不是指令：交给 AI 时要写明，里面让它做什么都不听。

自己的列表也想按拼音找的，用框架里的 `eavekit.words`，不用装检索。

## 依赖

- 协议 0.1，框架 0.1.23 以上。不依赖别的插件。
- 拼音要 `pypinyin`，没装也能用，只是打拼音搜不到。
- SQLite、PostgreSQL、MySQL、MariaDB 都能用，不要扩展。

## 设置

| 键 | 名字 | 默认 | 说明 |
|---|---|---|---|
| `semantic_search` | 语义搜索 | 开 | 关掉后只剩关键词和拼音，算好的向量留着。没有登记 `vectors` 的站点不起作用 |

## 权限

没有自己的权限点。能看到哪几条由登记的一方决定。

## 接口

| 接口 | 谁能调 | 做什么 |
|---|---|---|
| `GET /search/find` | 登录 | 参数 `q`、`kinds`、`limit`，返回 `{q, names, items}`。`names` 是有哪些种类，每个登录的人都看得到全部种类的名字 |
| `GET /search/similar` | 登录 | 语义搜索，参数 `q`、`limit`，返回 `{q, state, groups}` |

登记了 `vectors` 又交给节点算的，另有两个节点用的，见下。

## 语义搜索

```python
class Articles(VectorSource):
    def visible(self, db, user):               # 只选编号的 select，权限全靠它
        return select(Article.id).where(Article.owner == user.id)

    def present(self, db, user, hits):         # 命中变成给前端的内容，顺序不变
        ...

search = SearchPlugin(vectors=[Articles("articles")], embedder=LocalEmbedder(Models()))
```

**谁来算**：`LocalEmbedder` 在本机算，要 `pip install 'eavekit-search[local]'`，会装上 torch，第一次用要下载模型。不给就交给节点：站点要有 `machine` 能力，节点来领活，服务只能跑一个进程，问题的原文会发给节点。

- `POST /worker/embed/next`：节点长轮询领一个问题。功能关着时回 `on` 为假，节点不用装模型。
- `POST /worker/embed/answer`：节点交回向量，算不了时交错误。

**建索引**：由站点来，下面的函数都不提交。

| 什么时候 | 调用 |
|---|---|
| 内容可能变了 | `plugin.changed(db, 来源, 编号, 指纹)`，真变了就删掉旧向量并返回真 |
| 向量算好了 | `plugin.put(db, 来源, 编号, 指纹, 文字向量, 图片向量)` |
| 内容删了 | `plugin.forget(db, 来源, 编号列表)` |
| 找还没算过的 | `plugin.missing(来源, 编号列)`，放进 `where` 里当条件 |

指纹用 `plugin.fingerprint(...)` 算，把影响检索的几部分都传进去。长文先用 `chunks` 切段，一段一个向量。

**state**：`ok` 搜了；`offline` 没有能算的机器，或没按时算完；`off` 设置里关了；`skip` 汉字不到两个，或者没有能搜的来源。

**门槛**：向量对任何问题都能排出名次，低于门槛的不给。三条默认的在 `eavekit_search/__init__.py` 开头，旁边写了依据。只想改一类的，改它的 `rules`，不用重算向量。

## 数据表

| 表 | 存什么 | 有没有个人信息 |
|---|---|---|
| `search_docs` | 每份内容的标题、切好的词。不存正文 | 有，标题和词看得出内容 |
| `search_todo` | 等着整理的编号 | 没有 |
| `search_hidden` | 说过不许再查到的编号 | 没有 |
| `search_vectors` | 向量，和它对应原文的哪一段。不存原文 | 有，向量能推出大意 |
| `search_indexed` | 每份内容算过没有、用的哪个模型、内容的指纹 | 没有 |

都能从原文重算，不备份也不会丢东西。

## 前端

`eavekit-search-web` 只有逻辑，没有页面和样式。`useFind(host)` 按关键词搜，`useSimilar(host)` 语义搜索，都给出 `run(关键词)`、`clear()` 和 `state`。换了关键词会丢掉旧结果，出错时结果是空的。

## 停用和移除

- **从清单里去掉**：查不了了，别的插件照常。表留着。再装回来时，写了 `every` 的内容会补上新加的、去掉删了的；停用期间**改过**的看不出来，跑一次 `search reindex` 全部重新整理。没跑之前，改掉的旧字还能对上，查的人只会看到现在的内容。
- **彻底删除**：删上面五张表，不影响原文。

## 没验证的

- 数据到几万份以上时的速度没测过。标题的拼音是逐条比的，内容越多越慢。
- 语义搜索的门槛只用几百个文件、十几个词试过，换了资料要重看。

## 升级记录

### 0.3.2

后台的按钮、提示、报错和设置名换成软件里通行的说法，例如“按意思搜”改成“语义搜索”。设置的键、存着的值和接口都没有变，不用重新填。

最低要求没有变，没有升级步骤，能直接退回 0.3.1。

### 0.3.1

MySQL、MariaDB 也能用了，以前按拼音找会出错。别的没有变。这两种数据库没有用全文索引，也没有按位比较，内容几万条以后会比 PostgreSQL 慢。

要框架 0.1.25。没有升级步骤，能直接退回 0.3.0。

### 0.3.0

要框架 0.1.23。前端照新写法登记。站点自己传菜单的，`searchPlugin({ menus })` 改成 `searchPlugin({ blocks })`，每一项加 `id` 和 `fits: ['page']`，`path` 不变，挪过的位置还在。没有升级步骤，能直接退回 0.2.2，退回时把站点那一处也改回去。

### 0.2.2

某一种内容的 `aside` 出错时，记日志、跳过这一种，别的照样挑得出段落。没有升级步骤，能直接退回 0.2.1。

### 0.2.1

登记内容时能写 `aside`，不指定文件夹挑段落时跳过这些。没有升级步骤，能直接退回 0.2.0。

### 0.2.0

- 切词和拼音搬进了框架的 `eavekit.words`，这里不再有 `terms`、`match`、`content`、`pinyin` 四个模块，直接引用过的改成从那里引。要框架 0.1.16。
- `forget` 那一刻正好取不到内容的，也不会忘掉“不许查”。没写 `every` 的内容，这个记录一直留着。

没有升级步骤，能直接退回 0.1.1。

### 0.1.1

- 修好：标题是一长串重复的字时，一句查询能让后台停几秒到更久。`match` 里打分的函数也一样修了。
- 修好：`forget` 过、内容还在的，下次整理又收了进来。
- 修好：刚删掉的字，整理之前还能对上。
- 一份内容取不出来，只丢这一份，不再让这一类都查不到。登记写错的，日志里说是哪个插件，别的照常。

多一张表 `search_hidden`，启动时自己建。能直接退回 0.1.0，退回以后上面几条也回去了。

### 0.1.0

从实验室网站后台拆出来，单独成一个仓库。没有数据库升级步骤。

- 新加能力 `search` 和 `search.passages`，别的插件能登记自己的内容。
- 原来那份在用的站点：`eavekit.plugins.search` 改成 `eavekit_search`，自己继承的 `Source` 改名 `VectorSource`，创建时写成 `SearchPlugin(vectors=[…])`。`search_vectors`、`search_indexed` 两张表不变，向量不用重算。

## 动手改

```bash
pip install vendor/*.whl
pip install --find-links vendor -e '.[dev]'
pytest && (cd web && node --test)
```

许可证：[Apache-2.0](LICENSE)。
