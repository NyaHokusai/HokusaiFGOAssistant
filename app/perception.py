"""分层感知层（Layered Perception）。

把原来的「满屏模板匹配」重构为分层结构化感知，共三层：

  L1 语义区域（ROI）：每个场景锚定到画面的归一化区域，只在区域内检索；
     首次命中后自校准出 tighter ROI 并缓存（写入 meta.json 的 regions），
     长时间失配则失效重扫，兼容不同分辨率与游戏布局。
  L2 多线索判据（Cue）：
     - TemplateCue：区域模板匹配，复用现有 assets/templates 与 builtin 模板
     - ColorCue：独立于模板相关性的结构特征（HSV 直方图 + 亮度一致性），
       对动画帧与轻微形变更稳，用于复核模板命中区域
     - OcrCue（可选）：若环境安装 pytesseract + tesseract 则启用文字判据，
       否则自动降级，不引入外部依赖
  L3 多帧共识（Consensus）：滑动窗口 + 进入/退出迟滞，取代单帧命中与朴素 hold 计时。

对外只依赖 OpenCV / NumPy，与现有模板资产、meta.json 完全兼容。
"""
from __future__ import annotations

import json
import os
from collections import deque
from dataclasses import dataclass, field

import cv2
import numpy as np

try:  # 可选 OCR：未安装时不启用，不影响打包与运行
    import pytesseract as _pytesseract
except Exception:  # pragma: no cover
    _pytesseract = None


# 归一化 ROI (rx1, ry1, rx2, ry2)，取值 0..1
Region = tuple[float, float, float, float]
FULL_REGION: Region = (0.0, 0.0, 1.0, 1.0)
# 语义区域：仅作首次命中前的兜底检索范围，命中后以自校准 ROI 为准
CENTER_REGION: Region = (0.10, 0.10, 0.90, 0.90)
UPPER_REGION: Region = (0.10, 0.00, 0.90, 0.55)
LOWER_REGION: Region = (0.35, 0.45, 1.00, 1.00)


@dataclass(frozen=True)
class SceneSpec:
    """一个可识别场景的声明式定义。"""
    key: str
    label: str
    region: Region = CENTER_REGION
    tap: str = "match"            # match / center / point
    ocr_text: str = ""            # 可选文字线索（需 OCR 环境）
    color_weight: float = 0.20    # 颜色结构特征在综合置信度中的权重
    color_min: float = 0.35       # 颜色结构一致性低于此值视为误匹配并否决
    confirm_frames: int = 3       # 连续命中多少帧才确认进入
    release_frames: int = 4       # 连续未命中多少帧才退出（迟滞）


@dataclass
class Hit:
    """一帧中某个场景的感知结果。"""
    key: str
    score: float                       # 综合置信度 0..1
    box: tuple[int, int, int, int]     # (x, y, w, h) 设备像素坐标
    center: tuple[int, int]            # 命中中心
    template_score: float
    color_score: float
    ocr_ok: bool = False
    confirmed: bool = False            # 是否通过多帧共识
    confidence: float = 0.0            # 共识窗口的中位置信度


# ---------- 区域与特征工具 ----------

def region_to_pixels(region: Region, w: int, h: int) -> tuple[int, int, int, int]:
    rx1, ry1, rx2, ry2 = region
    x1 = max(0, min(w - 1, int(rx1 * w)))
    y1 = max(0, min(h - 1, int(ry1 * h)))
    x2 = max(x1 + 1, min(w, int(rx2 * w)))
    y2 = max(y1 + 1, min(h, int(ry2 * h)))
    return x1, y1, x2, y2


def pixels_to_region(box: tuple[int, int, int, int], w: int, h: int,
                     pad: float = 0.35) -> Region:
    """由命中框推导自校准 ROI（周边留 pad 比例余量）。"""
    x, y, bw, bh = box
    px = bw * pad
    py = bh * pad
    return (
        max(0.0, (x - px) / w),
        max(0.0, (y - py) / h),
        min(1.0, (x + bw + px) / w),
        min(1.0, (y + bh + py) / h),
    )


def _color_signature(bgr: np.ndarray) -> tuple[np.ndarray, float]:
    """HSV 直方图 + 平均亮度：轻量结构特征，与模板相关性互补。"""
    small = cv2.resize(bgr, (64, 64), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [12, 4], [0, 180, 0, 256])
    cv2.normalize(hist, hist, 0.0, 1.0, cv2.NORM_MINMAX)
    brightness = float(np.mean(hsv[:, :, 2])) / 255.0
    return hist, brightness


