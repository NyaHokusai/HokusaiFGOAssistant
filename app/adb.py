"""ADB 设备发现、截图与模拟器内输入。

目标：引擎不再移动/点击宿主鼠标，而是在安卓模拟器内部通过 `input tap`
完成点击，通过 `screencap` 获取画面。支持 MuMu / 雷电 / 蓝叠 / 夜神 /
逍遥 / Android Studio 等暴露 ADB 的模拟器；未知设备走通用 ADB 通道。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 常见模拟器 ADB 端点。扫描时逐个尝试 connect，已连接的会返回 already connected。
COMMON_EMULATOR_ADDRESSES = (
    "127.0.0.1:7555",   # MuMu 模拟器 6 / 12
    "127.0.0.1:5555",   # 雷电 / 蓝叠 / 通用
    "127.0.0.1:5557",   # 雷电多开
    "127.0.0.1:5559",   # 雷电多开
    "127.0.0.1:62001",  # 夜神
    "127.0.0.1:62025",  # 夜神多开
    "127.0.0.1:21503",  # 逍遥
    "127.0.0.1:21507",  # 逍遥多开
    "emulator-5554",    # Android Studio
)

_ADB_CANDIDATES = (
    r"C:\Program Files\Netease\MuMu Player 12\shell\adb.exe",
    r"C:\Program Files\Netease\MuMu Player 12\emulator\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer\shell\adb.exe",
    r"C:\leidian\LDPlayer9\adb.exe",
    r"C:\leidian\LDPlayer10\adb.exe",
    r"C:\Program Files\BlueStacks_nxt\adb.exe",
    r"C:\Program Files\BlueStacks\HD\adb.exe",
    r"C:\Program Files\Nox\bin\nox_adb.exe",
    r"C:\Program Files\Microvirt\MEmu\adb.exe",
)


@dataclass(frozen=True)
class AdbDevice:
    """一台可通过 ADB 访问的模拟器/设备。"""

    serial: str
    status: str = "device"
    model: str = ""
    product: str = ""
    kind: str = "通用安卓"

    @property
    def label(self) -> str:
        name = self.model or self.product or self.serial
        return f"{self.kind} · {name} ({self.serial})"

    def as_dict(self) -> dict:
        return {
            "serial": self.serial,
            "status": self.status,
            "model": self.model,
            "product": self.product,
            "kind": self.kind,
            "label": self.label,
        }


def _classify(serial: str, model: str, product: str) -> str:
    raw = f"{serial} {model} {product}".lower()
    if "mumu" in raw or serial.startswith("127.0.0.1:7555"):
        return "MuMu"
    if "ldplayer" in raw or "leidian" in raw:
        return "雷电"
    if "bluestacks" in raw or "bst" in raw:
        return "蓝叠"
    if "nox" in raw:
        return "夜神"
    if "memu" in raw:
        return "逍遥"
    if serial.startswith("emulator-"):
        return "Android Studio"
    if serial.startswith("127.0.0.1:"):
        return "本地模拟器"
    return "安卓设备"


def find_adb(explicit: str | None = None) -> str | None:
    """按 用户配置 > PATH > 常见安装目录 的顺序查找 adb.exe。"""
    if explicit and os.path.isfile(explicit):
        return explicit
    if explicit:
        return explicit if shutil.which(explicit) else None
    from_path = shutil.which("adb")
    if from_path:
        return from_path
    local = os.environ.get("LOCALAPPDATA", "")
    sdk = os.path.join(local, "Android", "Sdk", "platform-tools", "adb.exe")
    candidates = list(_ADB_CANDIDATES) + [sdk]
    for item in candidates:
        if item and os.path.isfile(item):
            return item
    return None


def _run(adb: str, args: list[str], timeout: int = 10, binary: bool = False):
    cmd = [adb] + args
    if binary:
        return subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, creationflags=CREATE_NO_WINDOW,
        )
    return subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def list_devices(adb_path: str | None = None, include_offline: bool = False) -> list[AdbDevice]:
    """解析 `adb devices -l`，返回当前设备。找不到 adb 时返回空列表。"""
    adb = find_adb(adb_path)
    if not adb:
        return []
    try:
        proc = _run(adb, ["devices", "-l"])
    except Exception:
        return []
    devices: list[AdbDevice] = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, status = parts[0], parts[1]
        if status != "device" and not include_offline:
            continue
        model = product = ""
        for field in parts[2:]:
            if field.startswith("model:"):
                model = field.split(":", 1)[1]
            elif field.startswith("product:"):
                product = field.split(":", 1)[1]
        devices.append(AdbDevice(serial, status, model, product,
                                 _classify(serial, model, product)))
    return devices


def connect(adb_path: str | None, address: str) -> tuple[bool, str]:
    """连接 TCP ADB 端点，返回 (是否在线, 提示)。"""
    adb = find_adb(adb_path)
    if not adb:
        return False, "未找到 adb.exe，请在设置里指定路径"
    try:
        proc = _run(adb, ["connect", address], timeout=8)
    except Exception as exc:
        return False, f"连接失败: {exc}"
    text = f"{proc.stdout or ''}{proc.stderr or ''}".strip()
    ok = ("connected to" in text.lower() and "cannot connect" not in text.lower())
    return ok, text or "无输出"


def scan_emulators(adb_path: str | None = None) -> list[AdbDevice]:
    """尝试连接常见模拟器 ADB 端口，然后返回在线设备。"""
    for address in COMMON_EMULATOR_ADDRESSES:
        connect(adb_path, address)
    return list_devices(adb_path)


class AdbController:
    """引擎使用的设备控制器：截图、点击、滑动、在线检测。

    坐标一律使用模拟器/安卓设备自身的像素坐标（左上角为 0,0）。
    """

    def __init__(self, serial: str, adb_path: str | None = None,
                 device: AdbDevice | None = None) -> None:
        self.serial = serial
        self.adb = find_adb(adb_path)
        self.device = device or AdbDevice(serial, kind=_classify(serial, "", ""))
        self._size: tuple[int, int] | None = None

    @property
    def name(self) -> str:
        return self.device.label

    def is_alive(self) -> bool:
        if not self.adb:
            return False
        return any(d.serial == self.serial for d in list_devices(self.adb))

    def size(self) -> tuple[int, int]:
        if self._size:
            return self._size
        w = h = 0
        if self.adb:
            try:
                proc = _run(self.adb, ["-s", self.serial, "shell", "wm", "size"])
                match = re.search(r"(\d+)x(\d+)", proc.stdout or "")
                if match:
                    w, h = int(match.group(1)), int(match.group(2))
            except Exception:
                pass
        if not w or not h:
            img = self.capture()
            if img is not None:
                h, w = img.shape[:2]
        self._size = (w or 1280, h or 720)
        return self._size

    def capture(self) -> np.ndarray | None:
        """通过 ADB 抓取设备画面，返回 OpenCV BGR 图像。"""
        if not self.adb:
            return None
        try:
            proc = _run(self.adb, ["-s", self.serial, "exec-out", "screencap", "-p"],
                        timeout=6, binary=True)
            data = proc.stdout or b""
            signature = b"\x89PNG\r\n\x1a\n"
            if not data.startswith(signature) and b"\r\n" in data[:128]:
                data = data.replace(b"\r\n", b"\n")
            if not data.startswith(signature):
                return None
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                return None
            self._size = (img.shape[1], img.shape[0])
            return np.ascontiguousarray(img)
        except Exception:
            return None

    def tap(self, x: int, y: int) -> bool:
        """在模拟器内部点击，不触碰宿主鼠标。"""
        if not self.adb:
            return False
        try:
            proc = _run(self.adb, ["-s", self.serial, "shell", "input", "tap",
                                   str(int(x)), str(int(y))], timeout=6)
            return proc.returncode == 0
        except Exception:
            return False

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        if not self.adb:
            return False
        try:
            proc = _run(self.adb, ["-s", self.serial, "shell", "input", "swipe",
                                   str(int(x1)), str(int(y1)), str(int(x2)),
                                   str(int(y2)), str(int(duration_ms))], timeout=8)
            return proc.returncode == 0
        except Exception:
            return False


def device_from_dict(data: dict, adb_path: str | None = None) -> AdbController:
    """从 UI 传来的设备字典构造控制器。"""
    serial = str(data.get("serial", ""))
    device = AdbDevice(
        serial=serial,
        status=str(data.get("status", "device")),
        model=str(data.get("model", "")),
        product=str(data.get("product", "")),
        kind=str(data.get("kind") or _classify(serial, "", "")),
    )
    return AdbController(serial, adb_path, device)
