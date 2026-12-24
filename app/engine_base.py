"""引擎公共基座：装配分层感知 + 结构化状态机，跑 采集→感知→决策→执行 循环。

两个业务引擎（结算 / 友情召唤）只需声明场景与流程，并解释少量动作即可，
不再各自维护满屏模板匹配与冷却计时。
"""
from __future__ import annotations

import json
import os
import time

from PySide6.QtCore import QThread, Signal

from .actor import rel_to_abs
from .perception import SceneDetector
from .state_machine import MachineEvent, StateMachine

POLL_INTERVAL = 0.2


class PerceptionEngine(QThread):
    log_signal = Signal(str)
    state_signal = Signal(str)
    finished_ok = Signal(bool)

    # 子类声明
    SPECS: dict = {}
    INITIAL: str = ""
    STATES: list = []
    INTERRUPTS: list = []
    GLOBAL_COOLDOWN: float = 0.5

    def __init__(
        self,
        controller,
        template_dir: str,
        threshold: float = 0.8,
        hold_seconds: float = 1.0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._device = controller
        self._tpl_dir = template_dir
        self._threshold = threshold
        self._hold_seconds = max(0.0, hold_seconds)
        self._stop = False
        self._detector: SceneDetector | None = None
        self._machine: StateMachine | None = None
        self._support_points: dict[str, tuple[float, float]] = {}
        self._x100_point: tuple[float, float] | None = None
        self.use_row = 1
        self._row_fallback_logged = False

    def stop(self) -> None:
        self._stop = True

    def set_use_row(self, row: int) -> None:
        self.use_row = max(1, min(3, row))
        self.log_signal.emit(f"[切换] 助战改为第 {self.use_row} 行")

    # ---------- 资源 ----------
    def _load_meta(self) -> dict:
        path = os.path.join(self._tpl_dir, "meta.json")
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                rows = meta.get("support_rows") or {}
                if "support_row" in meta and "1" not in rows:
                    rows["1"] = meta["support_row"]
                meta["support_rows"] = rows
                pt = meta.get("friend_x100") or {}
                if "rx" in pt and "ry" in pt:
                    self._x100_point = (float(pt["rx"]), float(pt["ry"]))
                return meta
            except Exception:
                pass
        return {"support_rows": {}}

    def _save_regions(self, meta: dict) -> None:
        if self._detector is None:
            return
        regions = self._detector.meta_regions()
        scales = self._detector.meta_scales()
        if not regions and not scales:
            return
        if regions:
            meta["regions"] = regions
        if scales:
            meta["scales"] = scales
        path = os.path.join(self._tpl_dir, "meta.json")
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _specs(self) -> dict:
        """子类可覆盖，按配置调整共识帧数等。"""
        return self.SPECS

    def _build(self) -> None:
        meta = self._load_meta()
        rows = meta.get("support_rows") or {}
        for k, pt in rows.items():
            try:
                self._support_points[str(k)] = (float(pt["rx"]), float(pt["ry"]))
            except Exception:
                continue
        self._detector = SceneDetector(self._tpl_dir, self._specs(),
                                       self._threshold, meta)
        self._machine = StateMachine(self.INITIAL, cooldown=self.GLOBAL_COOLDOWN)
        for state in self.STATES:
            self._machine.add_state(state)
        for tr in self.INTERRUPTS:
            self._machine.add_interrupt(tr)
        self._machine.reset()

        loaded = "、".join(
            self.SPECS[k].label for k in self._detector.loaded_keys if k in self.SPECS
        )
        self.log_signal.emit(f"[启动] 感知场景已加载: {loaded or '无'}")
        if self._detector.ocr_available:
            self.log_signal.emit("[启动] 文字线索(OCR)已启用")
        if self._support_points:
            rows_txt = "、".join(sorted(self._support_points))
            self.log_signal.emit(
                f"[启动] 助战位置已就绪: 第 {rows_txt} 行（当前使用第 {self.use_row} 行）"
            )

    # ---------- 主循环 ----------
    def run(self) -> None:
        try:
            self._build()
            for ev in self._machine.consume_events():
                if ev.kind == "state":
                    self.state_signal.emit(ev.message)
            while not self._stop:
                try:
                    self._poll()
                except RuntimeError as exc:
                    self.log_signal.emit(f"[错误] {exc}")
                    self._stop = True
                except Exception as exc:
                    self.log_signal.emit(f"[错误] {exc!r}")
                    time.sleep(1.0)
                time.sleep(POLL_INTERVAL)
        finally:
            self._save_regions(self._load_meta())
            self.finished_ok.emit(True)

    def _poll(self) -> None:
        if not self._device.is_alive():
            raise RuntimeError("目标设备已离线，引擎停止")
        img = self._device.capture()
        if img is None:
            return
        hits = self._detector.analyze(img, self._machine.expected_keys())
        ev = self._machine.step(hits)
        if ev is None:
            return
        for state_ev in self._machine.consume_events():
            if state_ev.kind == "state":
                self.state_signal.emit(state_ev.message)
        self._execute(ev, hits)

    # ---------- 动作解释 ----------
    def _execute(self, ev: MachineEvent, hits: dict) -> None:
        action = ev.action
        hit = hits.get(ev.scene)

        if action == "stop":
            self._stop = True
            self.log_signal.emit(f"[完成] {ev.message}")
            self.state_signal.emit(ev.message)
            return
        if action == "none":
            if ev.message:
                self.log_signal.emit(f"[状态] {ev.message}")
                self.state_signal.emit(ev.message)
            return

        target = self._target(action, hits, ev.scene)
        if target is None:
            self.log_signal.emit(f"[警告] {ev.message}，但缺少点击目标，本轮跳过")
            return
        cx, cy, pos_desc = target
        self._device.tap(cx, cy)
        score_txt = f"（置信度 {hit.confidence:.2f}）" if hit is not None else ""
        msg = f"{ev.message}{score_txt} → 设备内点击{pos_desc}"
        self.log_signal.emit(msg)
        self.state_signal.emit(msg)

    def _target(self, action: str, hits: dict,
                scene: str) -> tuple[int, int, str] | None:
        vw, vh = self._device.size()
        client_rect = (0, 0, vw, vh)
        if action == "tap_center":
            return vw // 2, vh // 2, "画面正中央"

        if action == "tap_match":
            hit = hits.get(scene)
            if hit is None:
                return None
            return hit.center[0], hit.center[1], f"识别位置 ({hit.center[0]}, {hit.center[1]})"

        if action == "tap_support":
            if not self._support_points:
                return None
            row_key = str(self.use_row)
            pt = self._support_points.get(row_key)
            if pt is None:
                row_key = sorted(self._support_points)[0]
                pt = self._support_points[row_key]
                if not self._row_fallback_logged:
                    self._row_fallback_logged = True
                    self.log_signal.emit(
                        f"[警告] 第 {self.use_row} 行未录入，暂用第 {row_key} 行位置"
                    )
            cx, cy = rel_to_abs(pt[0], pt[1], client_rect)
            return cx, cy, f"第 {row_key} 行助战位置"

        if action == "tap_x100":
            x100 = hits.get("friend_x100")
            if x100 is not None and x100.template_score >= self._threshold:
                return x100.center[0], x100.center[1], (
                    f"「召唤 x100」识别位置（得分 {x100.template_score:.2f}）"
                )
            if self._x100_point is not None:
                cx, cy = rel_to_abs(self._x100_point[0], self._x100_point[1], client_rect)
                return cx, cy, "录入的召唤位置"
            return None
        return None
