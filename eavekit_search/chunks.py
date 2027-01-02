"""长文切成段，一段算一个向量。"""

import re

SIZE = 400  # 一段大约多少字，模型最多看 512 个
OVERLAP = 60  # 相邻两段重叠一点，免得一句话正好被切开
MAX_CHUNKS = 400  # 一份文件最多多少段，太长的只算前面
_BREAK = re.compile(r"[。！？；\n]|[.!?;](?=\s)")
_WORD = re.compile(r"[㐀-䶿一-鿿A-Za-z0-9]")  # i18n: 认汉字


def chunks(text: str) -> list[tuple[int, int]]:
    """返回每段的起点和长度，尽量在句子结束的地方断开。几乎没有字的段不要。"""
    out: list[tuple[int, int]] = []
    start, n = 0, len(text or "")
    while start < n and len(out) < MAX_CHUNKS:
        end = min(n, start + SIZE)
        if end < n:
            cuts = [m.end() for m in _BREAK.finditer(text, start + SIZE // 2, end)]
            end = cuts[-1] if cuts else end
        if len(_WORD.findall(text, start, end)) >= 8:
            out.append((start, end - start))
        if end >= n:
            break
        start = max(end - OVERLAP, start + 1)
    return out
