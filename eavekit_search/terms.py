"""检索用的切词。

服务器只有 2G 内存，不加载分词词典：汉字按「单字 + 相邻两字」切，字母数字按整词（转小写）。
查询用同样的办法切，再要求每个词都命中（AND），效果接近「包含这串字」，
几千到几万份文件的规模下 PostgreSQL 的 GIN 索引就够快。

词只含字母、数字、汉字，用空格隔开，数据库里直接 terms::tsvector / q::tsquery，
不经过 PostgreSQL 的分词器，因此不依赖数据库的 locale，也不需要 zhparser 之类的扩展。
"""

import re
import unicodedata

# 汉字（含扩展 A 区）和日韩常用表意字
_CJK = r"㐀-䶿一-鿿豈-﫿"
_TOKEN = re.compile(rf"[{_CJK}]+|[0-9A-Za-z]+")
_IS_CJK = re.compile(rf"[{_CJK}]")

MAX_TERMS_CHARS = 400_000  # tsvector 上限 1MB，留足余量


def _cjk_terms(run: str) -> list[str]:
    if len(run) == 1:
        return [run]
    return list(run) + [run[i:i + 2] for i in range(len(run) - 1)]


def terms(text: str) -> list[str]:
    """文本 → 词列表（有重复，保持顺序）。"""
    out: list[str] = []
    for m in _TOKEN.finditer(unicodedata.normalize("NFKC", text or "")):
        tok = m.group(0)
        if _IS_CJK.match(tok):
            out.extend(_cjk_terms(tok))
        else:
            out.append(tok.lower())
    return out


def index_text(*parts: str | None) -> str:
    """切好的词用空格连起来。"""
    joined = " ".join(terms(" ".join(p for p in parts if p)))
    return joined[:MAX_TERMS_CHARS]


def query_terms(q: str) -> list[str]:
    """查询 → 必须全部命中的词。汉字串只取相邻两字（单字串取单字），去重。"""
    out: list[str] = []
    for m in _TOKEN.finditer(unicodedata.normalize("NFKC", q or "")):
        tok = m.group(0)
        if _IS_CJK.match(tok):
            out.extend([tok] if len(tok) == 1 else [tok[i:i + 2] for i in range(len(tok) - 1)])
        else:
            out.append(tok.lower())
    return list(dict.fromkeys(out))[:32]


def tsquery(q: str) -> str | None:
    """给 CAST(:q AS tsquery) 用；词里只有字母、数字、汉字，不需要再转义。"""
    ts = query_terms(q)
    return " & ".join(ts) if ts else None
