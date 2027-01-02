"""把问题变成向量。服务器没有显卡，交给来领活的节点；机器够用的站点也可以在本机算。

节点那边一直开着一个长轮询，服务器一有问题就能马上领走。没有节点在线时立刻回 Offline，不让人等。
"""

import asyncio
import base64
import itertools
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Protocol

WAIT = 4.0  # 最多等节点这么久
SEEN_WITHIN = 40.0  # 这么久没有节点来问过，就当都不在线
DIMS = range(16, 4097)


class Offline(Exception):
    """现在算不了向量，退回关键词检索。"""


class Embedder(Protocol):
    def query(self, q: str) -> dict[str, bytes]:
        """返回 {"text": 向量, "image": 向量}，算不了就抛 Offline。"""


class LocalEmbedder:
    """在本机直接算。第一次用要下载并装入模型。"""

    def __init__(self, models: Any) -> None:
        self.models = models

    def query(self, q: str) -> dict[str, bytes]:
        try:
            return self.models.query(q)
        except (ImportError, OSError) as e:
            raise Offline(str(e)) from e


def unpack(data: Any) -> bytes:
    """节点交回的 base64 → int8 向量，格式不对抛 ValueError。"""
    raw = base64.b64decode(str(data or ""), validate=True)
    if len(raw) not in DIMS:
        raise ValueError("向量的长度不对")  # i18n: 回给处理节点
    return raw


@dataclass
class _Ask:
    id: int
    q: str
    by: str = ""
    done: threading.Event = field(default_factory=threading.Event)
    result: dict[str, bytes] | None = None


class NodeEmbedder:
    """排队和等待都在内存里，后台要是单进程。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._queue: list[_Ask] = []
        self._open: dict[int, _Ask] = {}
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self._seen = float("-inf")
        self._cache: OrderedDict[str, dict[str, bytes]] = OrderedDict()

    def online(self) -> bool:
        return time.monotonic() - self._seen < SEEN_WITHIN

    def query(self, q: str) -> dict[str, bytes]:
        with self._lock:
            if hit := self._cache.get(q):
                self._cache.move_to_end(q)
                return hit
            if not self.online():
                raise Offline("没有节点在线")  # i18n: 界面只看状态，不显示这句
            ask = _Ask(next(self._ids), q)
            self._queue.append(ask)
            self._open[ask.id] = ask
            waiters = list(self._waiters)
        for loop, ev in waiters:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:  # 事件循环已经关了
                pass
        ask.done.wait(WAIT)
        with self._lock:
            self._open.pop(ask.id, None)
            if ask in self._queue:
                self._queue.remove(ask)
            if ask.result is None:
                raise Offline("节点没有按时算完")  # i18n: 同上
            self._cache[q] = ask.result
            while len(self._cache) > 256:
                self._cache.popitem(last=False)
        return ask.result

    def clear(self) -> None:
        """换了模型，以前算的不能用了。"""
        with self._lock:
            self._cache.clear()

    # ---------------- 节点那一侧 ----------------

    def _take(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            self._seen = time.monotonic()
            if not self._queue:
                return None
            ask = self._queue.pop(0)
            ask.by = name
            return {"id": ask.id, "q": ask.q}

    async def next(self, name: str, wait: float) -> dict[str, Any] | None:
        """节点来领一个问题，没有就等到有或者超时。"""
        me = (asyncio.get_running_loop(), asyncio.Event())
        deadline = time.monotonic() + wait
        with self._lock:
            self._waiters.add(me)
        try:
            while True:
                me[1].clear()
                got = self._take(name)
                left = deadline - time.monotonic()
                if got or left <= 0:
                    return got
                try:
                    await asyncio.wait_for(me[1].wait(), left)
                except TimeoutError:
                    pass
        finally:
            with self._lock:
                self._waiters.discard(me)

    def answer(self, name: str, ask_id: int, result: dict[str, bytes] | None) -> bool:
        """节点交回结果；result 为 None 表示没算成。"""
        with self._lock:
            ask = self._open.get(ask_id)
            if ask is None or ask.by != name:
                return False
            ask.result = result
        ask.done.set()
        return True
