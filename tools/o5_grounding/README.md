# MiniCPM-o 5.5 视觉定位头

[多尺度定位、局部文字复核和真实桌面测试](ZOOM-RESULTS.md) 包含第三版训练、Live 控制选项和三页带图 PPT 失败记录。以下说明保留前两版的只读设置。

[实验设计](PLAN.md) · [实测和局限](RESULTS.md) · [Live 接入](../../live/MINICPM-O-5.5.md)

## 工作方式

这是借鉴 GUI-JEV 的图块定位与块内细分实验。冻结原有 MiniCPM-o 5.5 Q4_K_M，保留其 Metal 视觉编码、双工工具调用和历史 KV。没有加载 GUI-JEV 权重，也没有复现它完整的训练、动作或解码机制。新增 782,032 个可训练参数。训练只接触合成样本。

1. Live 的 O5 原生双工引擎完成当前画面的预填充后，把同一帧的视觉投影随 `response.unit.started` 发回。单块 1280 × 736 输入对应 6 行 × 11 列 × 2048 维。每秒选用一帧。复用预填充的结果，不重复运行视觉编码器。
2. 5.5 调用 `propose_target`，给出可见文字原文或短描述。补丁在工具调用结束时读取输入词嵌入并求均值。初版只用这个均值。第二版将字符身份、从左及从右的位置散列到 2048 维，单位化后加上 0.2 倍的归一化词向量。运行时没有候选词表、按钮框、OCR 或辅助功能树。
3. 每个图块经线性层和 3 × 3 邻域卷积得到表示。与目标向量的归一化点积决定最佳块，再由两个八分类头分别预测块内横纵位置，按源帧宽高映射到像素。训练在正确块上监督偏移，验证和推理均使用网络自己选的块。图块与空目标竞争，最佳块的 softmax 分数至少为 0.5 才允许提议。分数未经校准。
4. 只使用工具调用开始时的视觉特征。用户更正、画面过期、目标附近改变、特征缺失或低分时不产生落点。特征只经受保护的本机连接传送，最多保留最近 32 个单元的常规历史和未完成调用所引用的帧。默认关闭。不会发出桌面输入，也没有自动切换到坐标、OCR 或编号方案的路径。

## 本地复现

在仓库根目录，按 [Mac 安装说明](../../live/MINICPM-O-5.5.md) 准备依赖和固定版本的模型。训练另需 PyTorch，本次为 2.16.0，使用 MPS。推理仅需原后端及 NumPy。用本版 `live/build_omni.sh` 构建隔离服务，按其最后一行设置 `OMNI_SERVER`，将 `OMNI_MODEL` 指向已校验的标准 Q4_K_M 目录。无需启动客户端、麦克风或桌面共享。

```sh
export OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=4
bash tools/o5_grounding/build.sh
p=.venv/bin/python
g=tools/o5_grounding
d=live/.run/o5-pointer
"$p" -B "$g/extract.py" dev train test ood spelldev spell blind
"$p" -B "$g/train.py"
"$p" -B "$g/train.py" --spelling
"$p" -B "$g/evaluate.py" --head "$d/pointer.npz"
"$p" -B "$g/evaluate.py" --head "$d/spelling.npz"
"$p" -B "$g/scale_check.py"
"$p" -B "$g/duplex_check.py"
"$p" -B "$g/duplex_check.py" --head "$d/spelling.npz" --cases 8 --novel 0 --blind 8
"$p" -B -m unittest discover -s tests -p 'test_omni*.py'
```

构建工具链接同一套本地 libomni 和 libllama。合成样本每 32 张写入一个本地特征文件，续跑会核对像素摘要、词表和标注。模型、引擎、字体或特征实现改变时请使用新缓存目录，例如先将原目录改名留存，再重新构建辅助工具。权重、合成特征、词嵌入和程序均在被 Git 忽略的 `live/.run/o5-pointer/`。重训默认覆盖对应的定位头权重。不同字体、库版本及 MPS 归约顺序可能影响数字。

单独运行以下命令可以在本机开启只读服务，客户端仍须另启。仅使用自己训练的权重。桌面输入与本选项互斥。

```sh
live/omni.sh --pointer-head live/.run/o5-pointer/spelling.npz --budget 18
```

## 指标

- `evaluate.py` 向头提供正确的目标描述，框只用于训练和事后打分。按完整词表独立预测，不使用真值框筛选候选位置。离线多目标网格统一按 FP16 存取，预测使用 FP32。每图另统计错误描述、只取图块中心、拒答和缺席误报。图标按外接矩形评分，单独的九个红圆按 32 像素半径评分。
- `duplex_check.py` 使用真实引擎、Live 帧接收器和双工工具调用。以 10 Hz 送入静态合成画面和静音，文字指令中已给出目标名。两组使用相同的引擎能力、18 token 预算、源帧尺寸和 KV 配置。每题开新会话。直接组使用原始像素坐标字段，实验组要求先描述再定位。内存接收端遇到输入命令即报错。
- 双工按首次完成的工具调用评分，越界、拒答、格式错误和约 10 秒内无结果均计未中。耗时从提交文字到首次返回或拒绝，包含会话初始化，不含引擎冷启动。不能用该时间代替点击耗时或制作 PPT 的时间。
