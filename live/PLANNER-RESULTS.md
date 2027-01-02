# Qwen4 MLX 本地桌面实验记录（2027-01-01 ~ 2027-01-02）

测试环境：Apple Silicon M4、macOS 15.5、1280×736 视频帧（100 ms 采集间隔）、本地权重 `Qwen4-35B-A3B-MLX-4bit`、无 `LIVE_OPERATOR`、保留真实杂乱桌面（不预置空白/特定前景应用）。

> 注：以下自动化轮次通过 `live/mac/.build/release/Live run --hid` 执行，不计入要求“可见面板手动收题”的正式对照组。

## 一、核心指标对比

| 轮次 | 模式与关键配置 | 时长 | Executor 轮次 | Executor tokens (中位/总) | 首 token (中位 / 最长) | 单轮总耗时 (中位 / 最长) | `prepared` / `cut` 命中 | Planner 表现 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| R1 | 开 thinking (`effort="low"`) + 旧 `pointer.py` + `keep=[16,64]` | 58 min | 120 | 318 / 45,279 | 3.20s / 37.00s | 12.40s / 47.50s | `0` / `0/4`（均掉回 1094） | — |
| R2 | 关 thinking (`effort="off"`) + 完整 RIL + `full_keep=4, keep=[12,32]` + 隔离 `"prepare"` | 10 min | 132 | 9 / 1,100 | 2.97s / 6.01s | 3.17s / 6.13s | `70` / `5/5`（3.0–4.0s） | — |
| R3 | 同 R2 重试（PPT 任务） | 10 min | 141 | 8 / 1,018 | 2.89s / 5.96s | 3.06s / 5.98s | `73` / `6/6`（2.8–2.9s） | — |
| R4 | `Planner → Executor` v1（PPT 任务，真实 `Books` 桌面，无硬编码软件） | 10 min | 120 | 10 / 964 | 3.00s / 8.80s | 4.03s / 11.17s | 正常 | `10/10 json=ok`（7.7–10.0s） |
| R5 | `Planner → Executor` v2 场景 A（3 页带图视觉杂志风 PPT） | 10 min | 110 | — | 3.21s / 7.32s | 4.05s / 9.08s | 正常 | `11` 次（中位 9.26s，`10/11 json=ok`），拦截 1 次 Codex `return` |
| R6 | `Planner → Executor` v2 场景 B（上海过去一年平均气温 + Excel 折线图） | 10 min | 122 | — | 2.97s / 5.92s | 3.94s / 6.76s | 正常 | `10` 次（中位 9.14s，`9/10 json=ok`） |
| R7 | `Planner → Executor` v3 场景 B 复测（`Hands.swift` 中文 AX 直写 + `_ProxyLink` 按 ID 去重 + 早停 + JSON 自动重试） | 10 min | 108 | — | 3.00s / 5.79s | **3.25s / 6.28s** | 正常 | `11` 次（中位 **6.91s**，`early_verify=[5]`，`oob=0`，`guard_blocked=0`） |
| R8 | `b398b1c` 场景 B 复测（全文本 `withASCIIInputSource`） | 10 min | 104（实际 `acts=1`） | — | — | — | — | 主线程 `usleep` 未泵送 `RunLoop.main` 致 `DispatchQueue.main.sync` 死锁（已修复于 `c14cbe2`） |
| R9 | `c14cbe2` 场景 B 复测（`RunLoop.main.run` 修复死锁） | 10 min | 128 | 9 / 1,120 | 2.94s / 6.00s | 3.15s / 6.07s | 单步未触 `cut` | `14` 次（中位 7.20s，`0` 泄漏），`6` ax + `142` `tis_ascii` 零死锁；收集到上海宝山 2024–2026 气温并主动避开 Cloudflare 验证 |
| R10 | `2fda151` 场景 A 复测（流式批量 ASCII 输入源 + `VERIFY` 区分当前步） | 10 min | **140** | 10 / 1,204 | **2.85s** / 6.02s | **3.06s** / 6.24s | `shrunk=1` | `11` 次（中位 8.18s，`10/11 json=ok`），`txt=9 / tis_ascii=9`（1:1）；打开 PowerPoint 并输入中文标题，推进至 `step 3/6` |
| R11 | `182f779` 场景 B 复测（JSON 末尾 `}` 闭合修复 + 增量重规划保留已完成步） | 10 min | **140** | 10 / 1,431 | 2.88s / 5.77s | 3.14s / 5.81s | `shrunk=1` | `12` 次（中位 7.36s，`11/12 json=ok`），`txt=5 / tis_ascii=5`（1:1）；`REPLAN (kept 2 done)` 保留进度并推进至 `step 5/6`，启动 Excel（暴露 `9` 次 `ctrl+c` 平台快捷键误用） |
| R12 | `cfcc6f5` 场景 B 复测（macOS `cmd` 快捷键平台提示词） | 10 min | 132 | 10 / 1,291 | **2.82s** / 6.26s | **3.03s** / 6.47s | `shrunk=1` | **`16/16 json=ok`**（中位 7.63s），**`ctrl=0, cmd=9`**，`txt=2 / tis_ascii=2`（1:1），`oob=0`，连续 3 次 `REPLAN (kept 2 done)`；卡在 Excel `Open recovered workbooks?` 横幅重复点击 `975,208`（`early_verify` 6 次） |
| R13 | `5ea3567` 场景 B（只读 AX 辅助 + 防编造 + 重复点击避让，用户手动叫停） | ~7 min（中断） | — | — | — | — | — | 物理护栏拦截误入 `com.google.antigravity`；Chrome 触发 `4` 次 `AX hints attached: 25 controls`；`ctrl=0, cmd=27`；遇到 Google CAPTCHA 主动改用百度；暴露 `keydown!Return` 无超时连发及中英混排 `ax`/`tis_ascii` 交替覆写（已在后续 Codex 后台隔离路线修复） |
| BG | 后台窗口隔离自检（`Live bg-check`：`postToPid` + `WindowBinding` + `Overlay` 独立虚拟光标） | ~5s | — | — | — | — | — | **`focusUnchanged=true`**、**`mouseMovedPx=0.00`**、**`inputSourceUnchanged=true`**、后台中英混排 `text=上海2024年平均气温 test` 100% 精确输入；默认拒绝全局 `--hid` |
| BG2 | 双后台窗口动态热切换（`Hands.rebind` + `bind_window` + `Overlay` 跟随） | ~6s | — | — | — | — | — | 两个后台窗口（`74073`→`74074`、`74117`→`74118`）**`switched=true`**、双窗均完整收到 `上海2024年平均气温 test`、**`focusUnchanged=true`**、**`inputSourceUnchanged=true`**（用户在测试期间自由移动鼠标未受干扰） |
| R14 | `7da5fb6` 后台 Chrome（`--window 4072`，首次真实多应用启动） | ~2 min（定位修复） | — | — | — | — | — | `BIND_WINDOW -> com.google.chrome` 成功，前台焦点自由切换零干扰；暴露服务端护栏仍按前台应用校验误杀了发往后台 Chrome 的 `cmd+l`/`type!`（已修复于 `c3099ab`） |
| R15 | `c3099ab` 后台 Chrome（护栏/AX 改为绑定窗口作用域） | ~2 min（定位修复） | 3（可见） | — | — | — | — | **零 `GUARD blocked` 误杀**，前台 `com.openai.codex:80876` 与 `SCIM.ITABC` 零变化；暴露 `Live run` 漏接 `eyes.onBlind` 自动重捕 |
| R16 | 后台 Chrome + `eyes.onBlind` 自动重捕 | 5 min | 64 | 5 / 412 | 3.24s / 8.22s | 3.36s / 8.39s | `shrunk=1` | **`FRONT_BEFORE=FRONT_AFTER=com.openai.codex:80876`**、**`4/4` 后台 `AX hints: 25 controls`**、**`4/4 json=ok`**；暴露 `WindowInput` 一刀切拒绝了 `key!`/`type!`（`32` 次报错） |
| R17 | 后台 Chrome + `allowKeys` 放行安全快捷键与 `type!` | 5 min | 65（`delivered=2`） | 5 / 446 | 2.98s / 6.16s | 3.17s / 6.39s | `shrunk=1` | **`pointer navigation` 错误归零**、**`6/6 json=ok`**、`4/4` 后台 `AX hints: 25 controls`、拦截孤立 `keydown!ctrl,l` 与泄漏标签；第 `2` 步 `key!cmd,l` 后 Chrome 变为前台致 `inBackground` 护栏静默拒收后续 `63` 步（已在 `Session.swift` 补齐 `refused` 客户端日志记录） |
| R18 | `Hands.swift` 后台 AX 原生动作（`tryAXClick` / `tryAXType`） | ~90s（定位修复） | 23（可见） | — | — | — | — | **`bg path=ax_focus` 穿透后台 Chrome**，首次将 **`"Shanghai monthly average temperature 2024 2025"`** 完整写入 Chrome 地址栏并由 Planner 确认；暴露后台 Chrome 丢弃 `postToPid` 的 `Return`（已补 `kAXConfirmAction`） |
| R19 | `c533a9e`（`setActivationPolicy(.accessory)` + `kAXConfirmAction`） | ~60s（验证上屏） | 14（可见） | — | — | — | — | **`OVERLAY_ONSCREEN_WINDOWS=1`（`layer=1000, 2560×1330`）** 实锤虚拟光标面板已由 WindowServer 合成上屏；因起始时 Chrome 位于前台，`inBackground` 护栏按设计暂停投递；同时验证 Planner 自动输出结构化 `{"step": "...", "app": "com.microsoft.Excel"}` |
| CDP | 轻量后台 Chrome CDP 通道（`live/backends/cdp.py` 独立回环实例 `127.0.0.1:9222`） | ~5s | — | — | — | — | — | 毫秒级后台 `Page.navigate` + `Runtime.evaluate` 读页；精确识别 Cloudflare `"Just a moment..."` 为 **`captcha=true`**；已启动实例导航 `example.com` 全程 **`focusUnchanged=true`**；临时实例退出清理完毕，未触碰用户个人 Chrome |
| R20 | `7b0ae6f` 独立 CDP Chrome（`pid=5300`）+ 视频流 + 虚拟光标 + 动态切窗全流程 | 8 min | 98（`delivered=0`） | 10 / 692 | 3.42s / 6.75s | 3.52s / 7.09s | `shrunk=1` | **`[cdp] insert_text (12 chars)` + `[cdp] press_enter` 20s 完成百度搜索**，`7/7 page read` 成功，`8/9 json=ok`；卡在 `open -g -n` 致 `pid=5300` 位于前台、`94/98` 次非 CDP 点击/滚动被 `inBackground` 拒收，以及百度 `innerText` 前段被导航/热搜占据 |

