# 在 Mac 上使用 MiniCPM-o 5.5 与 FlashCUA Live

先看[实测结果](MINICPM-O-5.5-RESULTS.md)。当前为实验后端。默认只观察，麦克风关闭。启用控制会操作主显示器上的真实前台，可能改变活动应用和指针位置。测试前请保护未保存内容。闭合状态由面板的屏幕共享和麦克风指示确认。

## 默认组件树辅助

本机桌面默认先用 macOS 辅助功能（AX）核对模型选择的名称和范围。模型仍接收实时视频，桌面动作由可见客户端投递。AX 不执行操作。默认只读，控制仍需 `--allow-input`。详见[定位机制和实测](AX-GROUNDING.md)。

## 依赖与构建

本机验证环境为 Apple Silicon、macOS 15.5、SDK 15.2、Swift 6.0.3、Rust、CMake 和 arm64 CPython 3.12。下列命令在仓库根目录执行。依赖和模型已具备时可离线启动。

```sh
test -x .venv/bin/python || uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r tools/requirements-omni.txt
(cd live/net && CARGO_TARGET_DIR=target cargo build --release --locked)
(cd live/mac && swift build -c release && bash bundle.sh --preview)
live/mac/.build/LivePreview.app/Contents/MacOS/LivePreview access
live/build_omni.sh
# --screen-text 和 --pointer-zoom 需要本机文字识别库
swiftc -O -emit-library -module-name LiveScreenText live/omni/ScreenText.swift -o live/mac/.build/libLiveScreenText.dylib
```

