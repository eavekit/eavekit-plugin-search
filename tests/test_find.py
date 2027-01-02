"""别的插件登记的内容：建索引、按权限找、挑段落。"""

import time

import pytest
from conftest import notes
from eavekit import Kit, check, i18n
from eavekit.testing import Me
from eavekit.words import match
from fastapi import HTTPException
from sqlalchemy import insert, select, update

from eavekit_search import SearchPlugin
from eavekit_search.index import _words, docs, hidden, todo


def titles(lab, db, q, user=1, **more):
    return [f.title for f in lab.kit.service("search").find(db, Me(user), q, **more)]


def test_by_words_and_sound(lab, db):
    for title, body in (("太湖采样记录", "三个点位都取了水样，回来测总磷。"), ("经费说明", "太湖项目的经费。"), ("English notes", "Hello World")):
        lab.notes.write(db, title, body)
    db.commit()
    assert titles(lab, db, "太湖") == []  # 还没整理
    lab.search.tidy(db)
    assert titles(lab, db, "太湖") == ["太湖采样记录", "经费说明"]  # 标题里有的在前
    for q in ("thcy", "taihu采样", "总磷", "zonglin", "太湖 水样"):
        assert titles(lab, db, q)[:1] == ["太湖采样记录"], q
    assert titles(lab, db, "hello") == ["English notes"]
    for q in ("没有的", "太湖 没有的", "%", "_", "'", "& |", "", "!!"):
        assert titles(lab, db, q) == [], q
    got = lab.kit.service("search").find(db, Me(1), "总磷")[0]
    assert "总磷" in got.snippet and got.link == f"/notes/{got.id}" and got.extra == {"folder": 1} and got.kind == "note"
    assert titles(lab, db, "太湖", limit=1) == ["太湖采样记录"] and titles(lab, db, "太湖", kinds=["别的"]) == []


def test_only_what_this_person_may_see(lab, db):
    mine, theirs = lab.notes.write(db, "我的太湖"), lab.notes.write(db, "别人的太湖", owner=2)
    db.commit()
    lab.search.tidy(db)
    assert titles(lab, db, "太湖") == ["我的太湖"] and titles(lab, db, "太湖", 2) == ["别人的太湖"]
    assert [p.title for p in lab.kit.service("search.passages").find(db, Me(1), "太湖在哪")] == ["我的太湖"]
    db.execute(update(notes).where(notes.c.id == mine).values(owner=2))  # 换了主人，没告诉检索，也马上照新的算
    assert titles(lab, db, "太湖") == [] and len(titles(lab, db, "太湖", 2)) == 2 and theirs


def test_change_and_forget(lab, db):
    a = lab.notes.write(db, "老题目", "苹果")
    db.commit()
    lab.search.tidy(db)
    lab.notes.write(db, "新题目", "香蕉", id=a)
    db.commit()
    lab.search.tidy(db)
    assert titles(lab, db, "苹果") == [] and titles(lab, db, "香蕉") == ["新题目"]
    lab.notes.drop(db, a)
    db.commit()
    assert titles(lab, db, "香蕉") == [] and db.scalars(select(docs.c.ref)).all() == []
    lab.search.tidy(db)
    assert db.scalars(select(todo.c.id)).all() == []


def test_forget_wins_over_a_tidy_in_progress(lab, db):
    """取走以后、写回之前删掉的：写回来了，下一次也会去掉。"""
    a = lab.notes.write(db, "太湖")
    db.commit()
    lab.search.tidy(db)
    lab.notes.drop(db, a)
    db.execute(insert(docs).values(kind="note", ref=a, title="太湖", title_py="", terms=_words("太湖", "")))
    db.commit()
    assert titles(lab, db, "太湖") == []
    lab.search.tidy(db)
    assert db.scalars(select(docs.c.ref)).all() == []


def test_nothing_is_committed_for_the_caller(lab, db):
    it = lab.kit.service("search")
    with check.no_commit(db):
        it.changed(db, "note", [1, 1, 2])
        it.forget(db, "note", [3])
        it.find(db, Me(1), "太湖")
    db.rollback()
    assert db.scalars(select(todo.c.id)).all() == []


def test_unknown_kind_does_not_stop_the_work(lab, db, caplog):
    lab.kit.service("search").changed(db, "别的", [1])
    assert "没有插件登记过" in caplog.text and db.scalars(select(todo.c.id)).all() == []


def test_one_bad_does_not_hold_the_rest(lab, db, caplog):
    ids = [lab.notes.write(db, f"太湖{i}") for i in range(4)]
    db.commit()
    lab.notes.bad = ids[1]
    lab.search.tidy(db)
    assert len(db.scalars(select(docs.c.ref)).all()) == 3 and db.scalars(select(todo.c.ref)).all() == [ids[1]] and "坏的" in caplog.text
    lab.notes.bad = None
    lab.search.tidy(db)
    assert len(titles(lab, db, "太湖")) == 4 and db.scalars(select(todo.c.ref)).all() == []


