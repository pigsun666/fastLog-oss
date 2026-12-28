# FastLog OSS

面向小型运维团队的文件日志查看、应用发布与基础监控控制台。一个 Python 进程提供网页和接口。配置与任务落盘，无需外部数据库或前端构建工具。

**0.3.1 本地测试版** · [已有项目接入与交还](docs/ADOPTION.md) · [验收记录](docs/LOCAL_ACCEPTANCE.md) · [配置中心与发布诊断](docs/PATCH_021.md) · [Python 与 Compose 验收指南](docs/PHASE2.md) · [安装与升级](docs/INSTALL.md) · [从建应用到发布](docs/TESTING.md) · [配置与恢复](docs/OPERATIONS.md) · [English](docs/EN.md)

## 第一次接入

打开 **配置中心 → 应用**，先选想做的事，再选 Java、静态网页、Python 或 Docker Compose。每一步都有填写说明。完整的[接入指引](static/guide.html)可以在浏览器里单独打开，也可以从表单旁边打开，原页面会保留已填内容。

- **看运行状态**　有公开网址就点「我只有网址」。本机或已登记的服务器选「我知道服务器和端口」。保存后到「运维监控」看结果。
- **查看日志**　选存放记录的文件夹，试读几行，确认后保存。只添加日志来源，无需发布权限。
- **发布新版本**　Java 核对程序文件和启动方式，静态网页核对网站目录和保留项。Python 和 Compose 先找文件或选择服务，保存草稿后再核对运行方式。上传、试跑、交给 FastLog 管理、正式发布分别确认。

不知道程序怎么启动，可以先选「用目录自动识别」。目前支持 Python 和 Docker Compose。以目录里的版本文件为线索时，页面会提示还需核对运行版本。更多说明见[本版使用说明](docs/QUICK_START.md)和[后续开发建议](docs/ROADMAP.md)。

## 从现有服务开始

在 macOS 双击 [Demo-Adoption.command](Demo-Adoption.command)，Linux 可运行 `sh Demo-Adoption.command`。选 1 体验 Python 订单 API，选 2 体验带独立 worker 的 Compose 项目。Python 只看状态和日志无需 Docker。试跑和 Compose 演练需要本机 Docker 与[相应的试验镜像](docs/ADOPTION.md)。终端会显示临时地址、管理员口令、原服务版本地址和发布目标。

登录后自动进入本机示例，先核对并保存允许查看的目录。要试跑或使用 Compose 时，再在「配置中心 → 系统与访问」启用 Docker 管理。依次体验识别、仅观察、隔离试跑、同版本接管，再单独授权发布。发布控制台可准备候选、切换和回退。退回接入基线后可在接入记录中撤销接管。

只对可核实、单实例、无状态的 HTTP 服务开放正式接管。无需修改现有域名、代理和业务站点。试跑使用无外网临时容器，结果留存，容器自动清理。按 Ctrl+C 退出后清理本次演练。已有 v1/v2 实例首次接管会先备份并启用 v3，升级和交还请参阅[测试指南](docs/ADOPTION.md)。

## 第二阶段快速入口

在 macOS 上可直接运行 [Demo-Python.command](Demo-Python.command)，创建一个独立控制台和真实的本机订单 API。终端会打印一次性地址、口令、版本目录和演练包。正常升级、故障恢复和手动退回的完整步骤见[二期验收指南](docs/PHASE2.md)。演练不会读取既有实例配置。

- [Python 源码交付](examples/python/README.md)支持独立虚拟环境、锁定依赖、uv 导出、在线或离线 wheel、旧版接管、失败自动恢复和按版本清理。
- [Compose 服务交付](examples/compose/README.md)支持只读发现、容器日志与受控启停。业务发布只更新已登记的单个无状态服务，保留末位镜像声明。
- 配置中心保留旧版静态站点和 Java 服务。第一次启用新版字段时会先显示差异并请求确认。

## 五分钟试用

使用 Python 3.11 或 3.12，从项目目录运行。首次初始化按提示设置至少 12 个字符的管理员口令。演示日志完全由本机生成。

**macOS 和 Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --prefer-binary -r requirements.txt
.venv/bin/python -m fastlog init --sample
./scripts/start.sh
```

macOS 也可以双击 `Start-FastLog-OSS.command`。它会在项目内准备虚拟环境，并启动同一个前台入口。

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --prefer-binary -r requirements.txt
.\.venv\Scripts\python.exe -m fastlog init --sample
.\scripts\start.bat
```

访问 [127.0.0.1:18088](http://127.0.0.1:18088/)。默认关闭发布与独立启停，先在日志页搜索 `WARN`。随后可用[两份合成站点包](docs/TESTING.md)体验首次建站、版本升级与旧制品重发。按 Ctrl+C 停止前台进程。

## 支持范围

| FastLog 所在环境 | 本机操作 | 远程 Linux |
| --- | --- | --- |
| Windows 原生，前台或 WinSW | 文件日志、主机指标、已注册 Windows 服务、JAR 与静态站点、历史备份恢复 | SSH/SFTP |
| Linux 原生，前台或 systemd | 文件日志、主机指标、Python、Compose、systemd、Shell、JAR 与静态站点 | SSH/SFTP |
| Docker Compose | 只读挂载的文件日志与控制台状态 | SSH/SFTP |
| macOS 本地试用 | 文件日志、主机指标、Python 脚本、Docker Desktop、Shell 和静态站点 | SSH/SFTP |

- **日志** 支持 UTF-8、UTF-8-SIG、GBK、GB2312，支持追踪、暂停、时间定位、搜索上下文、跨文件检索、原始下载和筛选导出。
- **配置中心** 支持主机与账号、独立日志来源、应用向导、草稿、变更检查、版本冲突检测、手工 YAML 待确认和配置历史。
- **发布控制台** 支持手动上传 JAR、ZIP、TAR.GZ，复用已发布包，核对目标、摘要和站点变更。生产环境需输入应用 ID。任务中断后保留记录，待核实目标禁止重复写入。
- **运维监控** 分开展示资源、服务状态、TCP、HTTP 与可选运行版本。远程应用主动选择是否采样，发布验证重新发起探测。

单实例、单进程、同一时间一项写任务。FastLog 自身的 Compose 部署与业务项目独立。控制台容器不默认挂载宿主 Docker 套接字。业务项目暂不支持整栈重建、在线构建、多副本切换、远程 Windows、批量发布和数据库回滚。

## 部署边界

默认数据目录 `~/.fastlog-oss`。可用 `FASTLOG_OSS_HOME` 指定全新专用目录。管理员可以配置文件读取位置、SSH 主机、服务和脚本，须视为可信运维人员。建议使用低权限运行账户，只开放必要的目标目录和服务。请保留回环监听，在受控网络内使用。口令、私钥、实例目录和实际制品均应单独保管。

## 开发验证

```sh
python -m pip install --prefer-binary -r requirements-dev.txt
python -m pytest -q
python -m ruff check .
```

[CI](.github/workflows/verify.yml) 包括 Windows、Linux、临时已注册服务、Compose 重建和浏览器流程。独立浏览器测试与手工验收方法见[测试手册](docs/TESTING.md)。

## 许可证

本次提供公开测试源码，尚未选定或附加开源许可证。
