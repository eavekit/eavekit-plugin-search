"""各处搜索框共用的匹配规则：原字、全拼、首字母、混着打、同音错字、跳字缩写、打错字母。

条数多的在数据库里按这些规则查：把 encode() 的两段结果存成两列，用 pattern() 给的正则去匹配；
人物、地点、项目这些条数不多的，直接在 Python 里用 score() 打分排序。
两边用同一套编码和正则，所以无论在哪个搜索框，打 zs、zhangs、张山都能找到张三。

编码：每个字写成「<字拼音>」，如「环境监测」→ <环huan><境jing><监jian><测ce>；字母数字的拼音就是自己，
标点空格不写进去。查询词转成正则在编码上匹配（规则见 pattern）。
"""

import re
import unicodedata
from functools import lru_cache

try:  # pypinyin 是 pyproject 里的依赖
    from pypinyin import Style, lazy_pinyin
except ImportError:  # pragma: no cover
    Style = None
    lazy_pinyin = None

_CJK = r"㐀-䶿一-鿿豈-﫿"  # 和 terms.py 一致
_HAN = re.compile(rf"[{_CJK}]")
_ALNUM = re.compile(r"[a-z0-9]")
_PY = re.compile(r"[a-z]+")

MAX_UNITS = 24  # 查询太长时只取前面这些字，正则不至于太大
GAP = "(?:<[^>]*>){0,3}"  # 跳字：最多跳过 3 个字


def max_edits(fp: str) -> int:
    """打错几个字母还算像：5 个字母起容 1 处，10 个起容 2 处；对调两个相邻字母算 1 处。"""
    return 0 if len(fp) < 5 else 1 if len(fp) < 10 else 2


def _substr_edits(q: str, s: str, cap: int) -> int:
    """q 和 s 里任意一段的最小编辑距离（插入、删除、替换、相邻对调各算 1），超过 cap 提前返回 cap+1。"""
    m = len(q)
    prev2: list[int] | None = None
    prev = list(range(m + 1))  # s 的空前缀：q 的前 i 个字母全靠插入
    best = prev[m]
    for j in range(1, len(s) + 1):
        cur = [0] * (m + 1)  # 从 s 的任意位置开始都不花钱
        for i in range(1, m + 1):
            cost = 0 if q[i - 1] == s[j - 1] else 1
            v = min(prev[i] + 1, cur[i - 1] + 1, prev[i - 1] + cost)
            if prev2 is not None and i > 1 and q[i - 1] == s[j - 2] and q[i - 2] == s[j - 1]:
                v = min(v, prev2[i - 2] + 1)
            cur[i] = v
        best = min(best, cur[m])
        if best == 0:
            return 0
        prev2, prev = prev, cur
    return best if best <= cap else cap + 1


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


def _chars(text: str) -> list[tuple[str, str]]:
    """文本 → [(字, 拼音)]；汉字转不出拼音时拼音为空，字母数字的拼音是它自己，其他字符丢掉。"""
    text = _norm(text)
    if lazy_pinyin is not None and _HAN.search(text):
        pys = lazy_pinyin(text, style=Style.NORMAL, errors=lambda x: list(x))
        if len(pys) != len(text):  # 正常不会发生；对不齐就逐字转，丢掉上下文读音
            pys = [lazy_pinyin(c, style=Style.NORMAL, errors=lambda x: list(x))[0] for c in text]
    else:
        pys = list(text)
    out = []
    for ch, py in zip(text, pys, strict=True):
        if _HAN.match(ch):
            out.append((ch, py if _PY.fullmatch(py or "") else ""))
        elif _ALNUM.match(ch):
            out.append((ch, ch))
    return out


def encode(name: str, tags: list[str] | None = None) -> tuple[str, str]:
    """文件名和标签 → (name_py, name_fp)。"""
    segs = [s for s in [name, *(tags or [])] if s]
    py, fp = [], []
    for s in segs:
        cs = _chars(s)
        if cs:
            py.append("".join(f"<{c}{p}>" for c, p in cs))
            fp.append("".join(p for _, p in cs))
    return " ".join(py), " ".join(x for x in fp if x)


def _units(token: str) -> list[tuple[str, str]]:
    """查询词 → [('han', 字, 拼音) 或 ('abc', 字母串)]，按出现顺序。"""
    out: list = []
    run = ""
    for ch, py in _chars(token):
        if _HAN.match(ch):
            if run:
                out.append(("abc", run, ""))
                run = ""
            out.append(("han", ch, py))
        else:
            run += ch
    if run:
        out.append(("abc", run, ""))
    return out


