"""结算自动处理引擎（v3：分层感知 + 结构化状态机）。

战斗本体玩家手动打，引擎只接管结算流程。场景识别、区域自校准、多帧共识与
状态转移全部在 perception / state_machine / scenes 中声明，本类只做装配。
"""
from __future__ import annotations

from dataclasses import replace

from . import scenes
from .engine_base import PerceptionEngine, POLL_INTERVAL


class FgoEngine(PerceptionEngine):
    SPECS = scenes.AUTO_SPECS
    INITIAL = scenes.AUTO_INITIAL
    STATES = scenes.AUTO_STATES
    INTERRUPTS = []
    GLOBAL_COOLDOWN = 0.5

    def _specs(self) -> dict:
        # 把「持续 n 秒」防抖折算成共识帧数（默认 1 秒 ≈ 5 帧）
        frames = max(2, int(round(self._hold_seconds / POLL_INTERVAL)))
        if frames == 5:
            return self.SPECS
        return {
            key: replace(spec, confirm_frames=frames)
            for key, spec in self.SPECS.items()
        }
