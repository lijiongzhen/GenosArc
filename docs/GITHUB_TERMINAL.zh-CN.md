# 从本地终端维护 GitHub 仓库

新版独立公开仓库：<https://github.com/lijiongzhen/GenosArc>。
旧版仓库已改名为 `lijiongzhen/GenosArc--v1`，两者分别维护。
新版在仓库根目录提供 `pyproject.toml`、`src/`、`docs/` 和 `examples/`，
安装时直接进入根目录，不需要再进入 `w512/`。

本次推送只包含软件源码、文档、模型文件清单、公开化结果表及合成示例。
模型权重、真实基因组输入、实验输出和虚拟环境不提交。
模型公开来源、固定 revision 与下载方式见 `MODEL_SOURCES.md`。

## 日常修改后上传

进入自己的本地 Git clone，确认当前分支和改动：

```bash
git status
git remote -v
```

对明确需要上传的文件执行 `git add`，例如只修改了说明文档时：

```bash
git add README.md README.zh-CN.md docs/MODEL_SOURCES.md
git diff --cached --stat
git diff --cached
git commit -m "Clarify public model dependencies"
git push origin main
```

不要对模型目录执行 `git add -f`。`.gitignore` 会排除常见权重文件、根目录的
`models/`、`checkpoints/`、数据和运行输出目录；上传前仍需查看暂存文件列表。
仓库中的 `src/genosarc_w512/models/*.json` 是用于校验的清单，需要保留。

修改底层编解码实现或受软件指纹保护的文件需要新的版本及恢复验收，不能通过
改写 manifest 绕过报错。只补充文档不改变归档编解码核心。

## 后续发布软件附件

源码推送后，GitHub 首页已经能够查看软件，但不等于创建了 Release。
先完成 `MUXI_ACCEPTANCE.md` 的两套真实模型部署测试并保留结果。
发布时使用 `v2.1.0-w512` 标签，附上 wheel、sdist、源码 ZIP 与对应
`SHA256SUMS`，并据实际运行情况更新 `RELEASE_NOTES.md`。
A40 尚未完成真实模型回环时，继续保留尚待验证的说明。

官方参考：[Git 推送文件](https://docs.github.com/en/repositories/working-with-files/managing-files/adding-a-file-to-a-repository)、
[管理 Release](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)。
