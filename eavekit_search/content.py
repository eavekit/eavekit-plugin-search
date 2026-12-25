"""正文的拼音检索。

正文可能有几十万字，不能像文件名那样逐字存。只给汉字串存两种词，去重后追加在检索词后面：
  1 + 相邻两字的全拼，如「环境」→ 1huanjing；查询的全拼切成音节后按相邻两个音节找，同音字也能命中
  2 + 相邻三字的首字母，如「环境监」→ 2hjj；查询的首字母按相邻三个找
检索词开头的 0py 表示已经带拼音词，后台补建时据此跳过。
"""

import re

from .match import _HAN, Style, _norm, _units, lazy_pinyin
from .terms import _TOKEN

PY_MARK = "0py"
MAX_PY_CHARS = 200_000  # 拼音词的上限；和 terms.MAX_TERMS_CHARS 加起来仍远低于 tsvector 的 1MB
_SYLLABLES: frozenset[str] | None = None
_VOWELS = set("aeiouv")


def syllables() -> frozenset[str]:
    """合法的拼音音节（不带声调），从 pypinyin 已加载的字典里取，约 420 个。"""
    global _SYLLABLES
    if _SYLLABLES is None:
        try:
            from pypinyin import Style
            from pypinyin.pinyin_dict import pinyin_dict
            from pypinyin.style import convert

            out = set()
            for v in pinyin_dict.values():
                for p in v.split(","):
                    out.add(convert(p, Style.NORMAL, strict=True))
            _SYLLABLES = frozenset(x for x in out if x.isascii() and x.isalpha() and x not in {"hm", "m", "n", "ng"})
        except Exception:  # noqa: BLE001  pypinyin 没装时正文不走拼音
            _SYLLABLES = frozenset()
    return _SYLLABLES


def content_terms(*parts: str | None) -> str:
    """正文 → 拼音词（去重）。按汉字串逐段转，不一次把整篇转成列表，省内存。"""
    full: set[str] = set()
    ini: set[str] = set()
    if lazy_pinyin is not None:
        for part in parts:
            for m in _TOKEN.finditer(_norm(part or "")):
                run = m.group(0)
                if len(run) < 2 or not _HAN.match(run):
                    continue
                pys = lazy_pinyin(run, style=Style.NORMAL, errors=lambda x: [""] * len(x))
                if len(pys) != len(run):
                    continue
                for i in range(len(pys) - 1):
                    a, b = pys[i], pys[i + 1]
                    if a.isalpha() and b.isalpha():
                        full.add(f"1{a}{b}")
                    if i + 2 < len(pys):
                        c = pys[i + 2]
                        if a.isalpha() and b.isalpha() and c.isalpha():
                            ini.add(f"2{a[0]}{b[0]}{c[0]}")
    out = " ".join([*sorted(full), *sorted(ini)])
    return out[:MAX_PY_CHARS].rsplit(" ", 1)[0] if len(out) > MAX_PY_CHARS else out


def _split_syllables(run: str) -> list[str] | None:
    """字母串切成音节，切不开返回 None；有几种切法时取音节最少的（xian 当一个音节）。"""
    syl = syllables()
    if not syl:
        return None
    n = len(run)
    best: list[list[str] | None] = [None] * (n + 1)
    best[0] = []
    for i in range(n):
        if best[i] is None:
            continue
        for j in range(i + 1, min(n, i + 6) + 1):
            if run[i:j] in syl and (best[j] is None or len(best[j]) > len(best[i]) + 1):
                best[j] = best[i] + [run[i:j]]
    return best[n]


def content_query(token: str) -> list[str] | None:
    """查询词 → 正文里要同时命中的拼音词；不像拼音（或太短）时返回 None。

    全拼（可以夹汉字）：切成音节，取相邻两个音节，如 huanjing监测 → 1huanjing 1jingjian 1jiance。
    首字母（可以夹汉字）：至少 3 个，取相邻三个，如 hjjc → 2hjj 2jjc。"""
    us = _units(token)
    if not us or not any(k == "abc" for k, _, _ in us):
        return None  # 纯汉字走原来的正文检索
    syls: list[str] | None = []
    for kind, v, py in us:
        if kind == "han":
            syls = syls + [py] if (syls is not None and py) else None
        else:
            parts = _split_syllables(v) if v.isalpha() else None
            syls = syls + parts if (syls is not None and parts) else None
        if syls is None:
            break
    if syls and len(syls) >= 2:
        return list(dict.fromkeys(f"1{a}{b}" for a, b in zip(syls, syls[1:], strict=False)))[:16]
    # 首字母：元音很少、也没有连着的元音才当首字母，免得把打了一半的全拼当缩写
    letters: list[str] = []
    for kind, v, py in us:
        if kind == "han":
            if not py:
                return None
            letters.append(py[0])
        else:
            if not v.isalpha() or sum(c in _VOWELS for c in v) * 4 > len(v) or re.search("[aeiouv]{2}", v):
                return None
            letters.extend(v)
    if len(letters) < 3:
        return None
    return list(dict.fromkeys("2" + "".join(letters[i:i + 3]) for i in range(len(letters) - 2)))[:16]
