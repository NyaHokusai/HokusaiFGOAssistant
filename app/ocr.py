"""可选 OCR 文字判据（RapidOCR / ONNXRuntime）。

FGO 每个关键画面都有固定中文标题/按钮，文字抗缩放、抗背景、抗立绘动画，
比像素模板更稳定，适合判断「当前处于哪个阶段」。只裁锚点小区域识别，
不做全屏，速度可控。未安装 rapidocr_onnxruntime 时自动降级，不影响引擎。
"""
from __future__ import annotations

from typing import Iterable

import cv2
import numpy as np

try:
    from rapidocr_onnxruntime import RapidOCR as _RapidOCR
except Exception:  # pragma: no cover
    _RapidOCR = None


class TextRecognizer:
    def __init__(self) -> None:
        self._engine = None
        try:
            if _RapidOCR is not None:
                self._engine = _RapidOCR()
        except Exception:
            self._engine = None

    @property
    def available(self) -> bool:
        return self._engine is not None

    def recognize(self, crop: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        """返回 [(文本, 置信度, (x, y, w, h))]，坐标为 crop 内像素。"""
        if not self.available or crop is None or crop.size == 0:
            return []
        try:
            res, _ = self._engine(crop)
        except Exception:
            return []
        out: list[tuple[str, float, tuple[int, int, int, int]]] = []
        for box, txt, score in (res or []):
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            x1, y1 = int(min(xs)), int(min(ys))
            x2, y2 = int(max(xs)), int(max(ys))
            out.append((str(txt), float(score),
                        (x1, y1, max(1, x2 - x1), max(1, y2 - y1))))
        return out

    @staticmethod
    def keyword_hit(items: Iterable[tuple[str, float, tuple[int, int, int, int]]],
                    keywords: Iterable[str], min_score: float = 0.55
                    ) -> tuple[float, tuple[int, int, int, int]] | None:
        """在识别结果里找任一关键词，返回 (最高置信度, 文字框)。"""
        kws = [k.strip() for k in keywords if k and k.strip()]
        best: tuple[float, tuple[int, int, int, int]] | None = None
        for txt, score, box in items:
            if score < min_score or not any(kw in txt for kw in kws):
                continue
            if best is None or score > best[0]:
                best = (score, box)
        return best
