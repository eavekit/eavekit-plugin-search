"""向量存取。不需要 pgvector 之类的扩展，也不用 numpy，2G 内存的服务器就能跑。

每个向量存两份：vec 是压成 int8 的向量，算准确的相似度；sig 只留每一维的正负号，用来粗筛。
查的时候数据库先按 sig 差几位挑出最近的几百个，再在 Python 里用 vec 精算排序。几十万段以内都够快。

不存原文，只存这一段在原文里的位置，摘要由数据来源自己取，所以这里不会多出一份资料内容。
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import BigInteger, Column, DateTime, Float, Index, Integer, LargeBinary, MetaData, String, Table, Text, cast, delete, func, insert, select
from sqlalchemy.dialects.postgresql import BIT
from sqlalchemy.orm import Session

metadata = MetaData()
_Bits = Text().with_variant(BIT(varying=True), "postgresql")

vectors = Table(
    "search_vectors", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("space", String(120), nullable=False),  # 模型的名字，换了模型的向量互相不能比
    Column("source", String(32), nullable=False),
    Column("ref", BigInteger, nullable=False),  # 数据来源里的编号
    Column("pos", Integer, nullable=False, server_default="0"),  # 在原文里的起点和长度，长度 0 表示名称或整张图
    Column("size", Integer, nullable=False, server_default="0"),
    Column("sig", _Bits, nullable=False),
    Column("vec", LargeBinary, nullable=False),
    Column("norm", Float, nullable=False),
    Index("ix_search_vectors_ref", "source", "ref"),
)
indexed = Table(
    "search_indexed", metadata,
    Column("source", String(32), primary_key=True),
    Column("ref", BigInteger, primary_key=True, autoincrement=False),
    Column("fingerprint", String(64), nullable=False),  # 内容的指纹，变了就要重算
    Column("models", String(300), nullable=False),  # 用哪几个模型算的，换了模型要重算
    Column("at", DateTime(timezone=True), server_default=func.now()),
)


@dataclass(frozen=True)
class Item:
    space: str
    vec: bytes  # int8
    pos: int = 0
    size: int = 0


@dataclass
class Hit:
    ref: int
    score: float  # 余弦相似度
    space: str
    pos: int = 0
    size: int = 0


def signature(vec: bytes) -> str:
    """每一维的正负号，'0' 和 '1' 组成的串。"""
    return "".join("1" if b < 128 else "0" for b in vec)


def _norm(vec: bytes) -> float:
    v = memoryview(vec).cast("b")
    return math.sqrt(math.sumprod(v, v)) or 1.0


def forget(db: Session, source: str, refs: Sequence[int]) -> None:
    """删掉这几条的向量，内容变了或删除时用。调用方提交。"""
    for t in (vectors, indexed):
        db.execute(delete(t).where(t.c.source == source, t.c.ref.in_(list(refs))))


def put(db: Session, source: str, ref: int, items: Sequence[Item], fingerprint: str, models: str) -> None:
    """换上这一条的全部向量。没有向量也记下来，免得反复排队。调用方提交。"""
    forget(db, source, [ref])
    if items:
        db.execute(insert(vectors), [{"space": i.space, "source": source, "ref": ref, "pos": i.pos, "size": i.size,
                                      "sig": signature(i.vec), "vec": i.vec, "norm": _norm(i.vec)} for i in items])
    db.execute(insert(indexed).values(source=source, ref=ref, fingerprint=fingerprint, models=models))


def fingerprint_of(db: Session, source: str, ref: int) -> str | None:
    return db.scalar(select(indexed.c.fingerprint).where(indexed.c.source == source, indexed.c.ref == ref))


def nearest(db: Session, space: str, source: str, query: bytes, visible: Any, candidates: int) -> list[Hit]:
    """visible 是一个只选编号的 select，看不到的在数据库里就排除，不会先算出来再丢。

    返回每个编号最像的那一段，按相似度从高到低。"""
    v = vectors.c
    stmt = select(v.ref, v.pos, v.size, v.vec, v.norm).where(v.space == space, v.source == source, v.ref.in_(visible))
    sig = signature(query)
    if db.get_bind().dialect.name == "postgresql":
        # 几种取向量的写法里这个最省：排序只看 sig，精算只取前面几百条
        dist = func.bit_count(v.sig.op("#")(cast(sig, BIT(varying=True))))
        rows = db.execute(stmt.order_by(dist).limit(candidates)).all()
    else:  # SQLite 没有按位比较，数据量小，在 Python 里数
        q = int(sig, 2)
        got = db.execute(stmt.add_columns(v.sig)).all()
        got.sort(key=lambda r: (int(r.sig, 2) ^ q).bit_count())
        rows = got[:candidates]
    qv, qn = memoryview(query).cast("b"), _norm(query)
    best: dict[int, Hit] = {}
    for r in rows:
        if len(r.vec) != len(query):
            continue
        s = math.sumprod(qv, memoryview(r.vec).cast("b")) / (qn * r.norm)
        if r.ref not in best or s > best[r.ref].score:
            best[r.ref] = Hit(r.ref, s, space, r.pos, r.size)
    return sorted(best.values(), key=lambda h: -h.score)
