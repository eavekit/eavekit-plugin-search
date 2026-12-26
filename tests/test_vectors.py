"""按意思搜：切段、挑选、合并、存取，以及最小站点能单独跑起来。"""

import asyncio
import importlib
import os
import random
import sys
import threading
import time
from pathlib import Path

import pytest
from eavekit import Host, Kit, fit
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from eavekit_search import Hit, Item, NodeEmbedder, Offline, Rule, SearchPlugin, VectorSource, chunks, embedder, store
from eavekit_search.ranking import fuse, pick


def vec(seed: int) -> bytes:
    r = random.Random(seed)
    return bytes(r.randrange(-127, 128) & 255 for _ in range(64))


def test_chunks():
    text = "今天去太湖采样，风很大。" * 100
    got = chunks(text)
    assert got[0][0] == 0 and sum(got[-1]) == len(text) and all(n <= 400 for _, n in got)
    assert all(text[p:p + n].endswith("。") for p, n in got)
    assert all(b[0] < sum(a) for a, b in zip(got, got[1:], strict=False))  # 有重叠，不漏字
    assert chunks("") == [] and chunks("……\n--\n") == []
    assert len(chunks("字" * 1_000_000)) == 400


def test_pick_and_fuse():
    hits = [Hit(i, s, "m") for i, s in enumerate((0.8, 0.7, 0.5, 0.1))]
    assert [h.ref for h in pick(hits, Rule(0.4, 0.2))] == [0, 1]
    assert pick(hits, Rule(0.9, 0.2)) == [] and pick([], Rule(0, 1)) == []
    many = [Hit(0, 0.9, "m")] + [Hit(i, 0.3, "m") for i in range(1, 40)]
    assert len(pick(many, Rule(0, 1, sigma=2))) == 1
    assert [h.ref for h in fuse([[Hit(1, 1, "a"), Hit(2, 1, "a")], [Hit(2, 0.1, "b"), Hit(3, 0.1, "b")]])][0] == 2


def test_store():
    eng = fit(create_engine(os.environ.get("EAVEKIT_TEST_DB", "sqlite://")))
    store.metadata.drop_all(eng)
    store.metadata.create_all(eng)
    with Session(eng) as db:
        for ref in range(1, 9):
            store.put(db, "doc", ref, [Item("m", vec(ref)), Item("m", vec(100 + ref), 5, 9)], "f", "m")
        got = store.nearest(db, "m", "doc", vec(103), select(store.indexed.c.ref).where(store.indexed.c.ref != 4), 50)
        assert (got[0].ref, got[0].pos, got[0].size) == (3, 5, 9) and got[0].score == pytest.approx(1)
        assert len(got) == 7 and 4 not in {h.ref for h in got}
        assert store.nearest(db, "other", "doc", vec(1), select(store.indexed.c.ref), 50) == []
        store.put(db, "doc", 3, [], "g", "m")
        assert store.fingerprint_of(db, "doc", 3) == "g"
        assert 3 not in {h.ref for h in store.nearest(db, "m", "doc", vec(103), select(store.indexed.c.ref), 50)}


def test_search_needs_one_connection_and_none_while_waiting():
    """站点的连接很少：一次检索最多占一个，等节点算向量时一个也不占。"""
    eng = fit(create_engine(os.environ.get("EAVEKIT_TEST_DB", "sqlite:///file:one?mode=memory&cache=shared&uri=true"),
                            poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=1))

    class Site(Host):
        def engine(self):
            return eng

        def user(self, *perms):
            return Depends(lambda: None)

    class Docs(VectorSource):
        def visible(self, db, user):
            return select(store.indexed.c.ref)

        def present(self, db, user, hits):
            return [h.ref for h in hits]

    class Slow:
        def query(self, q):
            assert eng.pool.checkedout() == 0
            return {"text": vec(1), "image": vec(1)}

    plugin = SearchPlugin(vectors=[Docs("doc")], embedder=Slow())
    store.metadata.drop_all(eng)
    Kit(Site(), [plugin]).prepare()
    with Session(eng) as db:
        plugin.put(db, "doc", 1, "f", [(0, 0, vec(1))])
        db.commit()
        db.execute(select(1))  # 登录之类已经读过库
        assert plugin.search(db, None, "太湖采样", 5)["groups"] == {"doc": [1]}


def test_node_embedder(monkeypatch):
    e = NodeEmbedder()
    with pytest.raises(Offline):
        e.query("太湖")
    assert asyncio.run(e.next("n", 0)) is None and e.online()
    out = []
    t = threading.Thread(target=lambda: out.append(e.query("太湖")))

    async def node():
        t.start()
        ask = await e.next("n", 5)
        assert not e.answer("别的节点", ask["id"], {"text": b"x"})
        assert e.answer("n", ask["id"], {"text": b"x"})

    began = time.monotonic()
    asyncio.run(node())
    t.join()
    assert out == [{"text": b"x"}] and time.monotonic() - began < 2
    assert e.query("太湖") == {"text": b"x"}  # 有缓存
    monkeypatch.setattr(embedder, "WAIT", 0.05)
    with pytest.raises(Offline):
        e.query("没人答")
    assert e._queue == [] and e._open == {}


def test_example_site(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_DB", f"sqlite:///{tmp_path / 'site.db'}")
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    sys.modules.pop("examples.site", None)
    site = importlib.import_module("examples.site")

    class Fake:
        def passages(self, texts):
            return [vec(1 if "水" in t else 2 + len(t)) for t in texts]

        def query(self, q):
            return {"text": vec(1), "image": vec(1)}

    fake = Fake()
    monkeypatch.setattr(site, "models", fake)
    monkeypatch.setattr(site.search.embedder, "models", fake)
    with TestClient(site.app) as c:
        got = c.get("/search/find", params={"q": "thcy"}).json()
        assert [(x["title"], x["extra"]["url"]) for x in got["items"]] == [("太湖采样记录", "/posts/taihu")] and got["names"] == {"article": "文章"}
        r = c.get("/search/similar", params={"q": "去湖边取样"}).json()
        assert r["state"] == "ok" and r["groups"]["articles"][0]["url"] == "/posts/taihu"
        assert "三个点位" in r["groups"]["articles"][0]["snippet"]
