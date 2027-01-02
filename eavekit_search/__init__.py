"""检索插件。

- 别的插件登记 Source，这里建索引、按权限找，见 index.py 和 api.py。能力是 search 和 search.passages。
- 关键词和拼音用框架的 eavekit.words。
- 语义搜索：文字和图片变成向量存在自己的表里，问题也变成向量，找最近的。
  搜什么由站点登记的 VectorSource 决定，看不看得到、结果长什么样都由它说了算。
"""

import hashlib
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from eavekit import Command, Plugin, Setting, Task, i18n
from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as _models
from . import store
from .api import Found, Passage, Source, Text
from .chunks import chunks
from .embedder import Embedder, LocalEmbedder, NodeEmbedder, Offline, unpack
from .index import Docs, Passages
from .ranking import Rule, fuse, pick
from .store import Hit, Item
from .text import T

__all__ = ["Embedder", "Found", "Hit", "Item", "LocalEmbedder", "NodeEmbedder", "Offline", "Passage", "Rule", "SearchPlugin", "Source", "Text", "VectorSource",
           "TEXT_RULE", "IMAGE_TEXT_RULE", "IMAGE_RULE", "chunks", "unpack"]

# 两个默认模型的门槛，要调就改这三行，不用重算向量；只想改一个来源就改它的 Source.rules。
# 2026-12-25 用一个实验室网站的 518 个文件、12 个词试出来的，样本少，换了资料或模型要重看：
# - 图片：0.40 会漏掉几张对的，0.375 又混进不相关的；0.38 时库里没有的词仍是 0 张。
# - 图片上认出来的字：不相关的最高到 0.47，比正文容易误中，所以比正文严。
# - 正文：0.45 够用，库里没有的词返回 0 条。
TEXT_RULE = Rule(floor=0.45, margin=0.15)
IMAGE_TEXT_RULE = Rule(floor=0.50, margin=0.15)
IMAGE_RULE = Rule(floor=0.38, margin=0.12, sigma=2, candidates=2000)
_HAN = re.compile(r"[㐀-䶿一-鿿]")  # i18n: 认汉字


@dataclass
class VectorSource:
    """一类能语义搜索的东西，例如文档、照片。站点继承它，写好 visible 和 present。向量由站点算好交进来。"""

    name: str
    # 用哪几种向量找：text 比文字，image 比图片。都写时两边的结果按名次合在一起
    rules: dict[str, Rule] = field(default_factory=lambda: {"text": TEXT_RULE})
    store_as: str = ""  # 向量记在谁名下，几个来源共用一批数据时写成一样的

    def allowed(self, user: Any) -> bool:
        """这个人能不能搜这一类，不能的结果里就没有这一块。"""
        return True

    def visible(self, db: Session, user: Any) -> Any:
        """只选编号的 select：这个人看得到的。权限全靠它，不能漏。"""
        raise NotImplementedError

    def present(self, db: Session, user: Any, hits: list[Hit]) -> list[dict[str, Any]]:
        """命中 → 给前端的内容，顺序不变。hit.pos 和 hit.size 是命中的那段在原文里的位置。"""
        raise NotImplementedError


class NextIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[\w.\-]+$")
    wait: float = Field(default=20, ge=0, le=25)


class AnswerIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[\w.\-]+$")
    id: int
    text: str = Field(default="", max_length=8000)
    image: str = Field(default="", max_length=8000)
    error: str = Field(default="", max_length=300)


