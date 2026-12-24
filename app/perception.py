"""分层感知层（Layered Perception）。

把原来的「满屏模板匹配」重构为分层结构化感知，共三层：

  L1 语义区域（ROI）：每个场景锚定到画面的归一化区域，只在区域内检索；
     首次命中后自校准出 tighter ROI 并缓存（写入 meta.json 的 regions），
     长时间失配则失效重扫，兼容不同分辨率与游戏布局。
  L2 多线索判据（Cue）：
     - TemplateCue：区域模板匹配，复用现有 assets/templates 与 builtin 模板
     - ColorCue：独立于模板相关性的结构特征（HSV 直方图 + 亮度一致性），
       对动画帧与轻微形变更稳，用于复核模板命中区域
     - OcrCue（可选）：若安装 rapidocr_onnxruntime 则按锚点条带识别中文关键词，
       作为「当前处于哪个阶段」的语义判据，模板失配时兜底并给出点击位置；
       未安装时自动降级，不影响引擎
  L3 多帧共识（Consensus）：滑动窗口 + 进入/退出迟滞，取代单帧命中与朴素 hold 计时。

对外只依赖 OpenCV / NumPy，与现有模板资产、meta.json 完全兼容。
"""
from __future__ import annotations

import json
import os
from collections import Counter, deque
from dataclasses import dataclass, field

import cv2
import numpy as np

from .ocr import TextRecognizer


# 归一化 ROI (rx1, ry1, rx2, ry2)，取值 0..1
Region = tuple[float, float, float, float]
FULL_REGION: Region = (0.0, 0.0, 1.0, 1.0)
# 语义区域：仅作首次命中前的兜底检索范围，命中后以自校准 ROI 为准
CENTER_REGION: Region = (0.10, 0.10, 0.90, 0.90)
UPPER_REGION: Region = (0.10, 0.00, 0.90, 0.55)
LOWER_REGION: Region = (0.35, 0.45, 1.00, 1.00)
# OCR 锚点条带：标题/按钮/弹窗文字集中区，裁小块识别以控制耗时
OCR_TOP: Region = (0.00, 0.00, 1.00, 0.20)     # 顶部标题：助战选择、战斗结果
OCR_CENTER: Region = (0.20, 0.12, 0.80, 0.88)  # 中央弹窗：决定、黄金果实、召唤
OCR_BOTTOM: Region = (0.45, 0.72, 1.00, 0.98)  # 底部按钮：下一步、连续出击


