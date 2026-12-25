"""别的插件登记的内容：记下哪些变了，稍后取来切词，查的时候再核对权限。

不存正文，只存切好的词和一份转成小写的标题，正文每次向登记的一方要。所以查到的总是现在的样子，不会给出已经改掉的话。
"""

import logging
import math
import re
from collections.abc import Collection, Iterable, Iterator
from typing import Any

from fastapi import HTTPException
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Index, Integer, String, Table, Text, and_, case, cast, delete, func, insert, or_, select, true
from sqlalchemy.dialects.postgresql import TSQUERY, TSVECTOR
from sqlalchemy.orm import Session

from . import content, match, terms
from .api import Found, Passage, Source
from .store import metadata

log = logging.getLogger("eavekit.search")
BATCH = 100  # 一次取几份来整理
SNIPPET = 160
MAX_BYTES = 900_000  # tsvector 最多 1 MB，留一点余量
MAX_WORD = 200  # 太长的多半是编码过的数据，存进去也没人搜，tsvector 也不收

docs = Table(
    "search_docs", metadata,
    Column("kind", String(64), primary_key=True),
    Column("ref", BigInteger, primary_key=True, autoincrement=False),
    Column("title", String(500), nullable=False),  # 转成小写的，排序用
    Column("title_py", Text, nullable=False),  # 标题的拼音，写法见 match.py
    Column("terms", Text().with_variant(TSVECTOR(), "postgresql"), nullable=False),  # 切好的词，前后都有空格
    Column("at", DateTime(timezone=True)),
    Index("ix_search_docs_terms", "terms", postgresql_using="gin").ddl_if(dialect="postgresql"),
)
todo = Table(  # 等着整理的。同一份可以有好几行，取的时候只算一次，这样两边同时说也不会互相等
    "search_todo", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("kind", String(64), nullable=False, index=True),
    Column("ref", BigInteger, nullable=False),
)
hidden = Table(  # 说过 forget 的，哪怕内容还在也不收，直到再说一次 changed。同一份可以有好几行
    "search_hidden", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("kind", String(64), nullable=False),
    Column("ref", BigInteger, nullable=False),
    Index("ix_search_hidden_ref", "kind", "ref"),
)
SHOWN = ~select(hidden.c.id).where(hidden.c.kind == docs.c.kind, hidden.c.ref == docs.c.ref).exists()


def _words(title: str, body: str) -> str:
    """要存的词，去重。先放原文的，拼音的放后面，装不下时先丢它。"""
    out, size = [], 0
    for w in dict.fromkeys([*terms.terms(title), *terms.terms(body), *content.content_terms(title, body).split()]):
        size += len(w.encode()) + 1
        if size > MAX_BYTES:
            break
        if len(w) <= MAX_WORD:
            out.append(w)
    return f" {' '.join(out)} "


def _has(db: Session, words: Iterable[str]) -> Any:
    """这几个词都有。词里只有字母、数字和汉字，不用转义。"""
    if db.get_bind().dialect.name == "postgresql":
        return docs.c.terms.bool_op("@@")(cast(" & ".join(words), TSQUERY))
    return and_(true(), *(docs.c.terms.like(f"% {w} %") for w in words))


def _sounds(db: Session, token: str) -> Any:
    """标题的拼音对不对得上，能跳字。SQLite 自己没有正则，Python 的又会卡住，所以换成 match.sounds。"""
    if db.get_bind().dialect.name == "postgresql":
        return docs.c.title_py.regexp_match(match.pattern(token, gaps=True))
    here = db.connection()
    if not here.info.get("eavekit_sounds"):
        here.connection.driver_connection.create_function("eavekit_sounds", 2, lambda q, py: match.sounds(q, py, gaps=True), deterministic=True)
        here.info["eavekit_sounds"] = True
    return func.eavekit_sounds(token, docs.c.title_py, type_=Boolean)


def _points(tokens: Iterable[str], x: Any) -> int:
    """拿现在的样子再对一遍，规则和 _ways 一样。有一个词对不上就是 0。

    在请求里算，所以长正文不转拼音，只靠正文拼音对上的，等整理完再给。"""
    title, py, total = match._norm(x.title), match.encode((x.title or "")[:500])[0], 0
    text = f"{title} {match._norm(x.body)}"
    spelt = set(content.content_terms(text).split()) if len(text) < 20_000 else set()
    for t in tokens:
        words, spelled = [w for w in terms.query_terms(t) if len(w) <= MAX_WORD], content.content_query(t)
        sound = match.sounds(t, py, gaps=True)
        if not (sound or words and all(w in text for w in words) or spelled and spelt.issuperset(spelled)):
            if words or spelled or match.usable(t):
                return 0
            continue
        total += 4 if match._norm(t).strip() in title else 3 if sound else 1
    return total