class SearchPlugin(Plugin):
    """参数都可以不给，这时只有关键词和拼音。

    sources 是站点自己的内容，插件的内容写在它们自己的 sources 里。
    vectors 是能语义搜索的几类；embedder 不给时交给显卡节点算，站点要有 machine 能力，给 LocalEmbedder 就在本机算。"""

    name = "search"
    title = "检索"
    tags = ("内容", "工具")
    protocol = "0.1"
    version = "0.3.3"
    project = "eavekit/eavekit-plugin-search"
    provides = ("search", "search.passages")
    metadata = store.metadata
    settings = (Setting("semantic_search", T("set.semantic"), True, T("set.semantic.help")),)
    tasks = (Task("search.tidy", "tidy", title=T("task.tidy")),)
    commands = (Command("reindex", "重建全部索引，在后台执行", "reindex"),)  # i18n: 命令行说明

    def __init__(self, sources: Sequence[Source] = (), vectors: Sequence[VectorSource] = (), embedder: Embedder | None = None,
                 text_model: str = _models.TEXT_MODEL, image_model: str = _models.IMAGE_MODEL) -> None:
        self.sources, self.vectors = tuple(sources), tuple(vectors)
        self.embedder = embedder or NodeEmbedder()
        self.by_node = bool(self.vectors) and isinstance(self.embedder, NodeEmbedder)
        self.needs = ("machine",) if self.by_node else ()
        self.polls = ("/worker/embed/next",) if self.by_node else ()
        self.models = {"text": text_model, "image": image_model}
        self._gate = threading.BoundedSemaphore(2)  # 精算占 CPU，同时最多两个

    def setup(self, kit: Any) -> None:
        super().setup(kit)
        self.docs = Docs(kit)
        kit.provide("search", self.docs)
        kit.provide("search.passages", Passages(self.docs))

    def start(self) -> None:
        self.docs.filled = False  # 停用期间新加的和删掉的，再开时补上
        self.docs.sources()  # 有写错的，一开就在日志里说是谁

    def tidy(self, db: Session) -> None:
        self.docs.tidy(db)

    def reindex(self, args: Any) -> None:
        with self.kit.host.session() as db:
            n = self.docs.refill(db, everything=True)
            db.commit()
        print(f"已加入 {n} 项，后台每分钟处理一次")  # i18n: 命令行输出

    # ---------------- 语义搜索：建索引，站点调用 ----------------

    @property
    def models_key(self) -> str:
        return f"{self.models['text']}|{self.models['image']}"

    @staticmethod
    def fingerprint(*parts: str | None) -> str:
        """内容的指纹，内容里影响检索的几部分都传进来。"""
        h = hashlib.sha1()
        for p in parts:
            h.update((p or "").encode("utf-8", "replace") + b"\0")
        return h.hexdigest()

    def enabled(self) -> bool:
        return bool(self.kit.host.setting("semantic_search"))

    def put(self, db: Session, source: str, ref: int, fingerprint: str, texts: Sequence[tuple[int, int, bytes]] = (),
            image: bytes | None = None) -> None:
        """换上一条内容的全部向量。texts 是 (起点, 长度, 向量)。调用方提交。"""
        items = [Item(self.models["text"], v, pos, size) for pos, size, v in texts]
        if image is not None:
            items.append(Item(self.models["image"], image))
        store.put(db, source, ref, items, fingerprint, self.models_key)

    def changed(self, db: Session, source: str, ref: int, fingerprint: str) -> bool:
        """内容可能变了时调用：真变了就删掉旧向量并返回 True，等着重算。调用方提交。"""
        old = store.fingerprint_of(db, source, ref)
        if old is None or old == fingerprint:
            return False
        store.forget(db, source, [ref])
        return True

    def forget(self, db: Session, source: str, refs: Sequence[int]) -> None:
        store.forget(db, source, refs)

    def missing(self, source: str, ref_column: Any) -> Any:
        """筛选条件：还没有用现在的模型算过的。"""
        t = store.indexed.c
        return ~select(t.ref).where(t.source == source, t.ref == ref_column, t.models == self.models_key).exists()

    # ---------------- 语义搜索：查 ----------------

    def search(self, db: Session, user: Any, q: str, limit: int) -> dict[str, Any]:
        """state：ok 搜了；offline 现在没有显卡节点能算；off 设置里关了；skip 这种词不适合语义搜索，例如拼音缩写。"""
        q = " ".join(q.split())
        out: dict[str, Any] = {"q": q, "state": "ok", "groups": {}}
        sources = [s for s in self.vectors if s.allowed(user)]
        if not self.enabled():
            return {**out, "state": "off"}
        if len(_HAN.findall(q)) < 2 or not sources:
            return {**out, "state": "skip"}
        self.kit.host.release(db)  # 等节点的时候不占数据库连接
        try:
            vec = self.embedder.query(q)
        except Offline:
            return {**out, "state": "offline"}
        with self._gate:
            for s in sources:
                visible = s.visible(db, user)
                lists = [pick(store.nearest(db, self.models[kind], s.store_as or s.name, vec[kind], visible, rule.candidates), rule)
                         for kind, rule in s.rules.items()]
                hits = fuse(lists) if len(lists) > 1 else lists[0]
                out["groups"][s.name] = s.present(db, user, hits[:limit])
        return out

    # ---------------- 接口 ----------------

    def routers(self) -> list[APIRouter]:
        host = self.kit.host
        api = APIRouter(prefix="/search", tags=["检索"])  # i18n: 接口文档里用

        @api.get("/find", summary="按关键词和拼音搜")  # i18n: 接口文档里用
        def find(q: str = Query(..., min_length=1, max_length=200), kinds: str = Query("", max_length=1000), limit: int = Query(20, ge=1, le=100),
                 user: Any = host.user(), db: Session = host.db()):
            """kinds 用逗号隔开，不写就是全部。names 是有哪些种类，给页面做筛选。"""
            got = self.docs.find(db, user, q, set(kinds.split(",")) if kinds else None, limit)
            return {"q": q, "names": {k: i18n.local(s.name) for k, (_, s) in self.docs.sources().items()}, "items": got}

        @api.get("/similar", summary="语义搜索")  # i18n: 接口文档里用
        def similar(q: str = Query(..., min_length=1, max_length=100), limit: int = Query(12, ge=1, le=60),
                    user: Any = host.user(), db: Session = host.db()):
            """和关键词检索分开：关键词先出来，这个算好了再补在后面，算不了也不影响前面的。"""
            return self.search(db, user, q, limit)

        if not self.by_node:
            return [api]
        node = APIRouter(prefix="/worker/embed", tags=["处理节点"])  # i18n: 接口文档里用
        embedder = self.embedder

        @node.post("/next")
        async def embed_next(body: NextIn, check: Any = host.machine()):
            """长轮询领一个问题。on 为 false 时功能关着，节点不用装模型，过几分钟再来问。"""
            await run_in_threadpool(check, body.name)
            if not self.enabled():
                return {"on": False}
            return {"on": True, "models": self.models, "ask": await embedder.next(body.name, body.wait)}

        @node.post("/answer")
        async def embed_answer(body: AnswerIn, check: Any = host.machine()):
            await run_in_threadpool(check, body.name)
            result = None
            if not body.error:
                try:
                    result = {"text": unpack(body.text), "image": unpack(body.image)}
                except ValueError as e:
                    raise HTTPException(400, str(e)) from e
            return {"ok": embedder.answer(body.name, body.id, result)}

        return [api, node]
