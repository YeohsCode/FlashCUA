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

## 二、已确认并修复的通用问题

1. **Thinking 默认开启与预热不对齐**：`live/backends/mlx.py` 本地默认改为 `effort="off"`，`warm()` 对齐配置，单轮生成 token 降 **97.6%**、耗时提速约 **3.9×**。
2. **KV cache `prepare` 槽位冲突与 `cut` 失配**：窗口改为 `full_keep=4, keep=[12, 32]`，为 `prepare()` 引入隔离槽位 `"prepare"` 并在 `c.cut` 切换时晋升为 `"history"`；R2/R3 合计 **`11/11` 次 `cut` 全命中（2.8–4.0s）**。
3. **长程规划迷失与跨应用误触**：新增可选 `live/backends/mlx_planner.py`（`options["planner"]=True` 启用，不硬编码特定办公软件），通过只读 `lsappinfo` 对 AI 助手、IDE、终端做物理拦截（实测 R5 成功拦截 `com.openai.codex` 中的 `key!return`），并严禁操作/绕过 CAPTCHA 滑块验证。
4. **流式重传导致护栏/越界重复计数**：`_ProxyLink` 按动作 ID `n` 缓存终态决策后，R7 中位单轮总耗时从 `4.05s` 降至 **`3.25s`**（消除冗余 `lsappinfo` 调用），`oob` 虚报清零。
5. **Planner JSON 偶发缺失**：`_ask_planner` 在 `json=missing` 时自动以 `effort="off"` 重试 1 次；R7 中 `PLAN` 从缺失恢复至 `5.56s / 156 tok (json=ok)`，随后 `8/8 VERIFY` 一次通过。
6. **macOS 中文拼音输入法 (`SCIM.ITABC`) 吞字**：`live/mac/Sources/Live/Hands.swift` 优先通过 `kAXSelectedTextAttribute` 直写非 ASCII 文本，其余文本（含纯 ASCII 网址/英文）统一在主线程临时切换至系统 ASCII 输入源（如 `ABC`）并使用 `.privateState` 事件源逐字符发送后切回原输入源（零剪贴板污染）。
7. **防推理标签泄漏进 `type!`**：在 R7 中捕获 4 次 `«type!")</think>...»`（模型将思考独白漏入 `type!`），已在 `mlx_planner.py` 中直接拦截并记录 `guard_blocked`。

## 三、待解决问题（诚实边界）

- **端到端任务尚未在 10 分钟内完成交付**：两个开放任务（3 页带图杂志风 PPT、上海过去一年平均气温 Excel 折线图）均未在桌面保存最终文件。
- **网页/富文本输入与点击定位**：R7 中即便在百度首页仍多次出现“点击搜索框后输入为空”（待验证本轮新增的“全文本 `withASCIIInputSource`”在 Safari/Chrome/Excel/PowerPoint 中的真实命中率）。
- **坐标体系**：仓库跨模型存在 `0..999`（Glimmer/DeepSeek）、`PIXELS`（Qwen4 帧像素 `0..1279, 0..735`，prompt 历史写 `1280x720`）、`0..1000`（GUI-Owl 适配器内换算）。Qwen4 偶发输出越界 Y 坐标（如 `778/967/971`），现已由 `mlx_planner` 拦截并反馈合法像素范围。
- **隐私与日志**：未提交任何屏幕截图、密钥、用户文件或 `live/.run/` 私有日志。