def _color_similarity(sig_a: tuple[np.ndarray, float],
                      sig_b: tuple[np.ndarray, float]) -> float:
    hist_a, bright_a = sig_a
    hist_b, bright_b = sig_b
    corr = cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_CORREL)
    corr = (float(corr) + 1.0) / 2.0  # -1..1 -> 0..1
    bright_sim = 1.0 - min(1.0, abs(bright_a - bright_b) / 0.5)
    return 0.7 * corr + 0.3 * bright_sim


# ---------- 多帧共识 ----------

class FrameConsensus:
    """对单个场景做滑动窗口共识，带进入/退出迟滞，避免动画帧抖动。"""

    def __init__(self, confirm_frames: int = 3, release_frames: int = 4) -> None:
        self.confirm_frames = max(1, confirm_frames)
        self.release_frames = max(1, release_frames)
        size = max(self.confirm_frames, self.release_frames)
        self._hits: deque[bool] = deque(maxlen=size)
        self._scores: deque[float] = deque(maxlen=size)
        self.active = False

    def update(self, hit: bool, score: float = 0.0) -> bool:
        self._hits.append(bool(hit))
        if hit:
            self._scores.append(score)
        if not self.active:
            if len(self._hits) >= self.confirm_frames and all(
                list(self._hits)[-self.confirm_frames:]
            ):
                self.active = True
        else:
            if len(self._hits) >= self.release_frames and not any(
                list(self._hits)[-self.release_frames:]
            ):
                self.active = False
                self._scores.clear()
        return self.active

    @property
    def confidence(self) -> float:
        if not self._scores:
            return 0.0
        return float(np.median(list(self._scores)))

    def reset(self) -> None:
        self._hits.clear()
        self._scores.clear()
        self.active = False


# ---------- 场景检测器 ----------