def _size(units) -> int:
    return sum(1 if k == "han" else len(v) for k, v, _ in units)


def usable(token: str) -> bool:
    """这个词值得走拼音匹配：有字母且至少两个字符，或者至少两个汉字。纯数字、单个字母或单个汉字不走，噪音太大。"""
    us = _units(token)
    letters = sum(len(v) for k, v, _ in us if k == "abc" and re.search("[a-z]", v))
    hans = sum(1 for k, _, _ in us if k == "han")
    return (letters >= 1 and _size(us) >= 2) or hans >= 2


@lru_cache(maxsize=2048)  # 给一批对象打分时，同一个词要用上千次
def pattern(token: str, gaps: bool = False) -> str | None:
    """查询词 → name_py 上的正则；gaps=True 时允许跳字（只对 4 个字或字母以上的词）。不值得匹配时返回 None。

    只给 PostgreSQL 用。Python 的 re 遇到一串重复的字会反复回退，几秒都算不完，在 Python 里比对用 sounds。"""
    if not usable(token):
        return None
    us = _units(token)
    if gaps and _size(us) < 4:
        gaps = False
    gap = GAP if gaps else ""
    parts: list[str] = []
    budget = MAX_UNITS
    for kind, v, py in us:
        if budget <= 0:
            break
        if kind == "han":
            alt = f"{v}[a-z0-9]*" + (f"|.{py}" if py else "")
            parts.append(f"<(?:{alt})>")
            budget -= 1
            continue
        v = v[:budget]
        budget -= len(v)
        # 第一个字母开一个字；之后每个字母要么接着当前字的拼音，要么结束当前字、从下一个字的拼音开头起
        s = f"<.{v[0]}"
        for ch in v[1:]:
            s += f"(?:{ch}|[a-z0-9]*>{gap}<.{ch})"
        parts.append(s + "[a-z0-9]*>")
    return gap.join(parts) if parts else None


_CELL = re.compile(r"<(.)([a-z0-9]*)>")


@lru_cache(maxsize=2048)
def _steps(token: str) -> tuple[tuple[str, str, bool], ...]:
    """查询词 → 一步一步的 (字, 拼音, 是不是新起一个字)；字母的字是空的。和 pattern 一样最多看 MAX_UNITS 个。"""
    out: list[tuple[str, str, bool]] = []
    for kind, v, py in _units(token):
        out += [(v, py, True)] if kind == "han" else [("", c, i == 0) for i, c in enumerate(v)]
    return tuple(out[:MAX_UNITS])


def sounds(token: str, py: str, gaps: bool = False) -> bool:
    """py 是 encode() 编好的，结果和用 pattern 的正则去找一样。

    逐步往前推，记着每一步能停在哪些地方，所以最多花「步数 × 字数」这么久，不会反复回退。"""
    if not usable(token):
        return False
    steps = _steps(token)
    skip = 3 if gaps and _size(_units(token)) >= 4 else 0
    return any(_walk(steps, _CELL.findall(part), skip) for part in py.split(" ") if part)


def _walk(steps: tuple[tuple[str, str, bool], ...], cells: list[tuple[str, str]], skip: int) -> bool:
    at: set[tuple[int, int]] = set()  # (第几个字, 它的拼音对上了几个字母)
    for n, (ch, py, fresh) in enumerate(steps):
        opens = range(len(cells)) if n == 0 else {j for i, _ in at for j in range(i + 1, min(i + 2 + skip, len(cells)))}
        if ch:
            at = {(j, 0) for j in opens if cells[j][0] == ch or py and cells[j][1] == py}
        else:
            same = set() if fresh else {(i, k + 1) for i, k in at if cells[i][1][k:k + 1] == py}
            at = same | {(j, 1) for j in opens if cells[j][1][:1] == py}
        if not at:
            return False
    return True


@lru_cache(maxsize=2048)
def full_pinyin(text: str) -> str:
    """查询 → 连写全拼（汉字转拼音，字母数字照抄），给相似匹配用。"""
    return "".join(p for _, p in _chars(text))


# ---------------- 条数不多的对象：在 Python 里打分 ----------------
# 分数层级：原字包含 6 > 拼音连续 4 > 跳字 3 > 拼错字母 1，0 = 不匹配。
EXACT, PINYIN, GAPPED, TYPO = 6, 4, 3, 1