@dataclass(frozen=True)
class SceneSpec:
    """一个可识别场景的声明式定义。"""
    key: str
    label: str
    region: Region = CENTER_REGION
    tap: str = "match"            # match / center / point
    ocr_text: str = ""            # 文字关键词，多个用 | 分隔（需 OCR 环境）
    ocr_region: Region = OCR_CENTER  # OCR 检索的锚点条带
    ocr_min: float = 0.55         # OCR 关键词置信度下限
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
                     pad: float = 0.5) -> Region:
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
        self._scales: dict[str, float] = {}  # 每个模板相对设备分辨率的自校准缩放
        self._consensus: dict[str, FrameConsensus] = {}
        self._miss_streak: dict[str, int] = {}
        self._ms_cooldown: dict[str, int] = {}  # 多尺度重校准节流
        self._key_order: dict[str, int] = {}    # 错峰错开各场景重校准，避免同帧集中卡顿
        self._last_active: set[str] = set()      # 上一帧已确认的场景
        self._idle_frames: int = 0               # 连续无确认帧数
        self._ocr = TextRecognizer()
        self._ocr_available = self._ocr.available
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
        saved_scales = self._meta.get("scales") or {}
        for key, spec in self._specs.items():
            tpl = self._load_one(key)
            if tpl is None:
                continue
            self._templates[key] = tpl
            self._signatures[key] = _color_signature(tpl)
            self._consensus[key] = FrameConsensus(spec.confirm_frames, spec.release_frames)
            self._miss_streak[key] = 0
            self._ms_cooldown[key] = 0
            self._key_order[key] = len(self._key_order)
            region = saved.get(key)
            if isinstance(region, (list, tuple)) and len(region) == 4:
                try:
                    self._regions[key] = tuple(float(v) for v in region)  # type: ignore[assignment]
                except (TypeError, ValueError):
                    pass
            scale = saved_scales.get(key)
            if scale is not None:
                try:
                    self._scales[key] = float(scale)
                except (TypeError, ValueError):
                    pass
        # 剔除明显偏离全局缩放先验的错误缓存（如个别场景误校准到 1.0）
        prior = self._prior_scale()
        if prior is not None:
            for k, s in list(self._scales.items()):
                if abs(s - prior) > 0.25:
                    self._scales.pop(k, None)
                    self._regions.pop(k, None)
    @property
    def loaded_keys(self) -> list[str]:
        return list(self._templates)

    @property
    def ocr_available(self) -> bool:
        return self._ocr_available

    def meta_regions(self) -> dict[str, list[float]]:
        return {k: [round(v, 4) for v in r] for k, r in self._regions.items()}

    def meta_scales(self) -> dict[str, float]:
        return {k: round(v, 3) for k, v in self._scales.items()}

    # ---------- 单帧感知 ----------
    def _scaled_tpl(self, key: str, scale: float) -> np.ndarray:
        if abs(scale - 1.0) < 1e-3:
            return self._templates[key]
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        return cv2.resize(self._templates[key], None, fx=scale, fy=scale,
                          interpolation=interp)

    def _match_in_region(self, frame: np.ndarray, key: str, region: Region,
                         scale: float = 1.0) -> tuple[float, tuple[int, int, int, int]] | None:
        tpl = self._scaled_tpl(key, scale)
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

    def _multiscale_search(self, frame: np.ndarray, key: str, region: Region,
                           scale_lo: float = 0.5, scale_hi: float = 2.55
                           ) -> tuple[float, tuple[int, int, int, int], float] | None:
        """降采样粗搜缩放+位置，再在命中点附近局部窗口精搜（避免全图逐尺度匹配）。"""
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = region_to_pixels(region, w, h)
        roi = frame[y1:y2, x1:x2]
        factor = 0.33
        small = cv2.resize(roi, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
        tpl = self._templates[key]
        th, tw = tpl.shape[:2]
        best = (0.0, 1.0, (0, 0))
        for s in np.arange(scale_lo, scale_hi + 0.05, 0.1):
            sh, sw = int(round(th * s * factor)), int(round(tw * s * factor))
            if sh < 3 or sw < 3 or sh > small.shape[0] or sw > small.shape[1]:
                continue
            st = cv2.resize(tpl, (sw, sh), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(small, st, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(res)
            if mv > best[0]:
                best = (float(mv), float(s), ml)
        if best[0] < self._threshold * 0.75:
            return None
        s0, (mlx, mly) = best[1], best[2]
        # 粗搜命中框中心换算到原图坐标，精搜只在此点周边小窗口进行
        cx = x1 + int((mlx + int(tw * s0 * factor) / 2) / factor)
        cy = y1 + int((mly + int(th * s0 * factor) / 2) / factor)
        pad = int(max(tw, th) * s0 * 0.7)
        fx1, fy1 = max(0, cx - pad), max(0, cy - pad)
        fx2, fy2 = min(w, cx + pad), min(h, cy + pad)
        fine_roi = frame[fy1:fy2, fx1:fx2]
        fine = (0.0, None, s0)
        for s in np.arange(max(0.4, s0 - 0.15), s0 + 0.16, 0.05):
            t2 = self._scaled_tpl(key, float(s))
            fh, fw = t2.shape[:2]
            if fine_roi.shape[0] < fh or fine_roi.shape[1] < fw:
                continue
            res = cv2.matchTemplate(fine_roi, t2, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(res)
            if mv > fine[0]:
                fine = (float(mv), (fx1 + ml[0], fy1 + ml[1], fw, fh), float(s))
        if fine[1] is None:
            return None
        return fine[0], fine[1], fine[2]

    def _prior_scale(self, frame_w: int | None = None) -> float | None:
        """设备统一缩放先验：优先已校准 scale 的众数；冷启动时按宽度推定初值。"""
        vals = [round(v, 1) for v in self._scales.values() if v > 0]
        if vals:
            scale, count = Counter(vals).most_common(1)[0]
            if count >= 2:
                return scale
            return scale
        if frame_w:
            # 内置模板对应参考宽约 2457px，按等比推定初值（3440 -> 1.4）
            return round(max(0.4, min(2.5, frame_w / 2457.0)), 1)
        return None

    def _search(self, frame: np.ndarray, key: str, spec: SceneSpec,
                small_frame: np.ndarray
                ) -> tuple[float, tuple[int, int, int, int]] | None:
        """多尺度感知：先验 scale 快速匹配 + 自校准 ROI，失配时快速重校准。"""
        h, w = frame.shape[:2]
        scale = self._scales.get(key)
        region = self._regions.get(key)
        if self._ms_cooldown.get(key, 0) > 0:
            self._ms_cooldown[key] -= 1

        if scale is not None:
            # 已校准：只在自校准 ROI 内按已知 scale 快速匹配（ROI 已留 50% 余量）
            best = self._match_in_region(frame, key, region or FULL_REGION, scale)
            if best is not None and best[0] >= self._threshold:
                self._miss_streak[key] = 0
                if region is None:
                    self._regions[key] = pixels_to_region(best[1], w, h)
                return best
            # 已校准失配：连续多帧+节流到期才全图重校准，避免每次画面切换都重扫
            self._miss_streak[key] = self._miss_streak.get(key, 0) + 1
            if self._miss_streak[key] < 8 or self._ms_cooldown.get(key, 0) > 0:
                return best
        else:
            if self._ms_cooldown.get(key, 0) > 0:
                return None

        # 优先用设备统一 scale 先验在降采样帧上快速匹配（命中即校准）
        prior = self._prior_scale(w)
        if prior is not None:
            s_small = prior * 0.5
            tpl = self._scaled_tpl(key, s_small)
            if small_frame.shape[0] >= tpl.shape[0] and small_frame.shape[1] >= tpl.shape[1]:
                res = cv2.matchTemplate(small_frame, tpl, cv2.TM_CCOEFF_NORMED)
                _, mv, _, ml = cv2.minMaxLoc(res)
                if mv >= self._threshold * 0.92:
                    bx, by = ml[0] * 2, ml[1] * 2
                    tw, th = tpl.shape[1] * 2, tpl.shape[0] * 2
                    pad = 36
                    loc = ((max(0, bx - pad) / w, max(0, by - pad) / h,
                            min(w, bx + tw + pad) / w, min(h, by + th + pad) / h))
                    hit = self._match_in_region(frame, key, loc, prior)
                    if hit is not None and hit[0] >= self._threshold:
                        self._scales[key] = prior
                        self._regions[key] = pixels_to_region(hit[1], w, h)
                        self._miss_streak[key] = 0
                        self._ms_cooldown[key] = 4
                        return hit

        # 先验未命中：在先验附近多尺度校准（先验已足够准，无需全范围逐尺度）
        lo = max(0.5, prior - 0.4) if prior is not None else 0.5
        hi = min(2.55, prior + 0.4) if prior is not None else 2.55
        found = self._multiscale_search(frame, key, FULL_REGION, lo, hi)
        if found is None and prior is None:
            # 仅冷启动（无先验）时做全范围兜底；已有统一先验时先验附近已覆盖
            found = self._multiscale_search(frame, key, FULL_REGION)
        if found is not None and found[0] >= self._threshold:
            self._scales[key] = found[2]
            self._regions[key] = pixels_to_region(found[1], w, h)
            self._miss_streak[key] = 0
            self._ms_cooldown[key] = 4
            return found[0], found[1]
        # 按场景序号轻微错峰，避免多个场景同帧集中做全图重扫造成卡顿
        self._ms_cooldown[key] = 4 + self._key_order.get(key, 0)
        return None

    def _ocr_cues(self, frame: np.ndarray, keys: list[str]
                  ) -> dict[str, tuple[float, tuple[int, int, int, int]]]:
        """按锚点条带去重识别一次，返回 {key: (置信度, 全图坐标文字框)}。"""
        out: dict[str, tuple[float, tuple[int, int, int, int]]] = {}
        if not self._ocr_available:
            return out
        h, w = frame.shape[:2]
        cache: dict[Region, list[tuple[str, float, tuple[int, int, int, int]]]] = {}
        for key in keys:
            spec = self._specs[key]
            if not spec.ocr_text:
                continue
            reg = spec.ocr_region
            if reg not in cache:
                x1, y1, x2, y2 = region_to_pixels(reg, w, h)
                items = self._ocr.recognize(frame[y1:y2, x1:x2])
                cache[reg] = [
                    (txt, sc, (bx + x1, by + y1, bw, bh))
                    for txt, sc, (bx, by, bw, bh) in items
                ]
            hit = self._ocr.keyword_hit(cache[reg], spec.ocr_text.split("|"), spec.ocr_min)
            if hit is not None:
                out[key] = hit
        return out

    def analyze(self, frame: np.ndarray, allowed_keys: set[str] | None = None
                ) -> dict[str, Hit]:
        """对一帧输出感知结果（含共识确认状态）。

        allowed_keys 由状态机给出：只识别当前状态合法转移+全局中断涉及的场景，
        既大幅减少计算，也避免无关场景在全图搜索中误校准。
        """
        results: dict[str, Hit] = {}
        if frame is None:
            return results
        keys = [k for k, spec in self._specs.items()
                if k in self._templates and (allowed_keys is None or k in allowed_keys)]
        if not keys:
            self._last_active.clear()
            return results
        # 连续多帧无任何确认（多为切屏进入新场景）时放行未校准场景的校准，
        # 避免其因错峰 cooldown 迟迟无法识别新画面；已校准场景仍走自身重扫节奏
        if not self._last_active:
            self._idle_frames += 1
            if self._idle_frames >= 6:
                for k in self._ms_cooldown:
                    if k not in self._scales:
                        self._ms_cooldown[k] = 0
                self._idle_frames = 0
        else:
            self._idle_frames = 0
        # 共享 0.5 降采样帧供统一 scale 先验快速匹配，避免每场景重复降采样
        small_frame = cv2.resize(frame, None, fx=0.5, fy=0.5,
                                 interpolation=cv2.INTER_AREA)
        # 第一遍：模板匹配（快，几乎不耗时的 ROI 匹配）
        template_hits: dict[str, tuple[float, tuple[int, int, int, int]]] = {}
        for key in keys:
            found = self._search(frame, key, self._specs[key], small_frame)
            if found is not None:
                template_hits[key] = found
        # 仅当没有任何场景通过模板高置信命中时，才启用 OCR 兜底（避免每帧跑 OCR）
        any_tpl_ok = False
        for key, (tpl_score, box) in template_hits.items():
            spec = self._specs[key]
            x, y, bw, bh = box
            color_score = _color_similarity(
                self._signatures[key], _color_signature(frame[y:y + bh, x:x + bw])
            )
            if tpl_score >= self._threshold and color_score >= spec.color_min:
                any_tpl_ok = True
                break
        ocr_cues = {} if any_tpl_ok else self._ocr_cues(frame, keys)

        # 第二遍：融合模板 + OCR 判据，更新共识
        for key in keys:
            spec = self._specs[key]
            found = template_hits.get(key)
            ocr_hit = ocr_cues.get(key)
            tpl_ok = False
            color_score = 0.0
            if found is not None:
                tpl_score, box = found
                x, y, bw, bh = box
                # L2 结构特征：核验命中区域的颜色/亮度与模板一致
                color_score = _color_similarity(
                    self._signatures[key], _color_signature(frame[y:y + bh, x:x + bw])
                )
                tpl_ok = tpl_score >= self._threshold and color_score >= spec.color_min
                score = (1.0 - spec.color_weight) * tpl_score + spec.color_weight * color_score
            else:
                tpl_score, box = 0.0, (0, 0, 0, 0)
                score = 0.0

            # OCR 文字判据：命中锚点关键词即可独立确认阶段（模板失配时兜底）
            ocr_ok = ocr_hit is not None
            if ocr_ok and not tpl_ok:
                score = max(score, ocr_hit[0])
                box = ocr_hit[1]
                color_score = _color_similarity(
                    self._signatures[key],
                    _color_signature(frame[box[1]:box[1] + box[3], box[0]:box[0] + box[2]]),
                )
            passed = tpl_ok or ocr_ok
            if not passed:
                self._consensus[key].update(False)
                continue
            x, y, bw, bh = box
            confirmed = self._consensus[key].update(True, score)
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
        self._last_active = {k for k, h in results.items() if h.confirmed}
        return results

    def reset(self) -> None:
        for c in self._consensus.values():
            c.reset()
        self._miss_streak.clear()
        self._ms_cooldown.clear()
        self._last_active.clear()
        self._idle_frames = 0
