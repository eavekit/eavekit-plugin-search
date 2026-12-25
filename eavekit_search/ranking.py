"""从最近的一批里挑出真的相关的，并把几种办法找到的合成一个顺序。

向量检索对任何问题都能排出名次，不相关的也有，所以要有门槛。门槛和模型有关，换模型要重新看。
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from .store import Hit


@dataclass(frozen=True)
class Rule:
    floor: float  # 低于它的不要
    margin: float  # 比最像的那个低这么多以上的不要
    sigma: float = 0  # 要比这批的平均高出几个标准差；一批不到 20 个时不看
    candidates: int = 400  # 粗筛留多少段


def pick(hits: Sequence[Hit], rule: Rule) -> list[Hit]:
    """hits 已按相似度从高到低排好。"""
    if not hits:
        return []
    line = max(rule.floor, hits[0].score - rule.margin)
    if rule.sigma and len(hits) >= 20:
        scores = [h.score for h in hits]
        line = max(line, statistics.fmean(scores) + rule.sigma * statistics.pstdev(scores))
    return [h for h in hits if h.score >= line]


def fuse(lists: Sequence[Sequence[Hit]], k: int = 60) -> list[Hit]:
    """几张名单合一张，按名次加权：不同模型的相似度不能直接比，名次可以。"""
    total: dict[int, float] = {}
    first: dict[int, Hit] = {}
    for hits in lists:
        for rank, h in enumerate(hits):
            total[h.ref] = total.get(h.ref, 0) + 1 / (k + rank)
            first.setdefault(h.ref, h)
    return sorted(first.values(), key=lambda h: -total[h.ref])
