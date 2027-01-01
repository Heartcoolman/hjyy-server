# hjyy-server · 江湖大梦本地服务端

Python 3.14 编写的本地测试服，默认从玄沙舵开局。台服 `63.1.1.79` 的 **2,639 张表、935,500 行数据**、协议模块、数据库迁移和 Python 测试客户端都在仓库里。拉取后即可运行，无需另找数据包、旧存档、安卓模拟器或数据库服务。

## 启动

安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后，在终端执行以下命令。也可以下载 [ZIP](https://github.com/Heartcoolman/hjyy-server/archive/refs/heads/main.zip)，解压后在项目根目录执行最后一行。

```sh
git clone https://github.com/Heartcoolman/hjyy-server.git
cd hjyy-server
uv run --locked start.py
```

安装 uv 后，也可以在 macOS 双击 `start.command`，在 Windows 双击 `start.cmd`。第一次运行时，uv 会按需下载 Python 和锁定的依赖。看到 `本机服已启动` 后，保持窗口打开。默认监听 `127.0.0.1:19001`，按 Ctrl+C 保存退出。下次在同一个目录启动即可继续使用原存档。

**试一次登录**。另开终端，进入同一目录，运行以下命令。

```sh
uv run --locked start.py --client
```

首次登录会创建「少侠001」，进入场景 74 并报告当前任务。再次运行会选择已有角色。这个命令会写入本机存档。只想检查环境时用 `uv run --locked start.py --check`，它会在临时目录启动两次服务端，验证创角、登录、任务和重启恢复。

## 常用命令

| 用途 | 在项目根目录执行 |
| --- | --- |
| 启动服务端并开启本机管理页面 | `uv run --locked start.py --gm` |
| 使用第二个本地测试身份 | `uv run --locked start.py --client --uid test_user_002` |
| 指定游戏端口 | `uv run --locked start.py --port 19002` |
| 检查全部表的格式和摘要 | `uv run --locked scripts/verify_tw_tables.py --extra --m2` |
| 运行常规自动化测试 | `uv run --locked scripts/run_e2e.py --all -j 6` |

管理页面默认关闭。使用 `--gm` 时，打开终端打印的本机链接，链接含本次管理令牌，请勿分享。改游戏端口后，测试客户端也要加相同的 `--port`。这些端口仅供本机使用，不要转发到公网。

## 存档与数据

- [config/local.toml](config/local.toml) 配置端口、本地测试身份与功能开关。首次启动会在 `runtime` 目录创建 SQLite 数据库 `data/hjyy.sqlite3`、本地测试密钥和日志。请勿上传或分享该目录。升级前先停服，再备份整个目录。
- [表和索引](data/README.md)直接从仓库加载，按需读取内容。客户端方法目录含 6,787 个名称。方法列入目录不代表对应玩法已经实现。
- [服务端架构](docs/architecture.md)、[协议约定](docs/protocol_decisions.md)和[本机测试范围](docs/lv1_129_final_loopback_report.md)记录实现与限制。`docs/` 也保留以往版本的实验笔记，旧设备配置、截图和原始日志不随项目分发。常规测试默认跳过依赖原始归档和旧存档的检查。加上 `--slow` 可包含五个耗时较长的实战模块。

## 不使用 uv

已有 Python 3.14 时可用标准库创建虚拟环境。macOS 和 Linux 下运行以下命令。

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.txt
.venv/bin/python start.py
```

Windows 下使用 `py -3.14 -m venv .venv`，并把后两行的 `.venv/bin/python` 换成 `.venv\Scripts\python.exe`。依赖装好后，可以离线使用虚拟环境里的 Python 执行 `start.py`。

## 开发历史

使用上面的 `git clone` 命令即可获取开发历史。运行 `git log --all --graph --oneline` 可以查看所有分支的提交和合并关系。ZIP 只包含当前版本文件。

首次发布保留了原有 700 条提交。此前已同步至开发版 `26521a66`，另有 [151 条开发与验证记录](docs/progress-2026-12.md)。本次同步至 `4c840d65`，保留 EW6 至 EW10 的 61 条提交及合并关系，新增沐浴地点、香料、场景水域和转职签名配置共 4 张表。

公开副本移除了内部看板、私人邮箱和本机地址，旧提交编号的对应关系见[提交对照表](docs/commit-map.txt)。旧分支和历史标签保留当时的工程结构，需要直接开服时请使用 `main` 或 `v0.1.0`。

## 范围与许可

本项目是非官方的本地互操作实验。仓库附带的 Python 客户端只验证协议，没有游戏画面。仓库不含安卓安装包、游戏客户端、图像音视频资源或任何人的角色存档。请使用本机测试身份，切勿输入真实账号和密码。未在对应客户端验证的玩法均为 `server-only draft`。

自研代码和原创文档采用 [MIT 许可证](LICENSE)。游戏名称、归档数据、协议定义及其生成物中的第三方内容由原权利人保留权利，MIT 许可不覆盖这些内容。
