# E2 能耗实测

回答“一个合格结果要多少电”。协议和判定阈值在开跑前登记于 [PREREG.md](PREREG.md)，每份结果都记录了它的 SHA-256。

## 怎么跑

```bash
cd platform
.venv/bin/python benchmarks/energy/run.py --tool tagora-hybrid --splits public hidden --repeats 5
# WSL2 里看到 “waiting for the Windows bridge” 后，在 Windows 一侧运行 bridge.ps1
.venv/bin/python benchmarks/energy/run.py --resummarize benchmarks/energy/results/<文件>.json
.venv/bin/python benchmarks/energy/trace.py    # 功率时间序列，用来诊断基线漂移
```

| 文件 | 作用 |
| --- | --- |
| `meters.py` | CPU 封装能耗（Linux RAPL，或 Windows “Energy Meter” 计数器）与 GPU 板卡能耗（NVML） |
| `bridge.ps1` | WSL2 不能调用 Windows 程序时，由 Windows 一侧把 RAPL 读数经本机端口传给测量脚本 |
| `run.py` | 逐份运行 Worker，测增量能耗，用 `PdfSuite` 评分，汇总 |
| `trace.py` | 空闲 → 负载 → 空闲的功率时间序列 |
| `results/` | 结果 JSON（只有成绩和能耗，没有隐藏考卷） |

## 第一次结果（2026-11-30，CPU 版）

`tagora-hybrid` v0.2，公开集 10 份 + 隐藏集 30 份，i7-13700K，WSL2。有效 3 轮。

| 场景 | 页数 | 每页时间 | 每页能耗（CPU 封装） | 插座估算 |
| --- | --- | --- | --- | --- |
| 扫描件（OCR） | 8 | 0.80 秒 | 105 J | 0.037 Wh |
| 表格 | 8 | 0.19 秒 | 22 J | 0.0077 Wh |
| 双栏 | 8 | 0.11 秒 | 13 J | 0.0046 Wh |
| 单栏 | 13 | 0.079 秒 | 9.8 J | 0.0034 Wh |
| 中文 | 8 | 0.066 秒 | 8.2 J | 0.0029 Wh |

- 每个合格结果（40 份混合）：CPU 封装 33 J，插座估算 0.011 Wh。质量与能力卡一致：40/40 合格，均分 0.998。
- 2,000 页扫描件：插座估算 0.073 kWh（白皮书走账 A 原先假设 2 kWh）。

**对照预登记**

- H1 成立：扫描页插座估算 0.037 Wh/页 < 0.1 Wh/页；原假设 1 Wh/页高估约 27 倍。
- H2 不成立：有文本层的页面是扫描页的 8–21%，不是预测的 5% 以下。`tool.run` 对每页都做表格检测（`find_tables`），这一步占了文本页的大部分时间。
- H3 成立：隐藏集 30/30 合格。
- V1：6 轮中 3 轮因前后基线相差超过 15% 作废（同机 GPU 训练任务的 CPU 突发），按“最多重跑 2 次”停下，所以有效 3 轮，不是计划的 5 轮。把作废轮次也算进去，扫描页为 106 J/页，结论不变。
- V2：扫描页 5 轮间变异系数 1.8%（有效 3 轮），可以写点估计。

**边界**：CPU 封装能耗，插座系数 1.25 是假设，没有用插座电表实测；合成语料；单机；与另一个 GPU 训练任务并行；只算增量能耗，不含空闲功率分摊；Worker 在进程内直接调用，不经沙箱。

## GPU 版

暂缓：测量当天 4090 被另一个训练任务占满。开跑条件和比较指标见 PREREG.md 末节。
