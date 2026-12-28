# GenosArc W512 2.1.0 使用说明

这是与本文新版完整 FASTA 实验对应的软件整理版，包含 1.2B 和 10B 两套
编解码核心。之前已有可搬迁封装，本版复用这些核心，新增统一命令、模型校验、
安装说明、许可证和最小恢复示例。

2.1.0 新增 `--mode portable`，支持单卡 NVIDIA CUDA 和可调 `--batch`；默认的
论文模式仍保留沐曦八卡定版参数。A40 命令与复现口径见
[A40_AND_BATCH.md](docs/A40_AND_BATCH.md)。旧 2.0.0 软件目录及发行物没有修改。
沐曦部署测试命令见 [MUXI_ACCEPTANCE.md](docs/MUXI_ACCEPTANCE.md)，
本地终端上传与维护见 [GITHUB_TERMINAL.zh-CN.md](docs/GITHUB_TERMINAL.zh-CN.md)。
新版独立仓库在根目录安装，旧 rc5 仓库保留为 `lijiongzhen/GenosArc--v1`。

真实 Genos-1.2B 已在单张 NVIDIA A40、W512、batch 16、BF16/SDPA 下完成
134,441 字节合成 FASTA 的编码和独立解码，CDF、SHA-256 及逐字节比较均通过。
详见[验收记录](evidence/a40_genos12b_b16_acceptance.json)。本次为小文件功能验收；
A40 全基因组、其他 batch 和 10B 的 A40 运行尚未验收。

2026-12-28，1.2B 和 10B 的统一入口均已在沐曦 C550 八卡上完成真实模型
编码与独立解码，CDF、完整文件 SHA-256 和逐字节比较全部通过。详见
[沐曦验收记录](evidence/muxi_manuscript_acceptance.json)。这是小文件部署验收，
运行时间不作为全基因组性能数据。

## 模型已公开，权重不随软件上传

GenosArc 使用的 Genos-1.2B 和原版 Genos-10B 均为已经公开发布的预训练模型。
本仓库及安装包只包含软件和校验清单，**不上传、不打包模型权重**。

- 模型官方 GitHub：[zhejianglab/Genos](https://github.com/zhejianglab/Genos)。
- 1.2B 权重：[ZhejiangLab/Genos-1.2B](https://huggingface.co/ZhejiangLab/Genos-1.2B)。
- 10B v1 权重：[ZhejiangLab/Genos-10B](https://huggingface.co/ZhejiangLab/Genos-10B)。

上述官方仓库和模型页面标注 Apache-2.0。用户单独下载模型，通过 `--model` 指定
本地路径。兼容的固定 revision、下载命令和文件校验见
[MODEL_SOURCES.md](docs/MODEL_SOURCES.md)；10B v1 不可随意替换为 10B-v2。

## 论文配置

| 配置 | 每卡 batch | chain | 平台 |
| --- | ---: | --- | --- |
| `genos12b` | 4608 | 按连续 ACGT 区段自适应分配 | 沐曦 C550 八卡 |
| `genos10b` | 768 | 最长 16384 bp，尾段可短于此长度 | 沐曦 C550 八卡 |

共同参数：Rolling KV W512、BF16、SDPA、block 512、warmup 1024、CDF 12 bit、
Brotli-11。两套 chain 策略不同，不能理解为只改变模型参数量的实验。
本版提供完整文件编码和恢复，不提供区域恢复。

## 安装

在之前实验使用的 MACA 环境运行。已验证的核心环境为 Python 3.10、
`torch==2.6.0+metax20251108.683`、`transformers==4.52.4`、8 张 MetaX C550。
不要用普通 PyPI torch 覆盖沐曦专用版本。

```bash
python -m pip install -r environments/requirements-codec.txt
python -m pip install --no-deps .
genosarc-w512 check-release
```

模型不打包，运行时用 `--model` 指定；必须与论文归档中记录的权重、配置及
tokenizer 文件相符。`models/*.json` 保存逐文件哈希；可以提前核对：

```bash
genosarc-w512 check-model --profile genos12b --model /模型路径/Genos-1.2B
```

不要随意往模型目录增加会被指纹扫描的 `.json`、`.txt` 等文件。
安装细节、模型来源说明见 [INSTALL.md](docs/INSTALL.md)。

## 编码和解码

编码示例：

```bash
genosarc-w512 encode /数据路径/input.fasta /结果路径/encode \
  --profile genos12b --model /模型路径/Genos-1.2B
```

独立解码示例：

```bash
genosarc-w512 decode /结果路径/encode/full_fasta.gfra1 /结果路径/decode \
  --model /模型路径/Genos-1.2B
```

两个输出目录均须尚不存在。10B 编码时改为 `--profile genos10b` 并指定 10B 模型，
解码从归档识别配置。模型、代码和运行环境必须匹配；不需要重新提供原 FASTA。
如有原文件，可以在解码命令追加 `--verify-fasta /数据路径/input.fasta`。

小文件完整恢复示例：

```bash
MODEL=/模型路径/Genos-1.2B PROFILE=genos12b bash examples/roundtrip.sh
```

这里仍使用完整模型和八卡配置，目的是验证部署与恢复；不用于速度测试。
成功后查看 `example-output/decode/decode_summary.json`，应有
`full_fasta_roundtrip_ok=true`、`cdf_transcript_identical=true`，并通过 `cmp`。

## 文件与资源

输入为未压缩 DNA FASTA，支持多记录、N、其他受支持的 IUPAC 符号、大小写、
头信息及原始换行布局恢复。不提供 FASTQ 编码，也不恢复 gzip 容器本身。
默认文件大小上限 4 GiB，可用 `--max-input-bytes` 显式提高，但必须自行评估内存。

论文模式每任务独占八张卡，建议每卡至少约 60 GiB 空闲显存。既有完整基因组任务的主机
进程树 PSS 最高约 138.5 GiB（1.2B）和 204.2 GiB（10B），建议至少预留 256 GiB
主机内存并留余量。小文件也不意味着模型加载与固定 batch 所需资源会同比下降。
先编码再解码，同一组八卡不要同时运行两者。

编码生成 `full_fasta.gfra1`、`encode_summary.json`、`input_inventory.json`；
解码生成 `decoded.fa`、`decode_summary.json`。另有日志、GPU 监控、退出状态和
本版软件指纹。软件校验不通过时不要跳过检查，应先核对环境与资产。

## 与论文及 GitHub 的关系

本版核心与 46 个已通过完整恢复验收的历史实验指纹一致，并附公开化结果表。
本次整理没有重新运行 46 个全基因组任务。完整来源与验收说明见
[evidence/README.md](evidence/README.md)。

`_vendor` 内保留历史代码字节，因此会看到旧路径与旧内部说明；对外使用本版统一
命令即可。代码目录可以整体搬走，也可构建 wheel 安装。

本目录是可上传的源码包；线上发布、Git tag 和归档 DOI 另有步骤，见
[RELEASING.md](docs/RELEASING.md)。软件使用 Apache-2.0；模型许可与代码许可分别处理。