def test_what_was_there_before(lab, db):
    """装检索以前就有的补上；停用期间删掉的去掉。"""
    db.execute(insert(notes).values(title="早就有的太湖", body="", owner=1, folder=1, draft=False))
    db.execute(insert(notes).values(title="草稿太湖", body="", owner=1, folder=1, draft=True))
    db.commit()
    lab.search.tidy(db)
    assert titles(lab, db, "太湖") == ["早就有的太湖"]
    db.execute(notes.delete())
    db.commit()
    lab.kit.stop()
    lab.kit.start()
    lab.search.tidy(db)
    assert db.scalars(select(docs.c.ref)).all() == []


def test_reindex(lab, db, capsys):
    a = lab.notes.write(db, "太湖")
    db.commit()
    lab.search.tidy(db)
    db.execute(update(docs).values(title_py="旧写法"))
    db.commit()
    db.close()
    lab.search.reindex(None)
    assert "1 项" in capsys.readouterr().out
    lab.search.tidy(db)
    assert db.scalar(select(docs.c.title_py).where(docs.c.ref == a)).startswith("<太tai>")


def test_a_source_that_fails_is_skipped(lab, db, monkeypatch, caplog):
    lab.notes.write(db, "太湖")
    db.commit()
    lab.search.tidy(db)
    monkeypatch.setattr(lab.notes, "visible", lambda db, user: 1 / 0)
    assert titles(lab, db, "太湖") == [] and "先跳过它" in caplog.text


def test_odd_text(lab, db):
    lab.notes.write(db, "", "")
    lab.notes.write(db, "很长" * 80, "a" * 5000 + " 太湖 " + "".join(chr(0x4E00 + i % 20000) + chr(0x4E00 + i * 7 % 20000) for i in range(300_000)))
    db.commit()
    lab.search.tidy(db)
    assert len(titles(lab, db, "太湖")) == 1 and db.scalars(select(todo.c.id)).all() == []
    assert titles(lab, db, "a" * 300) == []


def test_passages(lab, db):
    lab.notes.write(db, "采样规程", "第一段讲安全。" * 60 + "\n采样以后水样要在四度冷藏，二十四小时内测总磷。\n" + "别的事情。" * 100)
    lab.notes.write(db, "食堂菜单", "周一吃鱼。", folder=2)
    lab.notes.write(db, "只有标题的水样")
    db.commit()
    lab.search.tidy(db)
    find = lab.kit.service("search.passages").find
    got = find(db, Me(1), "请问水样要怎么冷藏？")
    assert "四度冷藏" in got[0].text and len(got[0].text) <= 620 and got[0].link.startswith("/notes/") and got[0].extra == {"folder": 1}
    assert find(db, Me(1), "周一吃什么", folder=1) == [] and find(db, Me(1), "周一吃什么", folder=2)[0].title == "食堂菜单"
    assert find(db, Me(1), "量子引力") == [] and find(db, Me(1), "？") == []
    with pytest.raises(HTTPException):
        find(db, Me(1), "水样", folder=404)


def test_routes(lab, db):
    lab.notes.write(db, "太湖")
    db.commit()
    lab.search.tidy(db)
    db.close()
    assert lab.client().get("/search/find", params={"q": "太湖"}).status_code == 401
    got = lab.client("").get("/search/find", params={"q": "太湖", "kinds": "note"}).json()
    assert [x["title"] for x in got["items"]] == ["太湖"] and got["names"] == {"note": "便签"}
    assert lab.client("", 2).get("/search/find", params={"q": "太湖"}).json()["items"] == []
    assert lab.client("").get("/search/similar", params={"q": "太湖"}).json()["state"] == "skip"  # 没有登记向量的
    assert lab.client("").post("/worker/embed/next", json={"name": "n"}).status_code == 404


def test_it_works_alone(lab):
    assert Kit(lab.site, [SearchPlugin()]).router()


@pytest.mark.parametrize("title,q", [
    ("a " * 100, "a" * 10 + "b"), ("1" * 200, "1" * 16 + "x"), ("啊" * 200, "a" * 23 + "b"), ("安昂" * 100, "ang" * 7 + "x"),
    ("啊" * 200, "啊" * 20 + "哦"),
])
def test_repeats_do_not_hang(lab, db, title, q):
    lab.notes.write(db, title)
    db.commit()
    lab.search.tidy(db)
    began = time.monotonic()
    assert titles(lab, db, q) == [] and match.score(q, match.Keys(title), typo=False) == 0
    assert time.monotonic() - began < 1


