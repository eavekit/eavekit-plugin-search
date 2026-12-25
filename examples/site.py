"""最小的站点：一个 FastAPI 程序加检索插件，没有登录，文章从 Markdown 文件读，默认用 SQLite。

在仓库里跑起来：
  pip install vendor/*.whl && pip install --find-links vendor -e '.[dev]' uvicorn
  uvicorn examples.site:app
  curl -G http://127.0.0.1:8000/search/find --data-urlencode q=thcy            # 关键词、全拼、首字母
  curl -G http://127.0.0.1:8000/search/similar --data-urlencode q=去湖边取水样   # 按意思搜，没装模型时回 offline

换成 PostgreSQL：SITE_DB=postgresql+psycopg://用户:密码@主机/库名
要在本机按意思搜，再装 pip install -e '.[local]'，第一次用会下载模型。
"""

import os
from contextlib import asynccontextmanager
from pathlib import Path

from eavekit import Host, Kit
from fastapi import Depends, FastAPI
from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine, select
from sqlalchemy.orm import Session

from eavekit_search import LocalEmbedder, SearchPlugin, Source, VectorSource, chunks
from eavekit_search import Text as Doc
from eavekit_search.models import Models

HERE = Path(__file__).parent
engine = create_engine(os.environ.get("SITE_DB", "sqlite:///site.db"))
meta = MetaData()
articles = Table("articles", meta, Column("id", Integer, primary_key=True), Column("slug", String(100), unique=True),
                 Column("title", String(200)), Column("body", Text))


class Me:
    id = 1  # 插件只用这个编号


ME = Me()


class Site(Host):
    """站点告诉框架：数据库在哪、来的人是谁。已有的后台把自己的函数填进来就行。"""

    def engine(self):
        return engine

    def session(self):
        return Session(engine)

    def db(self):
        def get():
            with Session(engine) as db:
                yield db

        return Depends(get)

    def user(self, *perms: str):
        return Depends(lambda: ME)  # 有登录的站点在这里认人，没权限抛 403

    def can(self, user, perm: str) -> bool:
        return True


def seen(db, user):
    return select(articles.c.id)  # 草稿之类看不到的在这里排除


def read(db, ids):
    return {r.id: Doc(r.title, r.body, extra={"url": f"/posts/{r.slug}"}) for r in db.execute(select(articles).where(articles.c.id.in_(ids)))}


class ByMeaning(VectorSource):
    def visible(self, db, user):
        return seen(db, user)

    def present(self, db, user, hits):
        rows = {r.id: r for r in db.execute(select(articles).where(articles.c.id.in_([h.ref for h in hits])))}
        return [{"id": h.ref, "title": rows[h.ref].title, "url": f"/posts/{rows[h.ref].slug}",
                 "snippet": rows[h.ref].body[h.pos:h.pos + 80]} for h in hits if h.ref in rows]


models = Models()
search = SearchPlugin([Source("article", "文章", read, seen)], [ByMeaning("articles")], LocalEmbedder(models))
kit = Kit(Site(), [search])


def sync(db: Session) -> None:
    """文件和库对一遍：新加的、改了的、删了的都跟上，并告诉检索。"""
    files = {f.stem: f.read_text("utf-8") for f in (HERE / "posts").glob("*.md")}
    have = {r.slug: r.id for r in db.execute(select(articles.c.slug, articles.c.id))}
    if gone := [have[s] for s in have.keys() - files.keys()]:
        db.execute(articles.delete().where(articles.c.id.in_(gone)))
        kit.service("search").forget(db, "article", gone)
        search.forget(db, "articles", gone)
    for slug, text in files.items():
        title, _, body = text.partition("\n")
        row = {"slug": slug, "title": title.lstrip("# ").strip(), "body": body.strip()}
        if slug in have:
            db.execute(articles.update().where(articles.c.slug == slug).values(**row))
            search.changed(db, "articles", have[slug], search.fingerprint(row["title"], row["body"]))
        else:
            have[slug] = db.execute(articles.insert().values(**row)).inserted_primary_key[0]
        kit.service("search").changed(db, "article", [have[slug]])
    db.commit()


def index(db: Session) -> None:
    """给还没有向量的文章算向量。没装模型就跳过，关键词检索不受影响。"""
    for r in db.execute(select(articles).where(search.missing("articles", articles.c.id))).all():
        spans = [(0, 0, r.title), *((p, n, r.body[p:p + n]) for p, n in chunks(r.body))]
        try:
            vecs = models.passages([t for _, _, t in spans])
        except (ImportError, OSError):
            return
        search.put(db, "articles", r.id, search.fingerprint(r.title, r.body), [(p, n, v) for (p, n, _), v in zip(spans, vecs, strict=True)])
        db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    meta.create_all(engine)
    kit.prepare()
    kit.start()
    with Session(engine) as db:
        sync(db)
        index(db)
        search.tidy(db)  # 平时由框架每分钟跑一次，这里等不及
    yield
    kit.stop()


app = FastAPI(lifespan=lifespan)
app.include_router(kit.router())
