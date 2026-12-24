"""场景与流程声明（声明式配置）。

把「游戏里有哪些画面、每个画面在哪块区域用什么线索识别、命中后进入哪个状态
执行什么动作」从引擎代码里抽出来，集中声明。引擎只负责装配与执行，
新增/调整流程无需再改控制逻辑。

动作名由引擎解释为具体设备操作：
  tap_center   点设备画面正中央
  tap_match    点模板命中中心
  tap_support  点玩家录入的助战行位置
  tap_x100     点「召唤 x100」模板位置或录入的后备位置
  none         仅切换状态，不点击
  stop         结束引擎
"""
from __future__ import annotations

from .perception import (
    CENTER_REGION, LOWER_REGION, OCR_BOTTOM, OCR_CENTER, OCR_TOP,
    UPPER_REGION, SceneSpec,
)
from .state_machine import State, Transition

# ---------- 自动结算流程 ----------

AUTO_SPECS: dict[str, SceneSpec] = {
    "confirm": SceneSpec("confirm", "决定", CENTER_REGION, "tap_match",
                         ocr_text="决定", ocr_region=OCR_CENTER,
                         confirm_frames=3, release_frames=4),
    "apple": SceneSpec("apple", "黄金果实", CENTER_REGION, "tap_match",
                       ocr_text="黄金果实", ocr_region=OCR_CENTER,
                       confirm_frames=3, release_frames=4),
    "battle_result": SceneSpec("battle_result", "战斗结果", UPPER_REGION, "tap_center",
                               ocr_text="战斗结果|获得战利品|战利品", ocr_region=OCR_TOP,
                               confirm_frames=3, release_frames=4),
    "tap_start": SceneSpec("tap_start", "请点击游戏界面", CENTER_REGION, "tap_center",
                           ocr_text="请点击游戏界面|点击游戏界面", ocr_region=OCR_CENTER,
                           confirm_frames=3, release_frames=4),
    "next": SceneSpec("next", "下一步", LOWER_REGION, "tap_match",
                      ocr_text="下一步", ocr_region=OCR_BOTTOM,
                      confirm_frames=3, release_frames=4),
    "attack": SceneSpec("attack", "连续出击", LOWER_REGION, "tap_match",
                        ocr_text="连续出击", ocr_region=OCR_BOTTOM,
                        confirm_frames=3, release_frames=4),
    "support_title": SceneSpec("support_title", "助战选择", UPPER_REGION, "tap_support",
                               ocr_text="助战选择", ocr_region=OCR_TOP,
                               confirm_frames=3, release_frames=4),
}

AUTO_INITIAL = "monitor"

AUTO_STATES: list[State] = [
    State(
        name="monitor",
        label="监控结算",
        on_enter="监控中：等待战斗结束画面…",
        transitions=[
            # 补体力弹窗优先级最高
            Transition("confirm", "tap_match", "monitor", cooldown=2.0,
                       note="补体力确认弹窗「决定」→ 设备内点击"),
            Transition("apple", "tap_match", "monitor", cooldown=2.0,
                       note="行动力不足「黄金果实」→ 设备内点击"),
            # 结算页：点中央推进，进入结算子状态
            Transition("battle_result", "tap_center", "result", cooldown=1.5,
                       note="「战斗结果」→ 点画面正中央"),
            Transition("tap_start", "tap_center", "monitor", cooldown=1.5,
                       note="「请点击游戏界面」→ 点画面正中央"),
            Transition("next", "tap_match", "monitor", cooldown=1.2,
                       note="「下一步」→ 点击识别位置"),
            Transition("attack", "tap_match", "support", cooldown=1.5,
                       note="「连续出击」→ 点击识别位置"),
            Transition("support_title", "tap_support", "monitor", cooldown=2.0,
                       note="「助战选择」→ 点击录入的助战位置"),
        ],
    ),
    State(
        name="result",
        label="结算页推进",
        on_enter="结算页：继续点中央推进…",
        transitions=[
            Transition("confirm", "tap_match", "result", cooldown=2.0,
                       note="补体力确认弹窗「决定」→ 设备内点击"),
            Transition("apple", "tap_match", "result", cooldown=2.0,
                       note="「黄金果实」→ 设备内点击"),
            Transition("battle_result", "tap_center", "result", cooldown=1.5,
                       note="结算页「战斗结果」→ 点画面正中央"),
            Transition("tap_start", "tap_center", "monitor", cooldown=1.5,
                       note="「请点击游戏界面」→ 点画面正中央"),
            Transition("next", "tap_match", "monitor", cooldown=1.2,
                       note="「下一步」→ 点击识别位置"),
            Transition("attack", "tap_match", "support", cooldown=1.5,
                       note="「连续出击」→ 点击识别位置"),
            Transition("support_title", "tap_support", "monitor", cooldown=2.0,
                       note="「助战选择」→ 点击录入的助战位置"),
        ],
    ),
    State(
        name="support",
        label="等待助战选择",
        on_enter="等待助战选择画面…",
        transitions=[
            Transition("support_title", "tap_support", "monitor", cooldown=2.0,
                       note="「助战选择」→ 点击录入的助战位置"),
            Transition("confirm", "tap_match", "support", cooldown=2.0,
                       note="补体力确认弹窗「决定」→ 设备内点击"),
            Transition("apple", "tap_match", "support", cooldown=2.0,
                       note="「黄金果实」→ 设备内点击"),
            Transition("battle_result", "tap_center", "result", cooldown=1.5,
                       note="「战斗结果」→ 点画面正中央"),
        ],
    ),
]