def test_forgotten_stays_out_while_the_content_is_still_there(lab, db):
    a = lab.notes.write(db, "太湖口令")
    db.commit()
    lab.search.tidy(db)
    lab.kit.service("search").forget(db, "note", [a])
    db.commit()
    for _ in range(2):  # 整理、重启、全部重来，都不收回来
        lab.search.tidy(db)
        lab.search.docs.refill(db, everything=True)
        db.commit()
        lab.search.start()
        assert titles(lab, db, "太湖") == [] and lab.kit.service("search.passages").find(db, Me(1), "太湖") == []
    lab.kit.service("search").changed(db, "note", [a])
    db.commit()
    lab.search.tidy(db)
    assert titles(lab, db, "太湖") == ["太湖口令"]


def test_words_just_taken_out_no_longer_match(lab, db):
    a = lab.notes.write(db, "值班表 小明", "口令是芝麻开门，每天换")
    db.commit()
    lab.search.tidy(db)
    lab.notes.write(db, "值班表", "每天换", id=a)
    db.commit()  # 还没整理
    for q in ("芝麻", "zhima开门", "小明", "xiaoming"):
        assert titles(lab, db, q) == [], q
    assert lab.kit.service("search.passages").find(db, Me(1), "芝麻开门") == []
    got = lab.kit.service("search").find(db, Me(1), "每天")
    assert [(f.title, f.score) for f in got] == [("值班表", 1)] and titles(lab, db, "zbb") == ["值班表"]


def test_one_that_cannot_be_read_only_loses_itself(lab, db, caplog):
    ids = [lab.notes.write(db, f"太湖{i}", "太湖水样") for i in range(3)]
    db.commit()
    lab.search.tidy(db)
    lab.notes.bad = ids[1]
    assert sorted(titles(lab, db, "太湖")) == ["太湖0", "太湖2"] and "先跳过它" in caplog.text
    assert {p.title for p in lab.kit.service("search.passages").find(db, Me(1), "太湖水样")} == {"太湖0", "太湖2"}


def test_a_wrong_or_repeated_registration_does_not_stop_others(lab, db, caplog):
    lab.notes.write(db, "太湖")
    db.commit()
    lab.search.tidy(db)
    lab.search.sources = ("不是登记的", type("S", (), {"key": "note", "name": "撞了", "read": None, "visible": None}))
    assert titles(lab, db, "太湖") == [] and "都登记了 note" in caplog.text and "跳过" in caplog.text
    lab.search.sources = "abc"
    assert titles(lab, db, "太湖") == ["太湖"]


def test_a_folder_seen_by_one_kind_is_enough(lab, db):
    """文件夹在哪种内容里都没有才是 404。"""
    with pytest.raises(HTTPException):
        lab.kit.service("search.passages").find(db, Me(1), "太湖", folder=404)
    assert lab.kit.service("search.passages").find(db, Me(1), "太湖", folder=9) == []


def test_a_moment_unreadable_does_not_lift_the_ban(lab, db):
    a = lab.notes.write(db, "太湖口令")
    db.commit()
    lab.search.tidy(db)
    lab.kit.service("search").forget(db, "note", [a])
    db.commit()
    read, lab.notes.read = lab.notes.read, lambda db, ids: {}
    lab.search.tidy(db)
    lab.notes.read = read
    lab.search.docs.refill(db, everything=True)
    db.commit()
    lab.search.tidy(db)
    assert titles(lab, db, "太湖") == [] and db.scalars(select(hidden.c.ref)).all() == [a]
    lab.notes.drop(db, a)
    db.commit()
    lab.search.tidy(db)
    assert db.scalars(select(hidden.c.ref)).all() == []  # 真的没了才清


def test_some_are_put_aside(lab, db):
    lab.notes.write(db, "素材说明", "太湖的标志用在哪里都行。", folder=7)
    lab.notes.write(db, "采样规程", "太湖采样要带冰盒。")
    db.commit()
    lab.search.tidy(db)
    find = lab.kit.service("search.passages").find
    assert [p.title for p in find(db, Me(1), "太湖")] == ["采样规程"] and [p.title for p in find(db, Me(1), "太湖", folder=7)] == ["素材说明"]
    assert set(titles(lab, db, "太湖")) == {"素材说明", "采样规程"}


def test_a_failing_aside_only_loses_its_own(lab, db, monkeypatch, caplog):
    lab.notes.write(db, "太湖")
    db.commit()
    lab.search.tidy(db)
    monkeypatch.setattr(lab.notes, "aside", lambda db: 1 / 0)
    find = lab.kit.service("search.passages").find
    assert find(db, Me(1), "太湖") == [] and "先跳过它" in caplog.text and find(db, Me(1), "太湖", folder=1)[0].title == "太湖"


def test_names_in_english(lab):
    lab.site.languages = ("zh-CN", "en")
    assert [i18n.local(x.name, "en") for x in lab.kit.settings] == ["Semantic search"]
