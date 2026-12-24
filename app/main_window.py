"""HFA v3 主窗口：QtWebEngine（Chromium）承载 HTML/CSS/JS 界面。

架构：
- UI 层：Chromium + CSS backdrop-filter / 动效 / 现代组件，通过 QWebChannel 与 Python 通信
- 操作层：ADB 设备内 screencap / input tap，不控制宿主鼠标
- 引擎层：分层感知（perception）+ 结构化状态机（state_machine）+ 声明式流程（scenes）
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from ctypes import byref, c_int

import cv2
from PySide6.QtCore import QObject, QPoint, QThread, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QMainWindow

from . import __version__
from .adb import AdbController, device_from_dict, find_adb, list_devices, scan_emulators
from .device_crop import DeviceCropDialog
from .fgo_engine import FgoEngine
from .friend_engine import FriendEngine
from .hotkeys import HotkeyManager

FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    BASE_DIR = os.path.dirname(sys.executable)
    UI_DIR = os.path.join(getattr(sys, "_MEIPASS", BASE_DIR), "ui_web")
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    UI_DIR = os.path.join(BASE_DIR, "ui_web")
TEMPLATE_DIR = os.path.join(BASE_DIR, "assets", "templates")
META_PATH = os.path.join(TEMPLATE_DIR, "meta.json")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

TEMPLATE_SLOTS = [
    ("battle_result", "「战斗结果」标题", "结算页识别，点画面正中央"),
    ("tap_start", "「请点击游戏界面」", "点画面正中央"),
    ("next", "「下一步」按钮", "点击识别位置"),
    ("attack", "「连续出击」按钮", "点击识别位置"),
    ("apple", "黄金果实行", "没体力时自动补体力（可选）"),
    ("confirm", "「决定」按钮", "补体力确认弹窗（可选）"),
    ("support_title", "「助战选择」标题", "识别助战界面"),
]
FRIEND_SLOTS = [
    ("friend_summon", "「友情点召唤」画面", "识别到后点「召唤 x100」"),
    ("friend_x100", "「召唤 x100」按钮", "点击其识别位置"),
    ("friend_confirm", "「决定」弹窗按钮", "x100 与继续召唤共用"),
    ("friend_continue", "「继续进行100次召唤」", "点击进入下一轮循环"),
    ("friend_stop", "停止用素材图", "出现即自动停止（可选）"),
]
FRIEND_REQUIRED = ("friend_summon", "friend_confirm", "friend_continue")
ALL_LABELS = {k: n for k, n, _ in TEMPLATE_SLOTS + FRIEND_SLOTS}

DEFAULT_CONFIG = {
    "adb_path": "",
    "threshold": 0.8,
    "hold_seconds": 1.0,
    "use_row": 1,
    "hotkey_auto": "F5",
    "hotkey_friend": "F6",
    "device_auto": "",
    "device_friend": "",
}


class DeviceScanWorker(QThread):
    """后台扫描 ADB 设备，避免阻塞 GUI 线程导致启动慢与界面无响应。"""

    scanned = Signal(object)

    def __init__(self, adb_path: str, parent=None) -> None:
        super().__init__(parent)
        self._adb_path = adb_path

    def run(self) -> None:
        try:
            self.scanned.emit(scan_emulators(self._adb_path))
        except Exception:
            self.scanned.emit([])


class AppBridge(QObject):
    """暴露给 Chromium 前端的 Python 接口。"""

    stateChanged = Signal()
    logAdded = Signal(str)
    toast = Signal(str)

    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self._w = window

    # ---------- 状态 ----------
    @Slot(result=str)
    def getState(self) -> str:  # noqa: N802
        return json.dumps(self._w.public_state(), ensure_ascii=False)

    # ---------- 设备 ----------
    @Slot(result=int)
    def refreshDevices(self) -> int:  # noqa: N802
        return self._w.refresh_devices()

    @Slot(result=int)
    def scanDevices(self) -> int:  # noqa: N802
        return self._w.scan_devices()

    @Slot(str, str, result=bool)
    def setSelected(self, kind: str, serial: str) -> bool:  # noqa: N802
        return self._w.set_selected(kind, serial)

    # ---------- 配置 ----------
    @Slot(str, str, result=bool)
    def setConfig(self, key: str, value: str) -> bool:  # noqa: N802
        return self._w.set_config(key, value)

    @Slot(int, result=bool)
    def setUseRow(self, row: int) -> bool:  # noqa: N802
        return self._w.set_config("use_row", str(row))

    # ---------- 运行控制 ----------
    @Slot(result=bool)
    def startAuto(self) -> bool:  # noqa: N802
        return self._w.start_engine("auto")

    @Slot(result=bool)
    def stopAuto(self) -> bool:  # noqa: N802
        return self._w.stop_engine("auto")

    @Slot(result=bool)
    def startFriend(self) -> bool:  # noqa: N802
        return self._w.start_engine("friend")

    @Slot(result=bool)
    def stopFriend(self) -> bool:  # noqa: N802
        return self._w.stop_engine("friend")

    @Slot(str, result=str)
    def recordTemplate(self, key: str) -> str:  # noqa: N802
        return self._w.record_template(key)

    @Slot()
    def clearLogs(self) -> None:  # noqa: N802
        self._w.clear_logs()

    # ---------- 无边框窗口 ----------
    @Slot()
    def beginDrag(self) -> None:  # noqa: N802
        self._w.begin_drag()

    @Slot()
    def dragMove(self) -> None:  # noqa: N802
        self._w.drag_move()

    @Slot()
    def endDrag(self) -> None:  # noqa: N802
        self._w.end_drag()

    @Slot()
    def minimize(self) -> None:  # noqa: N802
        self._w.showMinimized()

    @Slot()
    def toggleMaximize(self) -> None:  # noqa: N802
        self._w.toggle_maximize()

    @Slot()
    def closeWindow(self) -> None:  # noqa: N802
        self._w.close()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        os.makedirs(TEMPLATE_DIR, exist_ok=True)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowSystemMenuHint | Qt.WindowMinMaxButtonsHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.resize(1180, 780)
        self.setMinimumSize(940, 620)

        self._cfg = self._load_config()
        self._devices: list = []
        self._engines: dict[str, object] = {"auto": None, "friend": None}
        self._state_text = {"auto": "等待启动…", "friend": "等待启动…"}
        self._logs: list[str] = []
        self._drag_origin: QPoint | None = None
        self._hotkeys = HotkeyManager(self._on_hotkey)
        self._scan_worker: DeviceScanWorker | None = None
        self._scan_retries = 0

        self._bridge = AppBridge(self)
        channel = QWebChannel(self)
        channel.registerObject("bridge", self._bridge)

        self.view = QWebEngineView(self)
        page = self.view.page()
        page.setWebChannel(channel)
        page.setBackgroundColor(QColor(0, 0, 0, 0))
        settings = page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        self.view.setAttribute(Qt.WA_TranslucentBackground, True)
        self.view.setUrl(QUrl.fromLocalFile(os.path.join(UI_DIR, "index.html")))
        self.setCentralWidget(self.view)

        self._center_on_screen()
        self._register_hotkeys()
        self.log(f"[系统] HFA v{__version__} 已启动：Chromium UI + 分层感知/状态机 + ADB 设备内点击")
        # 后台扫描设备，启动不阻塞 GUI 线程；延迟 5 秒错开 onefile 解压高峰
        self._start_scan_async(notify=False, delay_ms=5000)

    # ---------- 窗口 ----------
    def _center_on_screen(self) -> None:
        screen = self.screen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(geo.center().x() - self.width() // 2,
                  geo.center().y() - self.height() // 2)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._apply_backdrop(int(self.winId()))

    @staticmethod
    def _apply_backdrop(hwnd: int) -> None:
        """Windows 11 Mica/Acrylic + 圆角；失败时由 CSS 材质兜底。"""
        if sys.platform != "win32":
            return
        try:
            dwm = ctypes.windll.dwmapi
            dwm.DwmSetWindowAttribute(hwnd, 33, byref(c_int(2)), 4)  # 圆角
            try:
                dwm.DwmSetWindowAttribute(hwnd, 38, byref(c_int(3)), 4)  # 亚克力
            except Exception:
                pass
        except Exception:
            pass

    def begin_drag(self) -> None:
        self._drag_origin = QCursor.pos() - self.frameGeometry().topLeft()

    def drag_move(self) -> None:
        if self._drag_origin is not None:
            self.move(QCursor.pos() - self._drag_origin)

    def end_drag(self) -> None:
        self._drag_origin = None

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # ---------- 配置 / 元数据 ----------
    def _load_config(self) -> dict:
        cfg = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg.update(json.load(f))
            except Exception:
                pass
        return cfg

    def _save_config(self) -> None:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self._cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _load_meta(self) -> dict:
        if os.path.exists(META_PATH):
            try:
                with open(META_PATH, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                meta.setdefault("support_rows", {})
                if "support_row" in meta and "1" not in meta["support_rows"]:
                    meta["support_rows"]["1"] = meta["support_row"]
                return meta
            except Exception:
                pass
        return {"support_rows": {}}

    def _save_meta(self, meta: dict) -> None:
        try:
            with open(META_PATH, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def set_config(self, key: str, value: str) -> bool:
        old = self._cfg.get(key)
        if key in ("threshold", "hold_seconds"):
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                self._bridge.toast.emit("请输入有效数字")
                return False
            self._cfg[key] = parsed
        elif key == "use_row":
            try:
                self._cfg[key] = max(1, min(3, int(value)))
            except (TypeError, ValueError):
                return False
        else:
            self._cfg[key] = str(value)

        if key in ("hotkey_auto", "hotkey_friend"):
            if not self._register_hotkeys():
                self._cfg[key] = old
                self._register_hotkeys()
                self._bridge.toast.emit("热键无效或已被占用")
                self._bridge.stateChanged.emit()
                return False
        self._save_config()
        if key == "adb_path":
            self.refresh_devices()
        self._bridge.stateChanged.emit()
        return True

    def set_selected(self, kind: str, serial: str) -> bool:
        if kind not in ("auto", "friend"):
            return False
        self._cfg[f"device_{kind}"] = str(serial)
        self._save_config()
        self._bridge.stateChanged.emit()
        return True

    # ---------- ADB 设备 ----------
    def _sync_selected_devices(self) -> None:
        online = {d.serial for d in self._devices}
        first = self._devices[0].serial if self._devices else ""
        for kind in ("auto", "friend"):
            key = f"device_{kind}"
            if self._cfg.get(key) not in online:
                self._cfg[key] = first
        self._save_config()

    def _start_scan_async(self, notify: bool = True, delay_ms: int = 0) -> None:
        """后台启动一次设备扫描；已有扫描在跑时不重复启动。

        delay_ms 用于启动后错开 PyInstaller onefile 解压高峰，避免 adb 子进程超时。
        """
        if delay_ms > 0:
            QTimer.singleShot(delay_ms, lambda: self._start_scan_async(notify=notify))
            return
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self._scan_notify = notify
        worker = DeviceScanWorker(self._cfg.get("adb_path"), self)
        worker.scanned.connect(self._on_scan_done)
        self._scan_worker = worker
        worker.start()

    def _on_scan_done(self, devices: list) -> None:
        self._scan_worker = None
        # 扫描到 0 设备时自动补扫一次（应对 exe 启动期 adb 子进程偶发超时），
        # 补扫期间不清空 config.json 中已保存的选中设备
        if not devices and self._scan_retries < 2:
            self._scan_retries += 1
            self._start_scan_async(notify=False, delay_ms=3000)
            return
        self._scan_retries = 0
        self._devices = devices
        self._sync_selected_devices()
        self._bridge.stateChanged.emit()
        if getattr(self, "_scan_notify", False):
            self._bridge.toast.emit(f"扫描完成，发现 {len(devices)} 台在线设备")

    def refresh_devices(self) -> int:
        self._start_scan_async(notify=False)
        return len(self._devices)

    def scan_devices(self) -> int:
        self._start_scan_async(notify=True)
        return len(self._devices)

    def _controller(self, kind: str) -> AdbController | None:
        serial = self._cfg.get(f"device_{kind}")
        if not serial:
            self._bridge.toast.emit("请先选择模拟器设备")
            return None
        adb = find_adb(self._cfg.get("adb_path"))
        if not adb:
            self._bridge.toast.emit("未找到 adb.exe，请在设置中指定路径")
            return None
        device = next((d for d in self._devices if d.serial == serial), None)
        controller = device_from_dict(device.as_dict() if device else {"serial": serial}, adb)
        if not controller.is_alive():
            self._bridge.toast.emit("设备已离线，请重新扫描")
            return None
        return controller

    # ---------- 模板 ----------
    def _template_status(self) -> dict:
        def status(key: str) -> str:
            if os.path.exists(os.path.join(TEMPLATE_DIR, f"{key}.png")):
                return "user"
            if os.path.exists(os.path.join(TEMPLATE_DIR, "builtin", f"{key}.png")):
                return "builtin"
            return "missing"

        def pack(slots) -> list[dict]:
            return [
                {"key": k, "name": n, "desc": d, "status": status(k)}
                for k, n, d in slots
            ]

        rows = self._load_meta().get("support_rows", {})
        support = []
        for row in ("1", "2", "3"):
            ready = row in rows or str(row) in rows
            support.append({
                "key": f"support_row_{row}",
                "name": f"第 {row} 行助战位置",
                "desc": "已录入比例坐标" if ready else "尚未框选",
                "status": "user" if ready else "missing",
            })
        return {"auto": pack(TEMPLATE_SLOTS), "friend": pack(FRIEND_SLOTS), "supportRows": support}

    def record_template(self, key: str) -> str:
        kind = "friend" if key.startswith("friend_") else "auto"
        controller = self._controller(kind)
        if controller is None:
            return json.dumps({"message": "无法连接设备"}, ensure_ascii=False)
        label = ALL_LABELS.get(key)
        if key.startswith("support_row_"):
            label = f"第 {key.rsplit('_', 1)[1]} 行助战位置"
        if label is None:
            return json.dumps({"message": "未知模板"}, ensure_ascii=False)

        dlg = DeviceCropDialog(controller, label, self)
        if dlg.exec() != QDialog.Accepted or dlg.crop_bgr is None:
            return json.dumps({"message": "已取消框选"}, ensure_ascii=False)

        if key.startswith("support_row_"):
            row = key.rsplit("_", 1)[1]
            meta = self._load_meta()
            meta.setdefault("support_rows", {})[row] = {
                "rx": round(dlg.relative_point[0], 4),
                "ry": round(dlg.relative_point[1], 4),
            }
            self._save_meta(meta)
        else:
            cv2.imwrite(os.path.join(TEMPLATE_DIR, f"{key}.png"), dlg.crop_bgr)
        self._bridge.stateChanged.emit()
        return json.dumps({"message": f"已保存「{label}」"}, ensure_ascii=False)

    # ---------- 引擎 ----------
    def start_engine(self, kind: str) -> bool:
        if kind not in ("auto", "friend") or self._engines[kind] is not None:
            return False
        controller = self._controller(kind)
        if controller is None:
            return False

        if kind == "auto":
            row = int(self._cfg.get("use_row", 1))
            if str(row) not in self._load_meta().get("support_rows", {}):
                self._bridge.toast.emit(f"请先框选第 {row} 行助战位置")
                return False
            engine = FgoEngine(
                controller, TEMPLATE_DIR,
                threshold=float(self._cfg.get("threshold", 0.8)),
                hold_seconds=float(self._cfg.get("hold_seconds", 1.0)),
                parent=self,
            )
            engine.use_row = row
        else:
            missing = [
                ALL_LABELS[k] for k in FRIEND_REQUIRED
                if not os.path.exists(os.path.join(TEMPLATE_DIR, f"{k}.png"))
                and not os.path.exists(os.path.join(TEMPLATE_DIR, "builtin", f"{k}.png"))
            ]
            if missing:
                self._bridge.toast.emit(f"缺少模板：{'、'.join(missing)}")
                return False
            engine = FriendEngine(
                controller, TEMPLATE_DIR,
                threshold=float(self._cfg.get("threshold", 0.8)),
                parent=self,
            )

        engine.log_signal.connect(self.log)
        engine.state_signal.connect(lambda text, k=kind: self._set_state(k, text))
        engine.finished_ok.connect(lambda _ok, k=kind: self._engine_finished(k))
        self._engines[kind] = engine
        self._set_state(kind, "运行中：等待目标画面…")
        self.log(f"[{kind}] 已启动，目标设备：{controller.name}")
        engine.start()
        self._bridge.stateChanged.emit()
        return True

    def stop_engine(self, kind: str) -> bool:
        engine = self._engines.get(kind)
        if engine is None:
            return False
        engine.stop()
        self._set_state(kind, "停止中…")
        self.log(f"[{kind}] 已请求结束，等待引擎退出…")
        return True

    def _engine_finished(self, kind: str) -> None:
        self._engines[kind] = None
        self._set_state(kind, "待机")
        self.log(f"[{kind}] 引擎已退出")
        self._bridge.stateChanged.emit()

    def _set_state(self, kind: str, text: str) -> None:
        self._state_text[kind] = text
        self._bridge.stateChanged.emit()

    # ---------- 热键 ----------
    def _register_hotkeys(self) -> bool:
        self._hotkeys.unregister_all()
        ok1 = self._hotkeys.register(1, str(self._cfg.get("hotkey_auto", "F5")))
        ok2 = self._hotkeys.register(2, str(self._cfg.get("hotkey_friend", "F6")))
        return ok1 and ok2

    def _on_hotkey(self, hid: int) -> None:
        kind = "auto" if hid == 1 else "friend"
        if self._engines[kind] is None:
            self.start_engine(kind)
        else:
            self.stop_engine(kind)

    # ---------- 日志 / 状态 ----------
    def log(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self._logs.append(line)
        if len(self._logs) > 500:
            self._logs = self._logs[-500:]
        self._bridge.logAdded.emit(line)

    def clear_logs(self) -> None:
        self._logs.clear()
        self._bridge.stateChanged.emit()

    def public_state(self) -> dict:
        return {
            "version": __version__,
            "config": self._cfg,
            "devices": [d.as_dict() for d in self._devices],
            "selected": {
                "auto": self._cfg.get("device_auto", ""),
                "friend": self._cfg.get("device_friend", ""),
            },
            "running": {k: v is not None for k, v in self._engines.items()},
            "stateText": dict(self._state_text),
            "templates": self._template_status(),
            "logs": self._logs,
        }

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_config()
        self._hotkeys.unregister_all()
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.terminate()
            self._scan_worker.wait(1000)
        for engine in list(self._engines.values()):
            if engine is not None:
                engine.stop()
                engine.wait(2000)
        super().closeEvent(event)
