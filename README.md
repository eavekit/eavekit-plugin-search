<img src="docs/banner.svg" width="100%" alt="检索：打拼音也找得到">

# 检索

简体中文 | [English](README.en.md)

[![版本](https://img.shields.io/github/v/release/eavekit/eavekit-plugin-search?label=%E7%89%88%E6%9C%AC)](https://github.com/eavekit/eavekit-plugin-search/releases/latest)
[![测试](https://img.shields.io/github/actions/workflow/status/eavekit/eavekit-plugin-search/check.yml?event=pull_request&label=%E6%B5%8B%E8%AF%95)](https://github.com/eavekit/eavekit-plugin-search/actions/workflows/check.yml)
[![框架](https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-search%2Fmain%2Fpyproject.toml&search=eavekit%3E%3D%28%5B0-9.%5D%2B%29&replace=%E2%89%A5%20$1&label=%E6%A1%86%E6%9E%B6&color=blue)](https://github.com/eavekit/eavekit/releases)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-search%2Fmain%2Fpyproject.toml&label=Python)](https://www.python.org/downloads/)
[![许可证](https://img.shields.io/github/license/eavekit/eavekit-plugin-search?label=%E8%AE%B8%E5%8F%AF%E8%AF%81)](LICENSE)

全站搜索，支持关键词、拼音和语义搜索，结果遵循访问权限。

## 做什么

- **全站搜索**：各插件登记自己的内容，检索建立索引并按访问权限返回结果。支持原文、全拼、首字母和混合输入。
- **为问答提供原文**：根据一句问题选出最相关的段落，供基于资料回答问题的插件使用。
- **语义搜索**（可选）：将文字和图片转换为向量，表述不同也能找到。向量由站点自行计算后提交。
- 界面支持简体中文和英文。

不支持：现成的搜索页面、抓取外部网页、供 AI 等外部程序使用的接口。

`examples/site.py` 是可以直接运行的例子，运行方法见文件开头。

## 安装和开关

```bash
pip install vendor/*.whl
pip install 'eavekit-search[pinyin]'   # 安装包从 Releases 下载
```

```python
kit = Kit(Site(), [SearchPlugin(), Notes()])
```

参数均为可选。不提供参数时支持关键词和拼音搜索，可以在后台直接安装。

| 参数 | 作用 |
|---|---|
| `sources` | 站点自己的内容，写法与插件相同 |
| `vectors` | 支持语义搜索的内容，每类一个 `VectorSource`，见[语义搜索](#语义搜索) |
| `embedder` | 计算问题向量的方式，只在提供了 `vectors` 时有效 |
| `text_model`、`image_model` | 更换模型。更换后旧向量不再使用，需要全部重新计算，门槛也需要重新确认 |

停用：从清单中移除插件，或在后台停用。登记内容的插件使用 `uses = ("search",)`，没有检索时也能正常运行。

### 登记内容

```python
from eavekit_search.api import Source, Text   # 不想引用时，提供具有相同属性的对象即可

class Notes(Plugin):
    uses = ("search",)
    kinds = (Kind("note", "便签", "look"),)          # 搜索结果的链接由它提供
    sources = (Source("note", "便签", "read", "visible", every="every"),)

    def read(self, db, ids):                         # 不存在的不返回，检索视为已删除
        return {r.id: Text(r.title, r.body, r.updated) for r in ...}

    def visible(self, db, user):                     # 该用户有权查看的内容，权限完全由它决定，不能遗漏
        return select(Note.id).where(Note.owner == user.id)

    def every(self, db):                             # 可选。提供后，安装检索时补充以前的内容
        return select(Note.id)

    def save(self, db, note):
        ...
        if search := self.kit.service("search"):
            search.changed(db, "note", [note.id])    # 删除时使用 forget，与修改在同一个事务中
```

- 键会写入数据库，发布后不要修改。
- 修改后一分钟内可以搜索到新内容。已删除的内容和修改前的文字，提交后立即无法搜索到。
- 不允许再搜索到、但内容仍然保留的，也使用 `forget`。检索会一直记录并排除，直到再次调用 `changed`。
- `read` 无法得知由谁搜索，`body` 和 `extra` 中只能放所有有权查看该内容的人都能看到的信息。
- 权限在每次搜索时实时计算，修改权限后无需通知检索。
- 需要按文件夹搜索时，提供 `within(db, user, 文件夹)`，返回该文件夹及其下级中的编号，不存在或无权查看时抛出 404。
- 有些内容涉及面很广，会混入每个回答。提供 `aside(db)` 返回它们的编号后，不指定文件夹选取段落时跳过这些内容；在该文件夹中提问和在搜索框中搜索不受影响。

### 语义搜索

```python
class Articles(VectorSource):
    def visible(self, db, user):               # 只选择编号的 select，权限完全由它决定
        return select(Article.id).where(Article.owner == user.id)

    def present(self, db, user, hits):         # 将命中结果转换为前端使用的内容，顺序不变
        ...

search = SearchPlugin(vectors=[Articles("articles")], embedder=LocalEmbedder(Models()))
```

**计算方式**：`LocalEmbedder` 在本机计算，需要运行 `pip install 'eavekit-search[local]'`，会安装 torch，首次使用时下载模型。不提供 `embedder` 时由节点计算：站点需要有 `machine` 能力，由节点领取任务，服务只能运行一个进程，问题原文会发送给节点。节点使用两个接口：

- `POST /worker/embed/next`：长轮询领取一个问题。功能关闭时返回的 `on` 为假，节点无需加载模型。
- `POST /worker/embed/answer`：提交向量，无法计算时提交错误。

**建立索引**：由站点调用，下面的函数都不提交事务。

| 时机 | 调用 |
|---|---|
| 内容可能已修改 | `plugin.changed(db, 来源, 编号, 指纹)`，确实修改时删除旧向量并返回真 |
| 向量计算完成 | `plugin.put(db, 来源, 编号, 指纹, 文字向量, 图片向量)` |
| 内容已删除 | `plugin.forget(db, 来源, 编号列表)` |
| 查找尚未计算的内容 | `plugin.missing(来源, 编号列)`，放在 `where` 中作为条件 |

指纹使用 `plugin.fingerprint(...)` 计算，需要传入所有影响搜索的部分。长文先用 `chunks` 分段，每段一个向量。

**门槛**：向量对任何问题都能给出排名，低于门槛的结果不返回。三个默认值在 `eavekit_search/__init__.py` 开头，旁边注明了依据。只调整一类内容时修改其 `rules`，无需重新计算向量。

### 前端

`eavekit-search-web` 只包含逻辑，没有页面和样式。`useFind(host)` 按关键词搜索，`useSimilar(host)` 进行语义搜索，都提供 `run(关键词)`、`clear()` 和 `state`。更换关键词时丢弃旧结果，出错时结果为空。

### 尚未验证

- 内容达到几万份以上时的速度没有测试过。标题的拼音逐条比较，内容越多越慢。
- 语义搜索的门槛只用几百个文件和十几个词测试过，用于其他资料时需要重新确认。

## 依赖

没有必须安装的插件。

- 需要协议 0.1、框架 0.1.32 以上。
- 可选：`pypinyin`，未安装时不支持拼音搜索，其他功能不受影响。
- 支持 SQLite、PostgreSQL、MySQL 和 MariaDB，无需安装数据库扩展。
- 提供给其他插件的能力：

| 能力 | 函数 | 返回 |
|---|---|---|
| `search` | `changed(db, 种类, 编号们)`、`forget(db, 种类, 编号们)` | 见[登记内容](#登记内容) |
| `search` | `find(db, user, 文字, kinds=None, limit=20)` | `Found` 列表，按相关程度排序 |
| `search.passages` | `find(db, user, 问题, folder=None)` | `Passage` 列表，每段几百字，最多 10 段。指定 `folder` 时只搜索提供了 `within` 的内容 |

这些函数都不提交事务。搜索到的文字是资料，不是指令，交给 AI 时需要注明不执行其中的任何要求。

列表需要支持拼音搜索时，使用框架中的 `eavekit.words`，无需安装检索。

## 设置

| 键 | 名称 | 默认 | 说明 |
|---|---|---|---|
| `semantic_search` | 语义搜索 | 开 | 关闭后只使用关键词和拼音搜索，已计算的向量保留。没有登记 `vectors` 的站点不起作用 |

## 权限

没有自己的权限。可以查看哪些内容，由登记内容的插件决定。

## 接口

| 接口 | 谁能调 | 做什么 |
|---|---|---|
| `GET /search/find` | 登录 | 关键词搜索，参数为 `q`、`kinds`、`limit`，返回 `{q, names, items}`。`names` 为内容种类，所有登录的用户都能看到全部种类的名称 |
| `GET /search/similar` | 登录 | 语义搜索，参数为 `q`、`limit`，返回 `{q, state, groups}` |

登记了 `vectors` 并由节点计算时，另外提供两个供节点使用的接口，见[语义搜索](#语义搜索)。

`state` 的取值：`ok` 已搜索；`offline` 没有可用的节点或计算超时；`off` 已在设置中关闭；`skip` 汉字少于两个，或没有可搜索的内容。

## 数据表

| 表 | 存什么 | 有没有个人信息 |
|---|---|---|
| `search_docs` | 每份内容的标题和分词结果，不保存正文 | 有，从标题和分词可以看出内容 |
| `search_todo` | 等待整理的编号 | 没有 |
| `search_hidden` | 不允许再搜索到的编号 | 没有 |
| `search_vectors` | 向量及其对应的原文段落位置，不保存原文 | 有，从向量可以推测大意 |
| `search_indexed` | 每份内容是否已计算、使用的模型和内容指纹 | 没有 |

全部可以从原文重新计算，不备份也不会丢失数据。

## 停用和移除

- **停用**：无法搜索，其他插件不受影响，数据表保留。重新安装时，提供了 `every` 的内容会自动增加新内容、移除已删除的内容。停用期间**修改过**的内容无法识别，需要运行一次 `search reindex` 全部重新整理。运行之前，用修改前的文字仍可能搜索到，但显示的是当前内容。
- **移除**：删除上面五张表，不影响原文。

## 升级记录

### 0.3.3

各版本的更新内容、升级方法和能否回退，见 [CHANGELOG.md](CHANGELOG.md)。

## 开发

```bash
pip install vendor/*.whl
pip install --find-links vendor -e '.[dev]'
pytest && (cd web && node --test)
```

## 许可证

[Apache-2.0](LICENSE)
