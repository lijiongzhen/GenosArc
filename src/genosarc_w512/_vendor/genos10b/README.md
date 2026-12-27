# GenosArc 完整 FASTA 编码 / 解码（沐曦八卡）

Genos1.2B，Rolling KV W512，每卡 batch=4608，8 张 MetaX C550，BF16/SDPA、block512、CDF12。沿用已完成 hg38 / T2T-YAO 全量实验的计算与恢复逻辑，支持多记录、N、大小写及原始 FASTA 布局恢复。chain 自适应划分，不固定为 16384 bp。这里整理的是调用入口，不包含模型权重或实验数据，也不生成压缩包。

## 1. 环境

使用已验证的沐曦节点和 MACA 版 PyTorch Python 环境，需 8 张可用 C550（设备 0–7）。原全量归档记录的版本为 **PyTorch 2.6.0+metax20251108.683、Transformers 4.52.4**，另外需要 `requirements.txt` 中的依赖。不要用普通 CUDA PyTorch 替换 MACA 版本。脚本自动设置与原实验相同的 MACA 环境变量和 HF 兼容补丁。

```bash
# 先激活原实验使用的 Python 环境，再进入本目录
cd /mnt/genos100-new/peixunban/lijiongzhen/yasuo/script/genosarc_muxi8
chmod +x encode.sh decode.sh
python3 -c 'import torch, transformers; print(torch.__version__, transformers.__version__); print(torch.cuda.device_count())'

# 仅在当前环境缺少这些 Python 依赖时安装；此列表不安装/替换 torch
python3 -m pip install -r requirements.txt
```

默认模型路径：

```text
/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B
```

可用 `MODEL=/其他路径/Genos-1.2B` 指定完整 checkpoint 目录。运行时会校验权重/分词器内容，路径本身可以改变。编码和解码应使用同一模型、MACA/PyTorch/Transformers 版本、SDPA 和 GPU 型号/映射。

W512/b4608 实测每卡 PyTorch allocated 峰值约 56.55 GiB，建议每卡至少约 60 GiB 空闲显存。完整人类基因组的主机进程树 PSS 曾达到约 77–85 GiB，建议预留至少 128 GiB 可用主机内存并留余量；文件大小上限不代表内存上限。本封装没有旧实验按特定输入执行的资源预检查。默认输入/恢复上限 **4 GiB**，需要更大文件时显式提高 `MAX_INPUT_BYTES`，同时自行预留足够内存和磁盘。

## 2. 文件结构

```text
genosarc_muxi8/
  encode.sh                 # 编码入口
  decode.sh                 # 解码入口，不需要原 FASTA
  run_common.sh             # 共用环境、日志、退出状态及子进程管理
  codec.py                  # 本地依赖加载、可搬迁的代码指纹
  requirements.txt          # Python 依赖；不含 PyTorch
  lib/
    frozen/                 # 原完整 FASTA 适配器，保留原文件字节
    rolling/                # Rolling KV 依赖及 HF 兼容补丁
    rc5/src/genosarc/       # 原 FASTA 布局/恢复模块
  tests/test_portable.py    # CPU 小模型与搬迁回归检查
  README.md
```

**后续移动整个 `genosarc_muxi8` 目录即可**，不能只移动两个 `.sh`。不依赖旧实验代码目录，不需要复制历史输出；模型由 `MODEL` 单独指定。`lib/frozen` 内的旧测试和启动文件用于保留原始代码指纹，不是新的调用入口。

## 3. 编码

位置参数依次为：未压缩 FASTA 文件、一个尚不存在的输出目录。

```bash
cd /mnt/genos100-new/peixunban/lijiongzhen/yasuo/script/genosarc_muxi8

MODEL=/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B \
GPU_IDS=0,1,2,3,4,5,6,7 \
./encode.sh /数据路径/input.fa /结果路径/encode_run1
```

生成 `full_fasta.gfra1`、`encode_summary.json`、`input_inventory.json`、`encode.log`、`run_status.txt`。编码成功只表示归档已生成；应继续独立解码验证。

只检查输入布局和 chain 计划、不启动 GPU 编码：

```bash
DRY_RUN=1 ./encode.sh /数据路径/input.fa /结果路径/preflight_run1
```

该检查仍使用内存解析输入，并非低内存扫描。正式编码需另外指定一个新输出目录。输入请提供解压后的 `.fa` / `.fasta`；这里不处理 gzip 容器的逐字节恢复。

