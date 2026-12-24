<div align="center">

<img src="assets/icon.png" width="128" alt="HFA - 葛饰北斋"/>

# 北斋FGO助手 · HokusaiFGOAssistant (HFA)

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)
![Python](https://img.shields.io/badge/python-3.10%2B-green)
![Version](https://img.shields.io/badge/version-3.1.0-6C63FF)
![License](https://img.shields.io/badge/license-MIT-orange)

纯本地运行的 FGO（Fate/Grand Order）辅助工具：**战斗本体由玩家手动打**，
每局结束后程序自动接管结算流程并进入下一把。v2 起通过 **ADB 在模拟器内部截图与点击**，
不控制 Windows 鼠标；界面使用 **QtWebEngine（Chromium）+ CSS 毛玻璃材质** 重做。
v3 起将识别与控制重构为 **分层感知 + 结构化状态机**，不再是满屏模板匹配。
不读取内存、不修改游戏数据、不发包。

</div>

---

## 特性

- **模拟器内点击**：ADB `input tap`，全程不操控宿主鼠标，可同时使用电脑
- **多模拟器适配**：MuMu / 雷电 / 蓝叠 / 夜神 / 逍遥 / Android Studio 等，支持一键扫描 ADB 端口
- **Chromium 界面**：QtWebEngine 渲染 HTML/CSS，毛玻璃、极光背景、现代动效
- **分层感知（v3）**：语义区域约束 + 模板/颜色结构特征 + 多帧共识迟滞，
  命中后自校准缩放与 ROI 并记忆（带全局缩放先验），比满屏匹配更准更快、抗动画抖动
- **OCR 文字判阶段（v3.1）**：RapidOCR 按锚点条带识别「战斗结果」「下一步」「助战选择」等
  中文关键词，模板失配时兜底并给出点击位置；文字抗缩放/抗背景，只在需要时启用
- **结构化状态机（v3）**：每个阶段只响应登记过的事件，按当前状态约束感知搜索范围，
  全局中断与流程声明分离，杜绝无关画面误触；流程集中在 `app/scenes.py`，易扩展
- 内置识别模板，开箱即用，无需逐个录制
- 「持续 n 秒」防抖折算为共识帧数，结算动画再花也不会误触
- 助战 1/2/3 行分别录入，软件内一键切换（运行中也可换）
- 没体力自动吃黄金果实补体力
- 设备 / 阈值 / 助战行 / 全局热键等设置自动记忆

## 自动化流程（每局结束后循环）

```
战斗结束 → 识别「战斗结果」标题持续 n 秒 → 点击设备画面中央（结算第1、2页各点一次）
        → 识别「请点击游戏界面」持续 n 秒 → 点击设备画面中央
        → 识别「下一步」持续 n 秒 → 点击识别位置（出现几次点几次）
        → 识别「连续出击」持续 n 秒 → 点击识别位置
        → [没体力时] 弹出行动力回复 → 点击「黄金果实」→ 点击「决定」
        → 识别「助战选择」→ 点击玩家录入的助战位置
        → 下一把战斗开始（玩家手动打）
```

- **持续 n 秒**：识别到目标需在画面上连续稳定显示 n 秒才点击（软件内可调，默认 1 秒），
  避免结算动画过程中误触。
- **内置模板**：战斗结果 / 下一步 / 连续出击 / 助战选择 四个文字模板已随软件内置，
  开箱即用；如识别不理想可在界面上框选覆盖为自定义模板（自定义优先于内置）。

## 运行环境

- Windows 10/11，Python 3.10+
- FGO 运行在安卓模拟器（MuMu / 雷电 / 蓝叠 / 夜神 / 逍遥 / Android Studio 等），横屏
- 模拟器需开启 ADB 调试；HFA 会自动查找 `adb.exe`，也可在设置页手动指定路径
- v2 不控制 Windows 鼠标，所有点击均通过 ADB 在模拟器内部完成

## 安装与启动

```powershell
cd fgo-assistant
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

## 使用步骤

1. 启动模拟器并进入 FGO，确认模拟器已开启 ADB 调试。
2. 在 **设置 → ADB / 模拟器** 确认 `adb.exe` 路径，点「扫描常见模拟器端口」。
3. 在「自动结算」或「友情召唤」页选择目标设备；状态栏显示在线设备数即为成功。
4. **录入助战位置**（唯一必须手动做的）：在「助战位置」卡片点「框选」，
   软件会显示设备当前截图，直接拖拽选区即可。可只录一行，也可以三行都录；
   用「第 1/2/3 行」切换要点的行，**运行中也能随时切换**。
5. 点 **开始运行**。程序开始监控设备画面，你手动打完这一把即可，结算流程全部自动。
6. 点 **结束运行** 停止；也可以按全局热键（默认 F5 / F6）随时切换。

> 设备、阈值、持续秒数、助战行、热键会自动保存在 `config.json`，下次打开自动恢复。

## 调参

- **识别阈值**：默认 0.80。把别的界面误认成按钮 → 调高；该点的时候没点 → 调低。
- 运行日志会打印每次命中的模板和匹配得分，方便定位问题。
- 换模拟器分辨率后需要重新录制所有模板。

## 打包成 EXE

项目根目录的 `build_exe.ps1` 是一键打包脚本（PyInstaller）：

```powershell
powershell -ExecutionPolicy Bypass -File build_exe.ps1
```

产物在 `dist\HFA.exe`（单文件，v2 起含 Chromium/WebEngine，体积更大，双击即可运行，无需装 Python）。

**打包后还能改吗？**

- **模板图 / meta.json 可以直接改**：exe 运行时会在自己旁边创建
  `assets\templates\`，里面的 png 模板可以直接替换、删除，meta.json 可以编辑，
  不需要重新打包。
- **改程序逻辑需要重新打包**：修改源码后重跑一次 `build_exe.ps1` 即可，几十秒出新包。
- 想改成「文件夹版」（启动更快、体积分散）：把脚本里的 `--onefile` 改成 `--onedir`。

## 目录结构

```
fgo-assistant/
├── main.py                  # 入口（含 DPI 感知）
├── requirements.txt
├── ui_web/                  # Chromium 前端：index.html / styles.css / app.js
├── app/
│   ├── adb.py               # ADB 设备发现 + 设备内截图/点击/滑动
│   ├── device_crop.py       # 应用内设备截图框选
│   ├── perception.py        # 分层感知：ROI 自校准 + 模板/颜色/可选OCR + 多帧共识
│   ├── state_machine.py     # 结构化有限状态机（合法转移 / 中断 / 周期动作）
│   ├── scenes.py            # 场景与流程声明（结算 / 友情召唤）
│   ├── engine_base.py       # 引擎公共基座：采集→感知→决策→执行
│   ├── recognizer.py        # 底层 OpenCV 模板匹配（供框选等复用）
│   ├── actor.py             # 比例坐标换算（无鼠标控制）
│   ├── fgo_engine.py        # 结算引擎（装配 scenes 与 engine_base）
│   ├── friend_engine.py     # 友情召唤引擎（装配 scenes 与 engine_base）
│   ├── hotkeys.py           # Windows 全局热键
│   └── main_window.py       # QtWebEngine 宿主 + QWebChannel 后端
└── assets/templates/        # 录制的模板图 + meta.json（助战位置 / region 自校准）
```

## 免责声明

本工具仅供学习交流。使用第三方辅助存在违反游戏用户协议、导致账号被封的风险，
请自行斟酌，后果自负。