- [引擎构建器](build_omni.sh)校验 OpenBMB 固定提交的 Git 树，在 `live/.run/` 下独立解包并应用[补丁](omni/live-memory.patch)。离线构建可提前设置 `OMNI_SOURCE` 指向已有该树对象的本地 Git 仓库。保留整个构建目录，默认声线文件在源码树内。把最后打印的 `export OMNI_SERVER=…` 用于服务终端。
- 设置 `OMNI_MODEL` 指向[官方 GGUF](https://huggingface.co/openbmb/MiniCPM-o-5_5-gguf/tree/002d2dcc2976b2a8619b6ee9d8fd6e9898a9557b)的本地目录。按[清单](omni/manifest.json)保留相对路径。启动器在每次启动前验证主模型、视觉、音频、TTS 和声码器的大小与 SHA-256。标准 Q4_K_M 用 Metal 驻留。无需 LES、CUDA、云端密钥或外部 ASR。工具双工未使用推测解码。
- 独立的 `dev.openlive.mac.preview` 不会覆盖已安装的 Live。已有签名证书时，在首次打包前把 `LIVE_PREVIEW_SIGN_IDENTITY` 固定为同一有效身份，签名失败将中止打包。未设置则临时签名，重新构建可能触发 macOS 再次授权。仅改后端时直接复用客户端。预检缺少授权时，`--require-access` 会退出，系统权限由用户控制。

## 启动与停止

服务终端先设置上述两个路径。工作目录可用 `LIVE_RUN` 指定，端口可用 `LIVE_PORT` 指定。默认在 `live/.run` 发布只有当前用户可读的连接文件。出现 `Local endpoint` 才表示已实测音视频单元并完成能力握手。连接文件含临时凭据，请勿分享。

```sh
live/omni.sh serve
```

在另一终端启动可见面板。指定 `LIVE_RUN` 时将下面的端点改成同一目录的绝对路径。

```sh
live/mac/.build/LivePreview.app/Contents/MacOS/LivePreview app \
  --desktop --require-access --size 1280x736 --tick 100 \
  --endpoint "$PWD/live/.run/endpoint.json"
```

1. **Observe** 只接受提问和位置提议。面板发送文字后开始采集。眼睛按钮显示实际采集的预览，预览和 Live 自身不会被回采。前台应用名仅供用户核对。
2. **Control** 由服务端的 `--allow-input` 显式开启。可在客户端加 `--allow-apps com.example.Editor,com.apple.dock --protect-open`，将接收范围限制为列出的应用，保护面板启动前已经存在的普通窗口。替换示例 ID 后再运行。列表由客户端在投递时检查。严格测试还在服务端设置 `LIVE_DESKTOP_APP` 和 `LIVE_PROTECT_OPEN=1` 限制组件查询与输入。允许 Dock 参与时，从其他应用出发的首次启动可能打开错误应用。限制到一个目标应用和 Dock 时，进入该目标后禁止再次点启动器。前台离开允许范围后自动暂停，不能因切回来而自行恢复。窗口身份和几何检查无法保证所有弹窗、菜单或文档内编辑的安全。首次对受保护窗口的动作会触发暂停。用户手动输入时活动任务停止。
3. **语音** 在服务端加 `--voice` 启用语音生成和麦克风按钮。未点 Talk 时发送静音。麦克风需用户在面板开启，Mute 关闭采集。可在工作时继续输入文字。检测到语音先撤销排队动作和播放，再由模型区分指令、追问、停止和噪声。在客户端环境设置 `LIVE_AUDIO_METRICS=1` 可查看音频排队、播放、非静音回调、取消耗时和采样点数，不保留声音。系统播放回调无法证明用户实际听见，或证明外放回声已消除。
4. **Stop** 撤销动作，仍允许观察。**Pause** 关闭采集、播放和本次连接。过载和断流也会暂停。再发送请求会开新连接。测试结束先暂停、退出面板，再在服务终端发送中断信号。保留用户应用和文稿。切回 [Qwen4 MLX](MLX.md) 时用 `live/mlx.sh serve --desktop` 和相同的客户端桌面参数，启动时显式指定 `--engine "Qwen4 · MLX"`。没有自动回退。

## 模型输入与调试

- Swift 采集主屏视频，Rust QUIC 经本机回环传输增量帧。Python 持续还原画面。官方 O5 双工每秒接收一个单元，包括最新完整图像、16 kHz 单声道音频、文字和工具反馈。客户端每 100 ms 采集不代表模型每秒消费 10 张图。语音返回 24 kHz 有序 PCM，播放使用可取消的 360 ms 缓冲。
- WebSocket 会话维持模型原生 KV。上下文 16,384，默认 `kv_surgery`，高低阈值为 10,500 和 6,100 个实际占用单元。工具参数生成期间延后裁剪。普通更正保留已提交历史，停止和新连接隔离任务。声线缓存独立于任务 KV。
- 5.5 使用视频源帧的整数像素，原点在左上角。1280×736 帧的右下角为 (1279,735)，2560×1472 帧的右下角为 (2559,1471)。只读提议、鼠标、拖动两端、滚动位置、编号和文字定位共用这套范围。图集的附加区域不能作为桌面坐标。会话中的实际视频尺寸与握手不符会停止操作。
- 新服务通过本地端点声明 `pixel_coordinates=true`。新版 Live 使用 `omni=2`，携带 `frame_size=[宽,高]`。旧版 Live 仍可用 `omni=1` 连接，新服务按首帧确定给模型的像素范围，仅在向旧版返回动作或位置时转换到旧范围。新版 Live 连接旧服务时也保留旧协议。
- `--slices` 控制视觉切片参数。值 2 在本机主屏上可能产生 3 个视觉块。默认 1。`--budget` 设置每秒非语音解码上限，省略时采用官方默认。`--point-tools` 让一个位置使用单一严格的坐标字段。`--marks` 实验性地从本帧像素提取轮廓，给模型输入加可选编号。`--only-marks` 要求单击或只读提议使用编号，双击、右击等仍需坐标。`--gallery` 把同帧全部候选放大到桌面图像下方，要求单击通过编号选择，执行器只接受原桌面坐标。模型仍需选择目标。编号或附近画面变化则丢弃。预览始终显示未经加标的原始视频。
- 同一会话中的新文字或语音起点用带 `live-cut-` 事件 ID 的 `input.standalone_event` 表达。上个发言未结束时，引擎在该秒按照 FC 协议封闭旧发言，返回 `live_interrupted`。服务保留更正和历史，拒收旧单元和收尾单元的动作及尾音。启动时强制校验 `live_interrupt` 能力。升级此补丁需要重新执行 `live/build_omni.sh`。
- 可选 `--pointer-head live/.run/o5-pointer/spelling.npz` 让 5.5 提出简短的目标描述，本机小型定位头读取同一帧的视觉特征给出只读坐标。默认关闭。需要用本版 `live/build_omni.sh` 重新构建推理服务并[训练定位头](../tools/o5_grounding/README.md)。限单视觉块，与坐标工具、外部编号和 `--screen-text` 互斥。单独使用时禁止桌面输入。启动前会检查服务的两项能力。模型、词表缓存和本地权重不随源码分发。
- `--pointer-head live/.run/o5-pointer/plain.npz --pointer-zoom` 启用[多尺度实验](../tools/o5_grounding/ZOOM-RESULTS.md)。需额外构建 `vpm` 和上面的文字识别库。没有对应的 AX 控件时，视觉路径要求定位头与唯一文字标签相符。追加 `--zoom-text` 允许用局部文字二次复核确认落点。仅再加 `--allow-input` 才允许输入。图标搜索会暂时把模型看到的画面切换为编号放大图。桌面控制会移动实际鼠标。三页带图任务尚未跑通。
- 可选 `--screen-text` 让模型直接提出完整文字标签，再由机器上的 Apple Vision 对 Live 解码得到的原始 RGB 像素做精确匹配。模型须自己选择目标和原文。识别不连接应用、文件或控件树，也不把识别出的所有屏幕文字发送给模型。重名、部分匹配、低置信度、局部内容变化或过期时拒绝。开启这一项时在内存中最多额外保留最近 4 个单元的原始图像引用，断开时清空。小字号可在客户端改用 `--size 2560x1472`，对照时记录分辨率。
- 只接收完整且通过校验的工具调用。投递、失败、画面变化、模型自报和人工整题核验分开统计。仅有画面变化也无法证明编辑正确。默认服务日志不记录正文、音视频、工具参数或模型思考。不要在日常桌面上打开引擎原始诊断。
- [双工基准](../tests/bench_omni.py)只用合成图形和系统合成音频，还需要 ffmpeg 和本地 Tingting 声线。[图形定位诊断](../tests/bench_omni_tools.py)使用程序生成的图形和内存反馈，不连接客户端或实际输入设备。二者都不能用于生成或验收 PPT。

```sh
.venv/bin/python -B -m unittest discover -s tests -p 'test_omni*.py'
.venv/bin/python -B tests/bench_omni.py --seconds 300 --window kv_surgery --high 10500 --low 6100 --fc
.venv/bin/python -B tests/bench_omni_interrupt.py --baseline
.venv/bin/python -B tests/bench_omni_interrupt.py
.venv/bin/python -B tests/bench_omni_interrupt.py --speech
.venv/bin/python -B tests/bench_omni_tools.py --slices 1 --budget 22 --cases 3 --marks
```