def _ways(db: Session, token: str) -> tuple[Any, Any] | None:
    """一个词怎么算命中，和命中了值几分：标题里有原字的最靠前，再是标题的拼音，最后是正文。"""
    ways, plain = [], match._norm(token).strip()
    title = docs.c.title.contains(plain, autoescape=True)
    if words := [w for w in terms.query_terms(token) if len(w) <= MAX_WORD]:
        ways.append(_has(db, words))
    if spelled := content.content_query(token):
        ways.append(_has(db, spelled))
    sound = _sounds(db, token) if match.usable(token) else None
    if sound is not None:
        ways.append(sound)
    if not ways:
        return None
    points = [(title, 4)] + ([(sound, 3)] if sound is not None else [])
    return or_(*ways), case(*points, else_=1)


def _snippet(body: str, tokens: Iterable[str]) -> str:
    """命中的那一处前后，找不到原字的，例如打的是拼音，就给开头。"""
    low = body.lower()
    here = min((i for t in tokens if (i := low.find(t.lower())) >= 0), default=0)
    start = max(0, here - SNIPPET // 4)
    return " ".join(body[start:start + SNIPPET].split())


class Docs:
    """search 能力。sources 每次现问，插件随时可能被关掉。"""

    def __init__(self, kit: Any) -> None:
        self.kit, self.filled = kit, False
        self._told: set[str] = set()

    def sources(self) -> dict[str, tuple[Any, Source]]:
        """一家写错了只丢它的，不能让别的也查不了。"""
        out: dict[str, tuple[Any, Source]] = {}
        for p in self.kit.live():
            some = getattr(p, "sources", None)
            for s in some if isinstance(some, list | tuple) else ():
                if not all(hasattr(s, x) for x in ("key", "name", "read", "visible")):
                    self._tell(f"插件 {p.name} 的 sources 里有一项不是登记给检索的内容，跳过")
                elif s.key in out:
                    self._tell(f"插件 {out[s.key][0].name} 和 {p.name} 都登记了 {s.key}，只用前一个")
                else:
                    out[s.key] = (p, s)
        return out

    def _tell(self, what: str) -> None:
        if what not in self._told:
            self._told.add(what)
            log.error(what)

    def call(self, owner: Any, fn: Any, *args: Any) -> Any:
        return self.kit.method(owner, fn)(*args)

    def read(self, db: Session, kind: str, p: Any, s: Source, ids: Collection[int]) -> dict[int, Any]:
        """现在的样子。整批取出错就一份一份来，只丢坏的那几份。"""
        if not ids:
            return {}
        try:
            with db.begin_nested():
                return dict(self.call(p, s.read, db, ids))
        except Exception:
            if len(ids) == 1:
                log.exception("取 %s %s 时出错，先跳过它", kind, *ids)
                return {}
        out: dict[int, Any] = {}
        for i in ids:
            out |= self.read(db, kind, p, s, [i])
        return out

    # ---------------- 建索引 ----------------

    def changed(self, db: Session, kind: str, ids: Collection[int]) -> None:
        if kind not in self.sources():
            return log.error("没有插件登记过 %s，它的内容不进检索", kind)
        self._each(db, delete(hidden), hidden, kind, ids)
        self._queue(db, kind, ids)

    def forget(self, db: Session, kind: str, ids: Collection[int]) -> None:
        self._each(db, delete(docs), docs, kind, ids)
        self._queue(db, kind, ids, hidden)
        self._queue(db, kind, ids)  # 正好在整理它的那一次可能又写回来，所以再看一遍。内容真没了的，那时把上面这行也清掉

    @staticmethod
    def _each(db: Session, stmt: Any, table: Table, kind: str, ids: Collection[int]) -> None:
        ids = list(ids)
        for i in range(0, len(ids), 500):
            db.execute(stmt.where(table.c.kind == kind, table.c.ref.in_(ids[i:i + 500])))

    def _queue(self, db: Session, kind: str, ids: Collection[int], table: Table = todo) -> None:
        if rows := [{"kind": kind, "ref": i} for i in dict.fromkeys(ids)]:
            db.execute(insert(table), rows)

    def refill(self, db: Session, everything: bool = False) -> int:
        """能列出全部编号的，少了的补上，多出来的去掉。everything 是全都重新整理。返回排上了几份，调用方提交。"""
        n = 0
        for kind, (p, s) in self.sources().items():
            have = set(db.scalars(select(docs.c.ref).where(docs.c.kind == kind)))
            every = set(db.scalars(self.call(p, s.every, db))) if getattr(s, "every", None) else None
            want = have | (every or set()) if everything else set() if every is None else have ^ every
            want -= set(db.scalars(select(hidden.c.ref).where(hidden.c.kind == kind)))
            self._queue(db, kind, sorted(want))
            n += len(want)
        return n

    def tidy(self, db: Session) -> None:
        """定时任务：把变了的取来重新切词。一种内容出错不耽误别的，出错的那份排到后面，下次再试。"""
        if not self.filled:
            self.filled = True
            try:
                self.refill(db)
                db.commit()
            except Exception:
                log.exception("补以前的内容时出错，重启后再试")
                db.rollback()
        for kind, (p, s) in self.sources().items():
            last = db.scalar(select(func.max(todo.c.id)).where(todo.c.kind == kind)) or 0
            size = BATCH
            while rows := db.execute(select(todo.c.id, todo.c.ref).where(todo.c.kind == kind, todo.c.id <= last).order_by(todo.c.id).limit(size)).all():
                done = delete(todo).where(todo.c.id.in_([r.id for r in rows]))
                try:
                    self._take(db, kind, p, s, {r.ref for r in rows})
                    db.execute(done)
                    db.commit()
                except Exception:
                    db.rollback()
                    if len(rows) > 1:
                        size = 1  # 一份一份来，找出是哪一份
                        continue
                    log.exception("整理 %s %s 时出错，下次再试", kind, rows[0].ref)
                    self._queue(db, kind, [rows[0].ref])
                    db.execute(delete(todo).where(todo.c.kind == kind, todo.c.ref == rows[0].ref, todo.c.id <= last))
                    db.commit()
                    size = BATCH

    def _take(self, db: Session, kind: str, p: Any, s: Source, ids: set[int]) -> None:
        got = self.call(p, s.read, db, ids)
        db.execute(delete(docs).where(docs.c.kind == kind, docs.c.ref.in_(ids)))
        self._each(db, delete(hidden), hidden, kind, ids - got.keys())
        no = set(db.scalars(select(hidden.c.ref).where(hidden.c.kind == kind, hidden.c.ref.in_(ids))))
        rows = []
        for i, x in got.items():
            if i in ids - no:
                title, body = (x.title or "").replace("\0", ""), x.body or ""
                rows.append({"kind": kind, "ref": i, "title": match._norm(title)[:500], "title_py": match.encode(title[:500])[0], "terms": _words(title, body), "at": x.at})
        if rows:
            db.execute(insert(docs), rows)

    # ---------------- 查 ----------------

    def find(self, db: Session, user: Any, text: str, kinds: Collection[str] | None = None, limit: int = 20) -> list[Found]:
        tokens = match.tokens(text[:200])
        ways = [w for t in tokens if (w := _ways(db, t))]
        if not ways or limit < 1:
            return []
        points = sum((w[1] for w in ways[1:]), ways[0][1]).label("points")
        out: list[Found] = []
        for kind, (p, s) in self.sources().items():
            if kinds is not None and kind not in kinds:
                continue
            stmt = select(docs.c.ref, points).where(docs.c.kind == kind, SHOWN, *(w[0] for w in ways))
            try:
                with db.begin_nested():
                    stmt = stmt.where(docs.c.ref.in_(self.call(p, s.visible, db, user)))
                    # 多取几份：刚删掉还没整理的，下面会去掉
                    rows = db.execute(stmt.order_by(points.desc(), docs.c.at.desc().nulls_last(), docs.c.ref.desc()).limit(limit + 10)).all()
            except Exception:
                log.exception("在 %s 里查时出错，先跳过它", kind)
                continue
            score = {r.ref: r.points for r in rows}
            texts = self.read(db, kind, p, s, list(score))
            # 改过还没整理的，索引里是老词，拿现在的样子再对一遍，不然删掉的字还能对上
            for i in set(db.scalars(select(todo.c.ref).where(todo.c.kind == kind, todo.c.ref.in_(score)))) & texts.keys():
                score[i] = _points(tokens, texts[i])
            links = self.links(db, user, kind, texts)
            out += [Found(kind, i, x.title, _snippet(x.body or "", tokens), links[i], x.at, score[i], getattr(x, "extra", None) or {})
                    for i in score if score[i] and i in links and (x := texts.get(i))]
        out.sort(key=lambda f: (-f.score, -(f.at.timestamp() if f.at else 0)))
        return out[:limit]

    def links(self, db: Session, user: Any, kind: str, ids: Iterable[int]) -> dict[int, str]:
        """对象种类那边给的链接。那边说看不到的不在里面；没有登记对象种类的，链接是空的。"""
        return {i: "" if x.gone else x.link for i, x in self.kit.look(db, user, kind, ids).items()}


# 问句里不含信息的说法，先去掉再切词
_FILLER = re.compile(
    r"请问|请帮我|帮我|告诉我|我想知道|有没有|是不是|能不能|为什么|什么时候|什么|怎么样|怎么|如何|哪些|哪个|哪里|哪一|"
    r"多少|几个|是谁|谁是|关于|以及|还有|我们|你们|他们|咱们|这个|那个|这些|那些|一下|分别|可以|需要|目前|现在|"
    r"[吗呢吧啊呀的了是在和与及或有被把对从到为]")
MAX_WORDS, MAX_DOCS = 24, 24  # 最多用几个词，细看几份
CHUNK, OVERLAP = 600, 120
MAX_PASSAGES, PER_DOC = 10, 3
KEEP = 0.35  # 得分低于最高分的这个比例就不要了，免得凑数


def _pieces(text: str) -> Iterator[str]:
    """切成几百字一段，前后略有重叠，尽量断在换行或句号上。"""
    text = re.sub(r"[ \t　]+", " ", re.sub(r"\s*\n\s*", "\n", text)).strip()
    start = 0
    while start < len(text):
        end = min(start + CHUNK, len(text))
        if end < len(text) and (cut := max(text.rfind("\n", start + CHUNK // 2, end), text.rfind("。", start + CHUNK // 2, end))) > 0:
            end = cut + 1
        yield text[start:end].strip()
        if end >= len(text):
            return
        start = end - OVERLAP


class Passages:
    """search.passages 能力。不要求每个词都有：问句里总有对不上的，少见的词分量重，挑出几份再挑段落。"""

    def __init__(self, found: Docs) -> None:
        self.docs = found

    def find(self, db: Session, user: Any, question: str, folder: int | None = None) -> list[Passage]:
        words = (terms.query_terms(_FILLER.sub(" ", question)) or terms.query_terms(question))[:MAX_WORDS]
        words = [w for w in words if len(w) <= MAX_WORD]
        sources, total, refused, there = self.docs.sources(), 0, None, False
        hits: dict[str, list[tuple[str, int]]] = {w: [] for w in words}
        for kind, (p, s) in sources.items() if words else ():
            stmt = select(docs.c.ref).where(docs.c.kind == kind, SHOWN)
            if folder is not None:
                if not (within := getattr(s, "within", None)):
                    continue
                try:
                    stmt = stmt.where(docs.c.ref.in_(self.docs.call(p, within, db, user, folder)))
                except HTTPException as e:  # 没有这个文件夹，或者看不到。别的内容里可能有
                    refused = e
                    continue
            there = True
            try:
                with db.begin_nested():
                    stmt = stmt.where(docs.c.ref.in_(self.docs.call(p, s.visible, db, user)))
                    got = {w: db.scalars(stmt.where(_has(db, [w]))).all() for w in words}
                    total += db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
            except Exception:
                log.exception("在 %s 里挑段落时出错，先跳过它", kind)
                continue
            for w, ids in got.items():
                hits[w] += [(kind, i) for i in ids]
        if refused and not there:
            raise refused
        weight = {w: math.log(1 + total / len(got)) for w, got in hits.items() if got}
        score: dict[tuple[str, int], float] = {}
        for w, v in weight.items():
            for x in hits[w]:
                score[x] = score.get(x, 0) + v
        top = sorted(score, key=lambda x: (-score[x], x[0], -x[1]))[:MAX_DOCS]
        out: list[tuple[float, Passage]] = []
        for kind in dict.fromkeys(k for k, _ in top):
            p, s = sources[kind]
            ids = [i for k, i in top if k == kind]
            links = self.docs.links(db, user, kind, ids)
            for i, x in self.docs.read(db, kind, p, s, ids).items():
                if i in links:
                    out += self._best(kind, i, x, links[i], weight)
        out.sort(key=lambda x: -x[0])
        return [p for v, p in out[:MAX_PASSAGES] if v >= KEEP * out[0][0]]

    @staticmethod
    def _best(kind: str, i: int, x: Any, link: str, weight: dict[str, float]) -> list[tuple[float, Passage]]:
        name = match._norm(x.title)
        bonus = sum(v for w, v in weight.items() if w in name)  # 标题对得上的，里面的段落更可信
        got = []
        for text in list(_pieces(x.body or "")) or [x.title]:
            low = match._norm(text)
            v = sum(v * (1 + 0.1 * min(low.count(w) - 1, 5)) for w, v in weight.items() if w in low)
            if v or bonus:
                got.append((v + 0.5 * bonus, Passage(kind, i, x.title, text, link, getattr(x, "extra", None) or {})))
        return sorted(got, key=lambda g: -g[0])[:PER_DOC]
