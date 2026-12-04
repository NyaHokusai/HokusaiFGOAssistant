"""坐标换算工具。

v2 起点击全部在模拟器内部通过 ADB 完成，本模块只保留比例坐标换算，
不再包含任何宿主鼠标控制代码。
"""
from __future__ import annotations


def rel_to_abs(
    rx: float, ry: float, rect: tuple[int, int, int, int]
) -> tuple[int, int]:
    """把相对画面的比例坐标 (0~1) 换算成设备像素坐标。"""
    left, top, right, bottom = rect
    return (
        int(left + rx * (right - left)),
        int(top + ry * (bottom - top)),
    )
