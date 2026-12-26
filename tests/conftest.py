import pytest
from eavekit import Kind, Plugin, Shown, testing
from fastapi import HTTPException
from sqlalchemy import Boolean, Column, Integer, MetaData, String, Table, delete, insert, select, update
from sqlalchemy import Text as LongText

from eavekit_search import SearchPlugin
from eavekit_search.api import Source, Text

meta = MetaData()
notes = Table("notes_items", meta, Column("id", Integer, primary_key=True), Column("title", String(200)), Column("body", LongText), Column("owner", Integer),
              Column("folder", Integer), Column("draft", Boolean, default=False))


class Notes(Plugin):
    """登记自己内容的插件。只有本人看得到自己的。"""

    name = "notes"
    title = "便签"
    protocol = "0.1"
    metadata = meta
    uses = ("search",)
    kinds = (Kind("note", "便签", "look"),)
    sources = (Source("note", "便签", "read", "visible", every="every", within="within", aside="aside"),)
    bad = None  # 读到这个编号就出错

    def look(self, db, user, ids):
        return {r.id: Shown(r.title, f"/notes/{r.id}") for r in db.execute(select(notes).where(notes.c.id.in_(ids), notes.c.owner == user.id))}

    def read(self, db, ids):
        if self.bad in ids:
            raise RuntimeError("坏的")
        return {r.id: Text(r.title, r.body, extra={"folder": r.folder}) for r in db.execute(select(notes).where(notes.c.id.in_(ids), ~notes.c.draft))}

    def visible(self, db, user):
        return select(notes.c.id).where(notes.c.owner == user.id)

    def every(self, db):
        return select(notes.c.id).where(~notes.c.draft)

    def within(self, db, user, folder):
        if folder == 404:
            raise HTTPException(404, "没有这个文件夹")
        return select(notes.c.id).where(notes.c.folder == folder)

    def aside(self, db):
        return select(notes.c.id).where(notes.c.folder == 7)

    def write(self, db, title, body="", owner=1, folder=1, id=None):
        row = {"title": title, "body": body, "owner": owner, "folder": folder}
        if id is None:
            id = db.execute(insert(notes).values(**row, draft=False)).inserted_primary_key[0]
        else:
            db.execute(update(notes).where(notes.c.id == id).values(**row))
        self.kit.service("search").changed(db, "note", [id])
        return id

    def drop(self, db, id):
        db.execute(delete(notes).where(notes.c.id == id))
        self.kit.service("search").forget(db, "note", [id])


@pytest.fixture
def lab(tmp_path):
    with testing.lab(tmp_path, SearchPlugin(), Notes()) as it:
        it.search, it.notes = it.kit.plugins
        yield it


@pytest.fixture
def db(lab):
    with lab.site.session() as it:
        yield it
