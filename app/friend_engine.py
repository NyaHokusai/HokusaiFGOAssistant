"""友情点召唤自动循环引擎（v3：分层感知 + 结构化状态机）。

状态与中断在 scenes.py 中声明；本类只做装配与资源校验。
"""
from __future__ import annotations

from . import scenes
from .engine_base import PerceptionEngine


class FriendEngine(PerceptionEngine):
    SPECS = scenes.FRIEND_SPECS
    INITIAL = scenes.FRIEND_INITIAL
    STATES = scenes.FRIEND_STATES
    INTERRUPTS = scenes.FRIEND_INTERRUPTS
    GLOBAL_COOLDOWN = 0.4

    def _build(self) -> None:
        super()._build()
        if self._detector is None:
            return
        if "friend_x100" not in self._detector.loaded_keys and self._x100_point is None:
            self.log_signal.emit("[警告] 「召唤 x100」模板与位置都没有，无法执行召唤步骤")
        if "friend_stop" not in self._detector.loaded_keys:
            self.log_signal.emit("[提示] 未设置停止素材图，循环将一直进行直到手动结束")