# ---------- 友情召唤流程 ----------

FRIEND_SPECS: dict[str, SceneSpec] = {
    "friend_summon": SceneSpec("friend_summon", "友情点召唤", CENTER_REGION, "none",
                               ocr_text="友情点召唤|友情召唤", ocr_region=OCR_CENTER,
                               confirm_frames=2, release_frames=3),
    "friend_x100": SceneSpec("friend_x100", "召唤 x100", CENTER_REGION, "tap_x100",
                             confirm_frames=2, release_frames=3),
    "friend_confirm": SceneSpec("friend_confirm", "决定", CENTER_REGION, "tap_match",
                                ocr_text="决定", ocr_region=OCR_CENTER,
                                confirm_frames=2, release_frames=3),
    "friend_continue": SceneSpec("friend_continue", "继续进行100次召唤", CENTER_REGION,
                                 "tap_match", ocr_text="继续进行|100次召唤",
                                 ocr_region=OCR_CENTER, confirm_frames=2, release_frames=3),
    "friend_stop": SceneSpec("friend_stop", "停止素材", CENTER_REGION, "stop",
                             confirm_frames=2, release_frames=3),
}

FRIEND_INITIAL = "wait_summon"

FRIEND_STATES: list[State] = [
    State(
        name="wait_summon",
        label="等待召唤画面",
        on_enter="监控中：等待友情点召唤画面…",
        transitions=[
            Transition("friend_summon", "tap_x100", "wait_confirm", cooldown=1.0,
                       note="识别到「友情点召唤」→ 点击召唤 x100"),
        ],
    ),
    State(
        name="wait_confirm",
        label="等待决定弹窗",
        on_enter="等待「决定」弹窗…",
        transitions=[
            Transition("friend_confirm", "tap_match", "skip", cooldown=1.0,
                       note="「决定」已点 → 跳召唤动画"),
        ],
    ),
    State(
        name="skip",
        label="跳过召唤动画",
        on_enter="连点画面中央跳过召唤动画…",
        tick_action="tap_center",
        tick_interval=0.5,
        tick_delay=0.5,
        transitions=[
            Transition("friend_continue", "tap_match", "wait_confirm", cooldown=1.0,
                       note="识别到「继续进行100次召唤」→ 点击，等待决定"),
            # 回到召唤画面（友情点用完/结果翻完）→ 仅切换状态，不点击
            Transition("friend_summon", "none", "wait_summon", cooldown=0.5,
                       note="已回到友情点召唤画面 → 继续循环"),
        ],
    ),
]

FRIEND_INTERRUPTS: list[Transition] = [
    Transition("friend_stop", "stop", "stopped", cooldown=0.5,
               note="识别到停止素材 → 自动停止"),
]
