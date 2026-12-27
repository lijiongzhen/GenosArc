# A40 与可调 Batch

2.1.0 提供两个入口模式：

| 模式 | 作用 | batch / 卡数 |
| --- | --- | --- |
| `--mode manuscript`，默认 | 保留本文沐曦实验配置及已有归档恢复 | 固定 1.2B=4608、10B=768，八张 C550 |
| `--mode portable` | 在本机 NVIDIA CUDA 环境重新编码、独立解码 | `--batch` 可调，`--gpu-ids` 可单卡或多卡 |

两种模式均固定 W512、block 512、warmup 1024、CDF12、SDPA、Brotli-11。
底层模型推理和编解码循环保留原字节；portable 入口改变参数解析、设备选择及
调用方式，并为自身增加归档代码指纹。没有关闭模型、CDF、运行环境或完整文件
SHA-256 校验。

## A40 安装

使用独立 Python 3.10 环境与适配本机 NVIDIA 驱动的 CUDA PyTorch；不要安装
沐曦 PyTorch，也不要加载 `muxi_env.sh`。本版固定 Transformers 4.52.4。

```bash
python -m pip install -r environments/requirements-codec.txt
python -m pip install --no-deps .
python -c "import torch,transformers; print(torch.__version__,transformers.__version__); print(torch.cuda.is_available())"
genosarc-w512 check-release
```

PyTorch 需事先由本机环境提供。新增入口的 CPU 工程验收使用 PyTorch
2.7.1+cu126 / Transformers 4.52.4，但这不是该环境下真实 Genos 的 A40 验收。
先执行下方小文件回环，确认当前节点、模型与精度可以稳定重新生成 CDF。

## 单张 A40、1.2B、batch 16

先用合成输入检查软件部署：

```bash
MODEL=/path/to/Genos-1.2B \
PROFILE=genos12b \
MODE=portable \
BATCH=16 \
GPU_IDS=0 \
OUT=/path/to/new_a40_smoke_output \
bash examples/roundtrip.sh
```

真实 FASTA 分别编码、解码：

```bash
genosarc-w512 encode input.fasta runs/a40_b16_encode \
  --mode portable --profile genos12b --model /path/to/Genos-1.2B \
  --batch 16 --gpu-ids 0 --dtype bf16

genosarc-w512 decode runs/a40_b16_encode/full_fasta.gfra1 runs/a40_b16_decode \
  --model /path/to/Genos-1.2B --verify-fasta input.fasta
```

`--batch` 是每张卡的 batch；`--per-gpu-batch` 是同义参数。可以尝试 16、32、64，
每种配置使用新的编码输出目录，并分别做完整解码验收。显存不足时降低 batch，
不要在一次已有归档的解码过程中临时改小 batch。小 batch 的建议起点不是显存
需求的保证；真实模型、软件版本、卡上其他任务及输入结构都会影响资源。

若调度系统已经设置 `CUDA_VISIBLE_DEVICES`，默认使用其设备列表。显式
`--gpu-ids` 可选择该列表的子集，不会扩大已分配的设备范围。没有该环境变量时，
portable 默认 `--gpu-ids 0`。选中的设备数就是 worker 数，例如 `--gpu-ids 0,1`
使用两张卡。已有 `GPU_IDS`、`PER_GPU_BATCH` 环境变量须与命令参数一致，或先清理。

10B 使用 `--profile genos10b` 与对应模型；建议也从小 batch 验证。降低 batch
不能消除模型权重本身的显存占用，不能保证任意小显存卡都能加载 10B。

## 解码规则

解码自动识别 manuscript/portable、模型、batch、卡数、设备映射与精度。
通常无需手动重新提供这些参数；若显式传入不一致的 `--batch`、`--mode`、
`--gpu-ids`、`--dtype`，程序会拒绝。模型文件、GPU 类型及记录的
Torch/Transformers 运行环境必须与编码一致。

**不能直接把之前沐曦八卡编码的归档，换成 A40 小 batch 解码。** A40 的功能复现
应从相同 FASTA 在 A40 重新编码，再在相同 A40 配置独立解码。旧归档继续使用原
沐曦环境恢复。软件没有承诺跨 GPU、跨运行时的归档互解。

## 论文中如何表述

- 可以报告“支持用户配置 batch 和 GPU 数量，并提供本机编码/完整恢复流程”。
- 只有真正通过 A40 真实模型回环后，才能写“A40 验证通过”；当前 CPU 小模型
  验收只验证新入口的真实编解码、W512 滚动与配置一致性检查。
- 1.2B 的 chain 按 worker 数与 batch 自适应划分。降低 batch 或减少卡数会改变
  chain 数量、长度和冷启动频次，因而压缩率也可能变化；它不是单纯减少推理显存。
- 10B 仍以最长 16384 bp 固定 chain 划分，但 batch 改变可能改变浮点计算与
  CDF 量化的细节，因此不同 batch 的归档也必须分别验收。
- 本机回环复现工具功能与无损性，不代表在更少的卡上复现本文相同压缩时长，
  也不承诺获得逐字节相同的归档。所有性能结果注明实际配置。

单卡处理完整人类基因组可能明显更慢，而且 host RAM 仍随完整 FASTA 的布局、
chain 和侧信息增长。先用片段进行功能验证，再安排全量任务。