## 4. 解码

位置参数依次为：归档文件、另一个尚不存在的输出目录。**无需原 FASTA、编码报告或手工重新填写 batch/window**；编码配置从归档读取。

```bash
cd /mnt/genos100-new/peixunban/lijiongzhen/yasuo/script/genosarc_muxi8

MODEL=/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B \
GPU_IDS=0,1,2,3,4,5,6,7 \
./decode.sh /结果路径/encode_run1/full_fasta.gfra1 /结果路径/decode_run1
```

生成 `decoded.fa`、`decode_summary.json`、`decode.log`、`run_status.txt`。解码会重新推理概率，核对代码/模型/运行时指纹、CDF transcript、恢复长度与完整 FASTA SHA256，失败则退出非零；未通过校验不会写出最终 `decoded.fa`。原文件仍在时，可额外执行：

```bash
cmp -- /数据路径/input.fa /结果路径/decode_run1/decoded.fa
```

`decode_summary.json` 应显示 `status=decoded_verified`、`full_fasta_roundtrip_ok=true`、`cdf_transcript_identical=true`；两个目录的 `run_status.txt` 应为 `exit_code=0`，正式运行还需 `dry_run=0`。

## 5. 常用设置与搬迁说明

| 环境变量 | 默认 / 含义 |
| --- | --- |
| `PYTHON` | `python3`；可指定原 MACA 环境的 Python 绝对路径 |
| `MODEL` | 上述 Genos-1.2B checkpoint 路径 |
| `PER_GPU_BATCH` | 编码默认 4608；显存紧张可设 3072，但会改变 chain 划分和结果；解码以归档值为准 |
| `MAX_INPUT_BYTES` | 4294967296，即 4 GiB，限制输入或恢复的原始文件大小 |
| `GPU_IDS` | 仅支持 `0,1,2,3,4,5,6,7`；每个任务占用全部八卡 |
| `DRY_RUN` | 仅编码入口支持 `1`；默认 `0` |

先编码，再解码；不要在同一组八卡上同时运行两者。输出目录存在会拒绝启动，避免覆盖旧结果。可通过 `./encode.sh --help` / `./decode.sh --help` 查看参数。

新归档使用相对代码路径的内容指纹，移动整个代码目录、模型目录或归档不会仅因路径改变而失效。不要在编码后修改运行代码；改了再解码会被拒绝。指纹元数据的变化可能使新归档总字节数与历史实验略有不同。目录移动只解决文件路径问题，不代表不同 GPU/软件环境之间已验证可互解。

对于原 P4/hg38/YAO `.gfra1` 历史归档，此入口会逐文件核对原始代码哈希后匹配旧绝对路径指纹，不会跳过实现检查；其他历史格式（如 `.gzra1`、`.gfarcb`）不适用。封装搬迁与历史指纹兼容需以随附测试记录及实际运行验证为准，不能当作重新完成了一次全量 GPU 实验。

代码来源：`lib/frozen` 来自 `20261211_muxi8_genos12b_full_fasta_p4`；`lib/rolling` 来自 `rolling_assigned_v1`；`lib/rc5` 来自旧 rc5 完整 FASTA 布局模块。计算实现按原样复制，仅由 `codec.py` 处理本地依赖路径和指纹键名。该内部调用目录尚不等同于已经完成公开发行的软件包。

## 6. 本次验证（2026-12-15）

脚本语法与 7 项测试通过。使用 torch 2.5.1+cpu / Transformers 4.52.4 的随机小 Mixtral 模型，完成真实 Range 编码和新进程解码；移动代码、模型、归档并删除原 FASTA 与编码报告后，恢复字节和 CDF 仍一致。另验证了旧绝对路径指纹归档的兼容解码、代码变更拒绝解码、带空格路径、CPU-only preflight 和已有输出拒绝覆盖。三份历史完整基因组归档记录的 18 个实现文件哈希也与随附代码匹配。

这次没有执行 Genos1.2B 的新八卡 GPU 作业，没有重新测量全量性能；CPU 小模型回归不替代沐曦 BF16 验收。

```bash
python3 -m unittest discover -s tests -v
# 在具备 torch 2.5+ / Transformers 4.52.4 的兼容 CPU 测试环境中，包含两项真实模型检查：
GENOSARC_TEST_TINY_MODEL=1 python3 -m unittest discover -s tests -v
```
