"""结构化有限状态机（Structured FSM）。

取代原来「每轮按优先级平铺匹配所有模板 + 冷却计时」的写法：

  - 每个状态显式声明「本状态期待哪些场景」，只有合法转移或全局中断能触发动作，
    未登记的场景一律忽略，从根上避免误点。
  - 每帧 step() 至多执行一个动作，动作由命中场景的共识结果驱动。
  - 全局中断（如停止素材、补体力弹窗）可在任意状态优先响应。
  - 所有状态切换与动作以结构化事件抛出，便于日志与界面展示当前游戏阶段。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .perception import Hit


@dataclass
class Transition:
    """一条状态转移。"""
    scene: str                  # 触发的场景 key
    action: str                 # 动作名（由引擎解释为点击策略）
    to: str = ""                # 目标状态；空表示停留当前状态
    cooldown: float = 0.8       # 动作后本转移的最小间隔（秒）
    note: str = ""              # 日志描述


@dataclass
class State:
    """一个状态节点。"""
    name: str
    label: str
    transitions: list[Transition] = field(default_factory=list)
    on_enter: str = ""          # 进入状态时发出的提示
    tick_action: str = ""       # 周期动作（如跳动画连点中央），由引擎解释
    tick_interval: float = 0.0  # 周期动作间隔（秒），>0 生效
    tick_delay: float = 0.0     # 进入状态后首次周期动作的延迟（秒）


@dataclass
class MachineEvent:
    """状态机产出的一条结构化事件。"""
    kind: str                   # state / action / interrupt / tick
    state: str                  # 事件发生时的状态
    scene: str = ""
    action: str = ""            # 需要引擎执行的动作名
    message: str = ""


class StateMachine:
    """基于分层感知结果驱动的确定性状态机。"""

    def __init__(self, initial: str, cooldown: float = 0.6) -> None:
        self._states: dict[str, State] = {}
        self._interrupts: list[Transition] = []
        self._initial = initial
        self._current = initial
        self._global_cooldown = cooldown
        self._last_action = 0.0
        self._last_tick = 0.0
        self._tick_initialized = False
        self._last_transition: dict[tuple[str, str], float] = {}
        self._events: list[MachineEvent] = []

    # ---------- 声明 ----------
    def add_state(self, state: State) -> "StateMachine":
        self._states[state.name] = state
        return self

    def add_interrupt(self, tr: Transition) -> "StateMachine":
        self._interrupts.append(tr)
        return self

    def reset(self) -> None:
        self._current = self._initial
        self._last_action = 0.0
        self._last_tick = 0.0
        self._tick_initialized = False
        self._last_transition.clear()
        self._events.clear()

    @property
    def current(self) -> State:
        return self._states[self._current]

    @property
    def state_name(self) -> str:
        return self._current

    def expected_keys(self) -> set[str]:
        """当前状态下可能触发的场景集合（合法转移 + 全局中断），用于约束感知搜索范围。"""
        keys = {tr.scene for tr in self.current.transitions}
        keys.update(tr.scene for tr in self._interrupts)
        return keys

    def consume_events(self) -> list[MachineEvent]:
        events = list(self._events)
        self._events.clear()
        return events

    # ---------- 每帧推进 ----------
    def step(self, hits: dict[str, Hit], now: float | None = None) -> MachineEvent | None:
        """根据一帧感知结果推进一步；返回本次执行的动作事件（若有）。"""
        now = time.time() if now is None else now
        if not self._tick_initialized:
            self._init_tick(self.current, now)
        if now - self._last_action < self._global_cooldown:
            return None

        # 全局中断优先（如停止素材）
        for tr in self._interrupts:
            hit = hits.get(tr.scene)
            if hit is not None and hit.confirmed:
                if now - self._last_transition.get(("__global__", tr.scene), 0.0) < tr.cooldown:
                    return None
                self._last_transition[("__global__", tr.scene)] = now
                self._last_action = now
                old_state = self._current
                if tr.to and tr.to in self._states:
                    self._enter(tr.to, now)
                ev = MachineEvent("interrupt", old_state, tr.scene, tr.action, tr.note)
                self._events.append(ev)
                return ev

        # 仅在当前状态的合法转移表里查找
        for tr in self.current.transitions:
            hit = hits.get(tr.scene)
            if hit is None or not hit.confirmed:
                continue
            key = (self._current, tr.scene)
            if now - self._last_transition.get(key, 0.0) < tr.cooldown:
                continue
            self._last_transition[key] = now
            self._last_action = now
            msg = tr.note or f"命中「{tr.scene}」（{hit.confidence:.2f}）"
            old_state = self._current
            if tr.to and tr.to in self._states and tr.to != self._current:
                self._enter(tr.to, now)
            ev = MachineEvent("action", old_state, tr.scene, tr.action, msg)
            self._events.append(ev)
            return ev

        # 周期动作（如跳召唤动画阶段的连点中央），不受全局冷却限制
        state = self.current
        if (state.tick_action and state.tick_interval > 0
                and now - self._last_tick >= state.tick_interval
                and now - self._last_action >= 0.2):
            self._last_tick = now
            ev = MachineEvent("tick", self._current, action=state.tick_action)
            self._events.append(ev)
            return ev
        return None

    def _init_tick(self, state: State, now: float) -> None:
        """首次周期动作延迟：把 _last_tick 预设到 (now + delay - interval)。"""
        self._tick_initialized = True
        if state.tick_interval > 0 and state.tick_delay > 0:
            self._last_tick = now + state.tick_delay - state.tick_interval
        else:
            self._last_tick = now

    def _enter(self, name: str, now: float) -> None:
        self._current = name
        state = self._states[name]
        self._init_tick(state, now)
        if state.on_enter:
            self._events.append(MachineEvent("state", name, message=state.on_enter))
