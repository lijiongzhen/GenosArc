# GitHub 上传说明

本文件保留旧的“与 rc5 在同一仓库并存”的可选布局说明。当前独立公开的
GenosArc 仓库采用根目录结构；请优先使用
[本地终端维护说明](GITHUB_TERMINAL.zh-CN.md)，不要再次嵌套一个 `w512/`。

交付包针对现有仓库 <https://github.com/lijiongzhen/GenosArc> 整理。
新版使用 `w512/` 子目录，保留仓库根目录的旧版 rc5、历史标签和已有文件。
不要把新版 `src/`、`pyproject.toml` 直接混进旧版根目录。

## 解压后的结构

```text
GenosArc_W512_v2.1.0_GitHub/
  UPLOAD_TO_GITHUB_zh-CN.md       本教程
  RELEASE_NOTES.md               可用于 Release 的说明
  repository-files/
    w512/                       完整新版源码、文档、示例与许可证
    .github/workflows/w512-ci.yml  新版 CPU 自动检查
  release-assets/
    GenosArc_W512_v2.1.0_GitHub_source.zip
    genosarc_w512-2.1.0-py3-none-any.whl
    genosarc_w512-2.1.0.tar.gz
    SHA256SUMS
```

模型权重、基因组数据、实验输出和 Python 虚拟环境都不在包内。

## 先上传源码

1. 登录 GitHub，打开 GenosArc 仓库的 Code 页面和默认分支。
2. 点击文件列表上方的 **Add file → Upload files**。
3. 打开本地解压目录下的 `repository-files/`，将里面的 **`w512` 文件夹和
   `.github` 文件夹**拖入上传区域。不要拖整个 `repository-files` 文件夹；
   预览路径应为 `w512/README.md` 和 `.github/workflows/w512-ci.yml`。
4. 如看不到 `.github`，在 macOS Finder 按 `Command + Shift + .` 显示隐藏文件；
   Windows 文件管理器开启隐藏项目。也可以先上传 `w512`，再单独上传 workflow。
5. 提交信息填写 `Add W512 FASTA software v2.1.0`。选择建立新分支，分支名
   `codex/w512-v2.1.0`，点击 **Propose changes**。
6. 在随后页面点击 **Create pull request**。检查新增内容只有新版 `w512/` 和
   一个新的 workflow，旧版根目录 `src/`、`pyproject.toml` 没有被替换。
7. 等待 `GenosArc W512 CPU Checks` 通过，点击 **Merge pull request** 并确认。
   该自动检查不使用 GPU，不等同于真实模型验收。

GitHub 网页支持拖入文件夹，一次最多上传 100 个文件、每个文件不超过 25 MiB。
生成工具会核对本交付包的 `repository-files/` 文件数和单文件大小。
官方步骤：[上传文件](https://docs.github.com/en/repositories/working-with-files/managing-files/adding-a-file-to-a-repository)。

如果浏览器无法拖入隐藏目录，先上传 `w512`。之后在仓库根目录选择
**Add file → Create new file**，文件名填 `.github/workflows/w512-ci.yml`，
内容使用交付包中的同名 workflow，再提交到同一分支。不要覆盖已有 `ci.yml`。

## 给仓库首页增加入口

编辑仓库根目录现有 `README.md`，在上方增加以下内容；原有正文保留：

```markdown
## W512 Complete-FASTA Software

The W512 implementation for the current manuscript is available in
[w512/](w512/README.md), with an additional [Chinese guide](w512/README.zh-CN.md).
It includes the Genos-1.2B and Genos-10B v1 manuscript profiles, configurable
batch mode, installation instructions and an independent recovery example.
The legacy rc5 implementation remains available in the repository root.

Install the W512 package from the `w512` directory, not the repository root.
```

上传后，使用新版的方式是：

```bash
git clone https://github.com/lijiongzhen/GenosArc.git
cd GenosArc/w512
python -m pip install -r environments/requirements-codec.txt
python -m pip install --no-deps .
genosarc-w512 check-release
```

上述依赖文件不会安装 torch；用户需先准备对应平台的 PyTorch。

## 创建 Release

可以先上传源码并保存 Draft。沐曦两套真实模型部署测试的指令见
`w512/docs/MUXI_ACCEPTANCE.md`；保留日志，按实际结果更新验收说明。
没有运行 A40 真实模型回环时，继续保留 A40 尚未验证的说明。

1. 回到仓库，点击 **Releases → Draft a new release**。
2. 标签填写 **`v2.1.0-w512`**，建立新标签；Target 选择已经合并新版源码的分支。
   不要选择只包含旧版 rc5 的旧提交。
3. 标题填写 **`GenosArc W512 v2.1.0`**，说明使用本交付包中的 `RELEASE_NOTES.md`。
4. 将 `release-assets/` 中的四个文件全部拖入附件区域。源码 ZIP 是独立的
   W512 源码包；GitHub 自动生成的 Source code ZIP 则包含整个仓库，两者不同。
5. 尚待部署验收时点击 **Save draft**。验收完成后更新真实结果，再点击
   **Publish release**。不要将仅 CPU 小模型通过写成 A40 或沐曦部署已通过。

官方步骤：[创建 Release](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)。

本地整理交付包并不代表已上传 GitHub，也没有替你发布 Release 或生成 DOI。