def _surname_variants(text: str) -> list[str]:
    """像中文姓名的，按姓氏读音再编一份（曾 zeng、单 shan），输错读音的默认读法也留着。"""
    from .pinyin import COMPOUND, SURNAME

    t = _norm(text).strip()
    if not t or not _HAN.match(t[0]):
        return []
    if t[:2] in COMPOUND:
        head, rest = COMPOUND[t[:2]], t[2:]
        cs = list(zip(t[:2], head, strict=True)) + _chars(rest)
    elif t[0] in SURNAME:
        cs = [(t[0], SURNAME[t[0]])] + _chars(t[1:])
    else:
        return []
    return ["".join(f"<{c}{p}>" for c, p in cs)]


class Keys:
    """一个对象的可搜文字，预先编码好，打分时不再重复转拼音。names=True 表示这些是人名，按姓氏读音多编一份。"""

    __slots__ = ("plain", "py", "fp")

    def __init__(self, *texts: str | None, names: bool = False):
        ts = [t for t in texts if t]
        self.plain = [_norm(t) for t in ts]
        self.py, self.fp = [], []
        for t in ts:
            cs = _chars(t)
            if cs:
                self.py.append("".join(f"<{c}{p}>" for c, p in cs))
                self.fp.append("".join(p for _, p in cs))
            if names:
                self.py.extend(_surname_variants(t))


def _token_score(tok: str, k: Keys, typo: bool) -> int:
    t = _norm(tok)
    if any(t in p for p in k.plain):
        return EXACT
    if any(sounds(tok, s) for s in k.py):
        return PINYIN
    if any(sounds(tok, s, gaps=True) for s in k.py):
        return GAPPED
    if typo:
        fp = full_pinyin(tok)
        cap = max_edits(fp)
        if cap and re.search("[a-z]", fp) and any(_substr_edits(fp, s, cap) <= cap for s in k.fp):
            return TYPO
    return 0


def tokens(q: str) -> list[str]:
    return [t for t in (q or "").replace("，", " ").replace(",", " ").split() if t][:8]


def score(q: str, keys: Keys, typo: bool = True, any_word: bool = False) -> int:
    """查询和一个对象的匹配分；多个词（空格隔开）要同时满足，分数取最低的那个词。
    any_word=True：命中任意一个词就算，分数是各词分数之和，命中的词越多越靠前。统一搜索里的人物、地点这些「相关」用它。"""
    toks = tokens(q)
    if not toks:
        return 0
    if any_word and len(toks) > 1:
        return sum(_token_score(tok, keys, False) for tok in toks)
    worst = EXACT
    for tok in toks:
        s = _token_score(tok, keys, typo and len(toks) == 1)
        if not s:
            return 0
        worst = min(worst, s)
    return worst


def rank(items, q: str, keys_of, limit: int | None = None, typo: bool = True, any_word: bool = False) -> list:
    """按匹配分排序（同分保持原顺序）。拼错字母的只在没有更好的结果时才出现，和网盘一致。"""
    scored = [(score(q, keys_of(x), typo=False, any_word=any_word), i, x) for i, x in enumerate(items)]
    hits = [s for s in scored if s[0]]
    if not hits and typo:
        hits = [(TYPO, i, x) for i, x in enumerate(items) if score(q, keys_of(x), typo=True) == TYPO]
    hits.sort(key=lambda s: (-s[0], s[1]))
    out = [x for _, _, x in hits]
    return out[:limit] if limit else out


@lru_cache(maxsize=20000)
def keys(*texts: str | None, names: bool = False) -> Keys:
    """Keys 的缓存版：同样的文字只转一次拼音。"""
    return Keys(*texts, names=names)


def match_ids(db, stmt, q: str, names: bool = False, limit: int | None = None, typo: bool = True,
              any_word: bool = False) -> list:
    """stmt 选出 (id, 文字1, 文字2…)，按 q 打分，返回排好序的 id。给条数不多的表用（人物、地点、项目、会议……）。"""
    rows = db.execute(stmt).all()
    hit = rank(rows, q, lambda r: keys(*(str(x) if x is not None else None for x in r[1:]), names=names), limit, typo, any_word)
    return [r[0] for r in hit]


def order_by_ids(ids: list, col):
    """按 match_ids 给的顺序排：case(id → 序号)。"""
    from sqlalchemy import case

    return case({v: i for i, v in enumerate(ids)}, value=col, else_=len(ids)) if ids else col