## 二、已确认并修复的通用问题

1. **Thinking 默认开启与预热不对齐**：`live/backends/mlx.py` 本地默认改为 `effort="off"`，`warm()` 对齐配置，单轮生成 token 降 **97.6%**、耗时提速约 **3.9×**。
2. **KV cache `prepare` 槽位冲突与 `cut` 失配**：窗口改为 `full_keep=4, keep=[12, 32]`，为 `prepare()` 引入隔离槽位 `"prepare"` 并在 `c.cut` 切换时晋升为 `"history"`；R2/R3 合计 **`11/11` 次 `cut` 全命中（2.8–4.0s）**。
3. **长程规划迷失与跨应用误触**：新增可选 `live/backends/mlx_planner.py`（`options["planner"]=True` 启用，不硬编码特定办公软件），通过只读 `lsappinfo` 对 AI 助手、IDE、终端做物理拦截（实测 R5 成功拦截 `com.openai.codex` 中的 `key!return`），并严禁操作/绕过 CAPTCHA 滑块验证。
4. **流式重传导致护栏/越界重复计数**：`_ProxyLink` 按动作 ID `n` 缓存终态决策后，R7 中位单轮总耗时从 `4.05s` 降至 **`3.25s`**（消除冗余 `lsappinfo` 调用），`oob` 虚报清零。
5. **Planner JSON 偶发缺失**：`_ask_planner` 在 `json=missing` 时自动以 `effort="off"` 重试 1 次；R7 中 `PLAN` 从缺失恢复至 `5.56s / 156 tok (json=ok)`，随后 `8/8 VERIFY` 一次通过。
6. **macOS 中文拼音输入法 (`SCIM.ITABC`) 吞字**：`live/mac/Sources/Live/Hands.swift` 优先通过 `kAXSelectedTextAttribute` 直写非 ASCII 文本，其余文本（含纯 ASCII 网址/英文）统一在主线程临时切换至系统 ASCII 输入源（如 `ABC`）并使用 `.privateState` 事件源逐字符发送后切回原输入源（零剪贴板污染）。
7. **防推理标签泄漏进 `type!`**：在 R7 中捕获 4 次 `«type!")</think>...»`（模型将思考独白漏入 `type!`），已在 `mlx_planner.py` 中直接拦截并记录 `guard_blocked`。
8. **`Live run` CLI 主线程死锁修复**：`live/mac/Sources/Live/main.swift` 将 `usleep(20_000)` 改为 `RunLoop.main.run(until:)`，彻底消除 `DispatchQueue.main.sync` 切换输入源死锁（R9 实测 `148` 次 `type path=` 零死锁）。
9. **流式 `type!` 批量输入源切换**：`Hands.swift` 在流式文本期间复用已切换的 ASCII 输入源，遇非文本动作、`drop()`/`letGo()` 或空闲 `250ms` 自动恢复原输入源。`tis_ascii` 切换次数从 R9 的 `142` 次降至 R10 **`9/9`**、R11 **`5/5`**（精确 1:1 对应 `type!` 次数），系统输入源结束后自动恢复为 `SCIM.ITABC`。
10. **`VERIFY` 步骤语义与增量重规划**：`mlx_planner.py` 明确区分“当前步骤完成”与“整体目标完成”，补齐 JSON 末尾缺失的 `}`，并新增 `_replan_from_progress` 在连续 `retry` 耗尽时保留 `completed_steps`（R11 实锤 `REPLAN (kept 2 done)` 并推进至 `step 5/6`）。
11. **macOS 快捷键平台提示词**：R11 中模型选定气温表后连续 9 次误发 `ctrl+c`（含 1 次 `keydown!ctrl,c`）。已按 `sys.platform == "darwin"` 动态注入 macOS `cmd` 快捷键提示；R12 实测 **`ctrl=0, cmd=9`**，彻底消除误用。
12. **防凭记忆编造数据与重复点击避让**：R12 暴露 Planner 在需要收集外部数据时直接内联了记忆中的月均气温数值，以及遇到 Excel 横幅弹窗时 6 次早停仍回到相同坐标 `975,208`；已在 `mlx_planner.py` 中补充通用约束（外部数据必须查证真实来源；重复无变化时改用不同控件或键盘操作）。
13. **Codex 路线后台隔离与独立虚拟光标**：复用 `WindowBinding.swift`（`postToPid` + `windowNumber` + `CGEventSetWindowLocation` + `localKeyState`），在 `App.swift` 与 `main.swift` 的 `--window` 后台模式中默认挂载 `Overlay.shared` 独立虚拟光标（`.nonactivatingPanel` + `ignoresMouseEvents = true`）；CLI `run` 默认拒绝全局 `--hid`（需显式 `--allow-global-hid`）。
14. **按键无限连发与混排覆写修复**：`Hands.swift` 的 `autorepeat()` 新增 `1.2s` 最大按住超时自动释放安全阀，`mlx_planner.py` 拦截孤立非修饰键 `keydown!`；`pid != nil` 后台模式下严禁调用 `TISSelectInputSource` 切全局输入源，统一用私有事件源 `postToPid` 投递中英混排文本（后台自检 `text=上海2024年平均气温 test` 完整精确、`focusUnchanged=true`、`mouseMovedPx=0.00`、`inputSourceUnchanged=true`）。
15. **后台绑定护栏/AX 作用域、自动重捕与 `allowKeys`**：
    - `mlx_planner.py` 接收客户端 `bound_window`/`bound_ok` 确认后，护栏校验与 `Live ax --app <bundleID>` 均仅面向后台绑定目标本身，不再受用户前台 Codex/Antigravity 窗口影响（R16 全程 5 分钟 `FRONT_BEFORE=FRONT_AFTER=com.openai.codex:80876`、`4/4` 次直读后台 Chrome `25` 个控件）；
    - `main.swift` 补齐 `eyes.onBlind` 自动重捕、`--window` 大小写不敏感匹配已运行进程、以及 `Session.swift` 记录 `refused` 拒收原因；
    - `Hands.swift` 新增 `allowKeys` 在 `--window` 后台模式放行安全单次快捷键与 `type!`（保留越界校验并继续拦截 `cmd+q/tab/space/h/m` 与孤立 `keydown!`）。
