"""算向量的模型：文字用 bge，图片和找图片的问题用 Chinese-CLIP。显卡节点和单机都用这一份。

只依赖 torch、transformers 和 Pillow，用到时才导入。节点程序可以整份抄过去用，抄了的，这里改了要跟着改。
"""

import threading
from pathlib import Path
from typing import Any

TEXT_MODEL = "BAAI/bge-small-zh-v1.5"
IMAGE_MODEL = "OFA-Sys/chinese-clip-vit-base-patch16"
# bge 要求查询前面加这一句，被查的内容不加
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："  # i18n: 模型要的前缀
BATCH = 32


def pack(vec: Any) -> bytes:
    """一个浮点向量 → int8。按最大的那一维放大到 127，方向不变，相似度几乎不受影响。"""
    top = float(vec.abs().max()) or 1.0
    return (vec * (127.0 / top)).round().clamp(-127, 127).cpu().char().numpy().tobytes()


def _features(out: Any) -> Any:
    # transformers 5 起返回一个对象，之前直接是张量
    return getattr(out, "pooler_output", out)


class Models:
    """模型用到哪个装哪个。锁按批放开：给一篇长文算向量时，中间来了查询最多等一批。"""

    def __init__(self, cache_dir: str | Path | None = None, text: str = TEXT_MODEL, image: str = IMAGE_MODEL) -> None:
        self.cache = str(cache_dir) if cache_dir else None
        self.text_name, self.image_name = text, image
        self.lock = threading.Lock()
        self._text: tuple[Any, Any] | None = None
        self._image: tuple[Any, Any] | None = None

    @property
    def device(self) -> str:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"

    def _load_text(self) -> tuple[Any, Any]:
        if self._text is None:
            from transformers import AutoModel, AutoTokenizer

            tok = AutoTokenizer.from_pretrained(self.text_name, cache_dir=self.cache)
            self._text = (AutoModel.from_pretrained(self.text_name, cache_dir=self.cache).to(self.device).eval(), tok)
        return self._text

    def _load_image(self) -> tuple[Any, Any]:
        if self._image is None:
            from transformers import ChineseCLIPModel, ChineseCLIPProcessor

            proc = ChineseCLIPProcessor.from_pretrained(self.image_name, cache_dir=self.cache)
            model = ChineseCLIPModel.from_pretrained(self.image_name, cache_dir=self.cache)
            self._image = (model.to(self.device).eval(), proc)
        return self._image

    def warm(self) -> None:
        """先把两个模型装好，第一次查询就不用等。"""
        self.query("预热")  # i18n: 只用来让模型先跑一次

    def passages(self, texts: list[str]) -> list[bytes]:
        import torch

        out: list[bytes] = []
        for i in range(0, len(texts), BATCH):
            with self.lock, torch.no_grad():
                model, tok = self._load_text()
                x = tok(texts[i:i + BATCH], padding=True, truncation=True, max_length=512, return_tensors="pt")
                got = model(**x.to(self.device)).last_hidden_state[:, 0]
                out.extend(pack(v) for v in got)
        return out

    def image(self, im: Any) -> bytes:
        """im 是 Pillow 图片，方向已经转正。"""
        import torch

        with self.lock, torch.no_grad():
            model, proc = self._load_image()
            x = proc(images=im.convert("RGB"), return_tensors="pt").to(self.device)
            return pack(_features(model.get_image_features(**x))[0])

    def query(self, q: str) -> dict[str, bytes]:
        """一个问题算两个向量：找文字用的和找图片用的。"""
        import torch

        text = self.passages([QUERY_PREFIX + q])[0]
        with self.lock, torch.no_grad():
            model, proc = self._load_image()
            x = proc(text=[q], padding=True, truncation=True, max_length=52, return_tensors="pt").to(self.device)
            return {"text": text, "image": pack(_features(model.get_text_features(**x))[0])}
