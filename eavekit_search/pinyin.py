"""成员搜索用的拼音：@ 提及和各处选人框按全拼、缩拼（首字母）找人。

- 按姓名算：真实姓名和显示名（昵称）各算一份，去重。
- 多音字姓氏（单、曾、解、仇、区、查……）按姓氏读音；同时保留字典默认读音的一份，
  输错读音（如把「曾」打成 ceng）也能搜到。
- 输出每个名字的音节列表，如 [["shan", "xue", "mei"], ["dan", "xue", "mei"]]；前端按音节前缀匹配，
  所以 shanxuemei、sxm、shanxm、xuemei 都能搜到（规则见前端 src/people.js）。
- 非汉字（英文、数字）原样转成小写作为一个音节。
"""

from functools import lru_cache

try:  # pypinyin 是 pyproject 里的依赖；万一没装，搜索退回只按原文
    from pypinyin import Style, lazy_pinyin
except ImportError:  # pragma: no cover
    lazy_pinyin = None

# 复姓（按两个字算一个姓）
COMPOUND = {
    "欧阳": ["ou", "yang"], "司马": ["si", "ma"], "上官": ["shang", "guan"], "诸葛": ["zhu", "ge"],
    "东方": ["dong", "fang"], "皇甫": ["huang", "fu"], "尉迟": ["yu", "chi"], "万俟": ["mo", "qi"],
    "长孙": ["zhang", "sun"], "令狐": ["ling", "hu"], "慕容": ["mu", "rong"], "宇文": ["yu", "wen"],
    "司徒": ["si", "tu"], "夏侯": ["xia", "hou"], "公孙": ["gong", "sun"], "澹台": ["tan", "tai"],
    "单于": ["chan", "yu"], "轩辕": ["xuan", "yuan"], "端木": ["duan", "mu"], "呼延": ["hu", "yan"],
}
# 做姓时读音和字典默认不同（或常被读错）的字
SURNAME = {
    "单": "shan", "曾": "zeng", "解": "xie", "仇": "qiu", "区": "ou", "查": "zha", "朴": "piao", "乐": "yue",
    "盖": "ge", "缪": "miao", "翟": "zhai", "覃": "qin", "种": "chong", "繁": "po", "召": "shao", "秘": "bi",
    "隗": "wei", "冼": "xian", "洗": "xian", "员": "yun", "句": "gou", "能": "nai", "祭": "zhai", "谌": "chen",
    "褚": "chu", "卜": "bu", "牟": "mou", "宁": "ning", "华": "hua", "任": "ren", "沈": "shen", "柏": "bai",
    "贾": "jia", "曲": "qu", "葛": "ge", "纪": "ji", "尉": "wei", "都": "du", "藏": "zang", "臧": "zang",
    "孙": "sun", "强": "qiang", "邪": "ye", "宿": "su", "过": "guo", "折": "she", "相": "xiang", "那": "na",
    "瞿": "qu", "郇": "huan", "眭": "sui", "蕃": "pi", "朝": "chao", "车": "che", "薄": "bo", "粘": "nian",
}


def _is_han(ch: str) -> bool:
    return "一" <= ch <= "鿿"


def _default(text: str) -> list[str]:
    if lazy_pinyin is None:
        return [text.lower()] if text else []
    out = []
    for s in lazy_pinyin(text, style=Style.NORMAL, errors=lambda x: [x]):
        s = s.strip().lower()
        if s:
            out.append(s)
    return out


@lru_cache(maxsize=4096)
def syllables(name: str) -> tuple[tuple[str, ...], ...]:
    """一个名字的音节列表（可能有几种读法）。不含汉字的名字返回空。"""
    name = (name or "").strip()
    if not name or not any(_is_han(c) for c in name):
        return ()
    base = _default(name)
    alts = [base]
    # 只有像中文姓名的（以汉字开头）才按姓氏读
    if _is_han(name[0]):
        if name[:2] in COMPOUND:
            alts.insert(0, COMPOUND[name[:2]] + _default(name[2:]))
        elif name[0] in SURNAME:
            alts.insert(0, [SURNAME[name[0]]] + _default(name[1:]))
    seen, out = set(), []
    for a in alts:
        t = tuple(a)
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return tuple(out)


def person_keys(*names: str) -> list[list[str]]:
    """几个名字（真实姓名、昵称）的全部读法，去重。"""
    seen, out = set(), []
    for n in names:
        for t in syllables(n or ""):
            if t not in seen:
                seen.add(t)
                out.append(list(t))
    return out