16. **分层通道：接入轻量 Chrome CDP 后台客户端**：对标 Codex / Gemini / OpenCode 分层架构，新增 [cdp.py](file:///Users/andrewyeoh/Werk/projects/FlashCUA-mlx/live/backends/cdp.py)（仅允许 `127.0.0.1`/`localhost` 与 `http`/`https`，支持独立临时 profile `open -g -n` 启动，不碰用户个人 Chrome）并集成进 [mlx_planner.py](file:///Users/andrewyeoh/Werk/projects/FlashCUA-mlx/live/backends/mlx_planner.py)（支持 `{step, app, url}` 直接后台跳转、透明拦截 Chrome 的 URL / `insertText` / `Enter` / `Cmd+L`、`VERIFY` 自动读页文本及 Cloudflare/reCAPTCHA 识别告警）；`server.py` 白名单补充 `cdp_actions` 计数。

## 三、R20 全流程实测卡点清单（CDP + 视频流）

1. **启动前台化导致 `inBackground` 全拒（`94/98` 次）**：`open -g -n -a "Google Chrome"` 首次拉起 `pid=5300` 后仍成为前台应用；而网页内 `click!`、`scroll!`、`Escape` 仍走 `WindowBinding`/`postToPid`（受 `inBackground` 校验拦截），导致客户端 `acts=98, delivered=0`（仅 `cdp_actions=2` 实际抵达 Chrome）。**修法**：将 Chrome 内的 `click!` / `scroll!` / `Escape` 一并路由到 `CDPClient`（不依赖 `inBackground` 鼠标投递）。
2. **弹窗关闭受阻（卡在 step 2 约 `6 min`）**：Google 翻译弹窗遮挡百度搜索结果，`6` 次 `VERIFY` 均要求点右上角 `X` 或按 `Escape`，但因卡点 1 均被拒收。
3. **搜索结果正文信噪比低**：`read_page_text()` 取 `document.body.innerText[:1500]` 时，百度页面前段被导航栏与热搜榜（1–15）占满，真正的搜索结果与链接未进入 Planner 视野。**修法**：提取主内容区（如 `main` / `#content_left` / `article`）并附带前 8 条 `{text, href}` 链接供 Planner 直接 `CDP.navigate`。
4. **重捕后客户端 stdout 动作日志中断**：`recaptured window com.google.chrome pid=5300` 后客户端 `onAction` 停止打印 stdout（服务端仍正常推进至 `98` 轮）。
5. **跨应用切窗未触发**：因卡点 1–2 始终停留在浏览器 step 2，本轮未能进入 `bind_window -> com.microsoft.excel` 阶段，桌面无新增 `.xlsx`。

## 三、待解决问题（诚实边界）

- **端到端任务尚未在 10 分钟内完成交付**：两个开放任务（3 页带图杂志风 PPT、上海过去一年平均气温 Excel 折线图）均未在桌面保存最终文件。
- **网页/富文本输入与点击定位**：R9–R12 已证实中英文输入（百度/Chrome/Spotlight/PowerPoint）均可完整上屏，macOS `cmd` 快捷键提示词已在 R12 达成 `ctrl=0, cmd=9`，Planner 达 `16/16 json=ok`。当前最主要瓶颈转为 **精细 UI 控件 grounding**（如 Excel `Open recovered workbooks?` 横幅按钮反复点击偏移坐标 `975,208`）以及 Planner 偶发跳过查证步骤直接凭记忆填数（已补提示词约束，待下一轮验证）。
- **坐标体系**：仓库跨模型存在 `0..999`（Glimmer/DeepSeek）、`PIXELS`（Qwen4 帧像素 `0..1279, 0..735`，prompt 历史写 `1280x720`）、`0..1000`（GUI-Owl 适配器内换算）。Qwen4 偶发输出越界 Y 坐标（如 `778/967/971`），现已由 `mlx_planner` 拦截并反馈合法像素范围。
- **隐私与日志**：未提交任何屏幕截图、密钥、用户文件或 `live/.run/` 私有日志。
