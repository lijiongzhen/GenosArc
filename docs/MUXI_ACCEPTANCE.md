# 沐曦部署验收

在之前完整基因组实验使用的八卡 C550 镜像中运行，保留原有沐曦 PyTorch。
本文件给出新版统一入口的部署测试；不需要重做全基因组实验。

## 安装一次

进入软件目录。在服务器上的原目录为：

```bash
cd /mnt/genos100-new/peixunban/lijiongzhen/yasuo/BMC/script/GenosArc_W512_v2.1.0
python3 -m pip install --no-deps .
genosarc-w512 check-release
```

如果从 GitHub 获取到仓库的 `w512/` 子目录，则在该目录中执行相同安装命令。
使用 Python 3.10、`torch==2.6.0+metax20251108.683`、
`transformers==4.52.4`。依赖已满足时不要重新安装 torch。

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

```bash
MODEL=/mnt/zzbnew/peixunban/group_01_model/fengxuyang/00.project/04.megatron2hf/output/Genos-10B \
PROFILE=genos10b \
MODE=manuscript \
GPU_IDS=0,1,2,3,4,5,6,7 \
OUT=/mnt/genos100-new/peixunban/lijiongzhen/yasuo/BMC/output/20261228_muxi_w512_release_smoke/genos10b_v1 \
bash examples/roundtrip.sh
```

10B 路径来自既有供体实验的模型挂载配置。本次打包主机不能访问该挂载，
若实际节点使用其他挂载路径，只调整 `MODEL`，不要更换权重或模型版本。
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