class SceneDetector:
    """分层感知核心：加载模板与结构特征，对每帧输出各场景的共识结果。"""

    def __init__(
        self,
        template_dir: str,
        specs: dict[str, SceneSpec],
        threshold: float = 0.8,
        meta: dict | None = None,
    ) -> None:
        self._tpl_dir = template_dir
        self._specs = specs
        self._threshold = threshold
        self._meta = meta if meta is not None else {}
        self._templates: dict[str, np.ndarray] = {}
        self._signatures: dict[str, tuple[np.ndarray, float]] = {}
        self._regions: dict[str, Region] = {}
        self._consensus: dict[str, FrameConsensus] = {}
        self._miss_streak: dict[str, int] = {}
        self._ocr_available = _pytesseract is not None
        self._load()

    # ---------- 资源加载 ----------
    def _load_one(self, key: str) -> np.ndarray | None:
        for path in (
            os.path.join(self._tpl_dir, f"{key}.png"),
            os.path.join(self._tpl_dir, "builtin", f"{key}.png"),
        ):
            if not os.path.exists(path):
                continue
            data = np.fromfile(path, dtype=np.uint8)
            if data.size == 0:
                continue
            img = cv2.imdecode(data, cv2.IMREAD_COLOR)
            if img is not None:
                return img
        return None

    def _load(self) -> None:
        saved = self._meta.get("regions") or {}
        for key, spec in self._specs.items():
            tpl = self._load_one(key)
            if tpl is None:
                continue
            self._templates[key] = tpl
            self._signatures[key] = _color_signature(tpl)
            self._consensus[key] = FrameConsensus(spec.confirm_frames, spec.release_frames)
            self._miss_streak[key] = 0
            region = saved.get(key)
            if isinstance(region, (list, tuple)) and len(region) == 4:
                try:
                    self._regions[key] = tuple(float(v) for v in region)  # type: ignore[assignment]
                except (TypeError, ValueError):
                    pass
        if self._ocr_available:
            try:
                _pytesseract.get_tesseract_version()
            except Exception:
                self._ocr_available = False

    @property
    def loaded_keys(self) -> list[str]:
        return list(self._templates)

    @property
    def ocr_available(self) -> bool:
        return self._ocr_available

    def meta_regions(self) -> dict[str, list[float]]:
        return {k: [round(v, 4) for v in r] for k, r in self._regions.items()}

    # ---------- 单帧感知 ----------
    def _match_in_region(self, frame: np.ndarray, key: str,
                         region: Region) -> tuple[float, tuple[int, int, int, int]] | None:
        tpl = self._templates[key]
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = region_to_pixels(region, w, h)
        roi = frame[y1:y2, x1:x2]
        th, tw = tpl.shape[:2]
        if roi.shape[0] < th or roi.shape[1] < tw:
            return None
        res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, maxv, _, maxloc = cv2.minMaxLoc(res)
        bx, by = x1 + maxloc[0], y1 + maxloc[1]
        return float(maxv), (bx, by, tw, th)

    def _search(self, frame: np.ndarray, key: str, spec: SceneSpec
                ) -> tuple[float, tuple[int, int, int, int]] | None:
        """先查自校准 ROI；未建立时用语义区域并首次全屏自校准。"""
        h, w = frame.shape[:2]
        region = self._regions.get(key)
        if region is None:
            # 首次：语义区域优先，失败再全屏找一次（保证不因区域估计偏差漏检）
            best = self._match_in_region(frame, key, spec.region)
            if best is None or best[0] < self._threshold:
                best = self._match_in_region(frame, key, FULL_REGION)
            if best is not None and best[0] >= self._threshold:
                self._regions[key] = pixels_to_region(best[1], w, h)
            return best

        best = self._match_in_region(frame, key, region)
        if best is not None and best[0] >= self._threshold:
            self._miss_streak[key] = 0
            return best
        # ROI 连续失配 -> 全屏重扫并重新校准（应对分辨率/布局变化）
        self._miss_streak[key] = self._miss_streak.get(key, 0) + 1
        if self._miss_streak[key] >= 12:
            self._miss_streak[key] = 0
            full = self._match_in_region(frame, key, FULL_REGION)
            if full is not None and full[0] >= self._threshold:
                self._regions[key] = pixels_to_region(full[1], w, h)
                return full
            self._regions.pop(key, None)  # 让下一帧回退语义区域
        return best

    def _ocr_pass(self, frame: np.ndarray, key: str,
                  box: tuple[int, int, int, int], spec: SceneSpec) -> bool:
        if not self._ocr_available or not spec.ocr_text:
            return False
        x, y, bw, bh = box
        # 在命中框周边稍大范围做文字识别
        h, w = frame.shape[:2]
        pad_x, pad_y = int(bw * 0.3), int(bh * 0.3)
        x1, y1 = max(0, x - pad_x), max(0, y - pad_y)
        x2, y2 = min(w, x + bw + pad_x), min(h, y + bh + pad_y)
        crop = frame[y1:y2, x1:x2]
        try:
            text = _pytesseract.image_to_string(crop, lang="chi_sim+eng")
        except Exception:
            return False
        return any(ch in text for ch in spec.ocr_text)

    def analyze(self, frame: np.ndarray) -> dict[str, Hit]:
        """对一帧输出各场景的感知结果（含共识确认状态）。"""
        results: dict[str, Hit] = {}
        if frame is None:
            return results
        for key, spec in self._specs.items():
            if key not in self._templates:
                continue
            found = self._search(frame, key, spec)
            if found is None:
                self._consensus[key].update(False)
                continue
            tpl_score, box = found
            x, y, bw, bh = box
            # L2 结构特征：核验命中区域的颜色/亮度与模板一致
            color_score = _color_similarity(
                self._signatures[key], _color_signature(frame[y:y + bh, x:x + bw])
            )
            ocr_ok = self._ocr_pass(frame, key, box, spec)
            passed = (
                tpl_score >= self._threshold
                and color_score >= spec.color_min
                and (not spec.ocr_text or not self._ocr_available or ocr_ok)
            )
            score = (1.0 - spec.color_weight) * tpl_score + spec.color_weight * color_score
            confirmed = self._consensus[key].update(passed, score)
            results[key] = Hit(
                key=key,
                score=score,
                box=box,
                center=(x + bw // 2, y + bh // 2),
                template_score=tpl_score,
                color_score=color_score,
                ocr_ok=ocr_ok,
                confirmed=confirmed,
                confidence=self._consensus[key].confidence,
            )
        return results

    def reset(self) -> None:
        for c in self._consensus.values():
            c.reset()
        self._miss_streak.clear()
