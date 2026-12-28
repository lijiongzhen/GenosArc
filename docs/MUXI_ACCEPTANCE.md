# 沐曦部署验收

在之前完整基因组实验使用的八卡 C550 镜像中运行，保留原有沐曦 PyTorch。
本文件给出新版统一入口的部署测试；不需要重做全基因组实验。

## 已完成验收：2026-12-28

`genos12b_v1` 和 `genos10b_04` 两组均完成编码与独立解码，退出码为 0；
CDF、完整文件 SHA-256 和逐字节比较全部通过。验收配置分别为八卡
batch 4608 和八卡 batch 768。结果见
[公开验收记录](../evidence/muxi_manuscript_acceptance.json)和
[验收说明](VALIDATION_RESULTS.md)。下方命令用于后续复验，须使用新输出目录。

## 推荐：直接从源码验收

进入软件目录。在服务器上的原目录为：

```bash
cd /mnt/genos100-new/peixunban/lijiongzhen/yasuo/BMC/script/GenosArc_W512_v2.1.0
PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m genosarc_w512 check-release
```

`examples/roundtrip.sh` 自动从该目录的 `src` 加载软件，统一使用
`${PYTHON:-python3} -m genosarc_w512`，不需要先安装控制台命令。
需要选择其他解释器时，在启动命令前添加 `PYTHON=/实际环境/bin/python`。
脚本先检查软件和模型，再生成测试 FASTA；随后编码、独立解码并比较原文件。

如果从 GitHub 获取新版独立仓库，则在仓库根目录执行相同命令。
使用 Python 3.10、`torch==2.6.0+metax20251108.683`、
`transformers==4.52.4`。依赖已满足时不要重新安装 torch。

## 可选：安装为控制台命令

需要在任意目录直接调用 `genosarc-w512` 时，在当前节点的目标 Python 环境安装：

```bash
python3 -m pip install --no-deps .
python3 -m genosarc_w512 check-release
```

Python 包安装不随共享源码目录自动出现在其他容器中。出现
`genosarc-w512: command not found` 表示当前环境没有可用的命令入口，
可能未安装或安装目录未加入 PATH。直接使用上面的源码入口可避免此问题。

## 1.2B

```bash
MODEL=/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B \
PROFILE=genos12b \
MODE=manuscript \
GPU_IDS=0,1,2,3,4,5,6,7 \
OUT=/mnt/genos100-new/peixunban/lijiongzhen/yasuo/BMC/output/20261228_muxi_w512_release_smoke/genos12b_v1 \
bash examples/roundtrip.sh
```

## 10B

先把 `MODEL` 改为当前节点实际可访问、且通过完整模型指纹校验的目录。
本文固定模型的公开 revision 和下载方法见 [MODEL_SOURCES.md](MODEL_SOURCES.md)。
历史实验中的内部挂载路径不一定存在于新的运行节点。

```bash
MODEL=/path/to/verified/Genos-10B \
PROFILE=genos10b \
MODE=manuscript \
GPU_IDS=0,1,2,3,4,5,6,7 \
OUT=/mnt/genos100-new/peixunban/lijiongzhen/yasuo/BMC/output/20261228_muxi_w512_release_smoke/genos10b_v1 \
bash examples/roundtrip.sh
```

可以更换目录路径，但权重、分词器、索引和配置文件均须与发布清单匹配。
本文 10B 的 `max_position_embeddings=1048576`；旧模型副本中该值可能为
`8192`，不能直接替代本文配置。即使张量相同，`config.json` 不同也会被拒绝。
不要关闭指纹检查。需要复用已有权重时，应逐文件核验，并在独立目录中组合
已验证的权重与本文固定版本的完整元数据；不要修改多人共用的原模型目录。
同一节点依次运行两项；两个独立八卡节点可以各运行一项。首次运行使用新输出
目录；重复运行改为 `genos12b_v2`、`genos10b_v2` 等，保留上次结果。

## 验收依据

脚本会自动生成约 131 kb 的合成 FASTA，先编码，再由新进程独立解码，最后
执行逐字节比较。成功时最后出现：

```text
[PASS] complete FASTA bytes restored; inspect decode/decode_summary.json
```

每个输出目录应包含：

```text
input.fa
encode/full_fasta.gfra1
encode/encode_summary.json
encode/encode.log
encode/gpu_monitor.log
decode/decoded.fa
decode/decode_summary.json
decode/verification.json
decode/decode.log
decode/run_status.txt
```

`decode/decode_summary.json` 中 `full_fasta_roundtrip_ok` 和
`cdf_transcript_identical` 均为 `true`；`decode/verification.json` 中
`bytewise_cmp_ok` 为 `true`。编码和解码的 `run_status.txt` 均应为 `exit_code=0`。

这项短输入测试验证模型部署、入口、归档、独立解码与文件布局恢复。
1.2B 在论文 batch 下的测试 chain 很短，不覆盖 W512 缓存淘汰或稳定吞吐率；
这些路径的历史完整基因组证据与 CPU W512 回环证据见 `VALIDATION_RESULTS.md`。
不要把此处的小文件速度写作论文的全基因组性能，也不要据此声称 A40 已验证。

安装阶段的 pip root-user 提示是警告，不等于编解码失败。
`No such file or directory` 则需要核对报错中的模型目录及节点挂载。

## 可选：单张沐曦卡的小 Batch 入口

这项只用于检查新增可调 batch 入口；不替代上面的两项默认配置部署验收。
通过外层启动器加载 MACA 环境，编码与解码均使用同一张 C550 和 batch 16：

```bash
MODEL=/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B \
PROFILE=genos12b \
MODE=portable \
BATCH=16 \
GPU_IDS=0 \
OUT=/mnt/genos100-new/peixunban/lijiongzhen/yasuo/BMC/output/20261228_muxi_w512_release_smoke/genos12b_portable_b16_v1 \
bash src/genosarc_w512/launch.sh bash examples/roundtrip.sh
```

这仍然是沐曦验证。真实 A40 验证需要在 A40 的 NVIDIA CUDA 环境中重新编码并
独立解码；A40 不加载本例的 MACA 启动器，详见 `A40_AND_BATCH.md`。
