# FastLog OSS

面向小型运维团队的文件日志查看、应用发布与基础监控控制台。一个 Python 进程提供网页和接口。配置与任务落盘，无需外部数据库或前端构建工具。

**1.0.0 本地验收版** · [控制台升级与恢复](docs/UPGRADE.md) · [新手操作](docs/QUICK_START.md) · [Linux 验证](docs/LINUX_VALIDATION.md) · [已有项目接入与交还](docs/ADOPTION.md) · [验收记录](docs/LOCAL_ACCEPTANCE.md) · [配置中心与发布诊断](docs/PATCH_021.md) · [Python 与 Compose 验收指南](docs/PHASE2.md) · [安装与升级](docs/INSTALL.md) · [从建应用到发布](docs/TESTING.md) · [配置与恢复](docs/OPERATIONS.md) · [English](docs/EN.md)

## 第一次接入

打开 **配置中心 → 快速开始**，在「你想做什么？」里选择一项。

| 入口 | 要填什么 | 保存后去哪儿 |
| --- | --- | --- |
| 部署应用 | 先选「部署新项目」或「接入已有项目」，再选 Java、静态网页、Python 或 Docker Compose | 在「我的应用」继续接入或修改设置，在「发布控制台」确认发布 |
| 接入日志 | 日志文件夹和读取账号 | 试读后在「日志查看」阅读 |
| 添加监控 | 网站网址、服务地址或服务器端口 | 在「运维监控」查看结果，在「监控设置」编辑、暂停或删除 |
| 添加服务器 | Linux 主机地址、SSH 端口和账号 | 在「服务器与账号」管理连接 |

只有部署需要选择项目类型。填网址只会添加监控，不会创建应用。保存部署设置后可以跳过日志和监控，以后在「我的应用」右侧点「…」再关联。发布时的验证独立执行。

第一次使用可打开[接入指引](static/guide.html)或[使用说明](docs/QUICK_START.md)。在表单旁打开指引，会保留已填内容。

## 运维告警与通知

已有定期监控时，打开 **配置中心 → 告警与通知 → 告警设置**，开启后选择关注的服务。可选本机 CPU、内存和磁盘用量。持续异常只提醒一次，连续正常后再提醒恢复。告警默认关闭，开启后可只保存在控制台。邮件和 Webhook 需要单独配置，告警不会触发发布、回退或重启。

先在本机运行 `python scripts/demo_alerts.py`，按终端提示登录临时控制台。点「模拟故障」，确认告警，再点「恢复正常」。两条消息都只送到本机模拟收件箱。[操作步骤](docs/QUICK_START.md#告警与通知) · [配置外发](docs/OPERATIONS.md#通知渠道) · [本机演练](docs/TESTING.md#订单-api-告警演练)

## 多台服务器分批更新

同一项目部署在多台机器上时，先把每个位置分别登记为应用。在**发布控制台**选好首个应用和版本，点「分批更新」。先只更新一个目标，看过实际效果再决定是否继续。每个目标都有自己的发布记录和恢复入口。批次不会改变代理或流量分配。

想在本机试一遍，在安装好依赖的原生系统运行 `python scripts/demo_batches.py`。打开终端给出的控制台和三个站点的版本页，可练习只更新主站、继续东区和西区、单独恢复一个站点。详见[分批更新步骤](docs/QUICK_START.md#分批更新)和[本地演练](docs/TESTING.md#三个站点分批更新)。

## 控制台升级与恢复

在 **配置中心 → 备份与恢复 → 整个控制台** 检查运行环境、设置、任务和通知。新程序在停机后校验旧实例，创建完整备份和升级副本。确认可用后再切换启动目录。支持同一平台恢复到新目录。业务站点、数据库和外部凭据请另外保存。

安装依赖后运行 `python scripts/demo_upgrade.py`，在独立示例里体验「检查 → 备份并升级 → 模拟误改 → 恢复」。[各平台操作步骤与退回方法](docs/UPGRADE.md) · [测试范围](docs/LOCAL_ACCEPTANCE.md)

## 备份与恢复

管理员进入 **配置中心 → 备份与恢复**。改设置前用「控制台配置」留一份登记清单。更新网页或系统服务管理的 JAR 前，用「应用文件」保存当前内容。恢复之前先看差异，确认后会保留被替换的那一份。可在原位置重建已丢失的网页目录。

文件备份支持本机 Windows、Linux、macOS 静态网页，以及 Windows 服务和 Linux systemd 的 JAR，支持 SSH 管理的 Linux 目标。Python 和 Compose 继续用版本退回。备份保存在原机器上，整机故障需要另备异地副本。[简单操作](docs/QUICK_START.md#备份与恢复) · [保留规则和适用范围](docs/OPERATIONS.md#备份与恢复)

## 查看 Caddy 域名

管理员打开 **配置中心 → 服务器与账号 → 查看 Caddy 域名**，点「看示例」就能看到每个域名和访问路径转到哪个服务，哪些网页直接从目录提供。也可以选一份配置副本，或指定服务器上的一个文件。[示例文件](examples/caddy/Caddyfile) · [操作步骤](docs/QUICK_START.md#查看-caddy-域名)

只读文件，不访问网站、不修改 Caddy，也不创建应用或监控。页面列出可能对应的应用和判断理由。是否正在使用这份配置仍需人工核对。

## 从 GitHub 手动发布

已配置发布权限的 Python 应用和静态网页，在 **发布控制台 → 从 GitHub 选择** 填写公开仓库地址，选分支、标签或完整提交编号。核对后加入待发布列表，预检和上线仍需另外确认。只会下载文件，不会自动构建、跟随分支更新或定时发布。Java 继续上传 JAR，Compose 继续选择镜像。

[按步骤选版本和文件夹](docs/QUICK_START.md#从-github-选择版本) · [下载上限、记录与恢复](docs/OPERATIONS.md#github-公开仓库)

## 查看已有项目

- 在「配置中心 → 服务器与账号」选「查找已有项目」。给出项目文件夹后，FastLog 只检查本层与下一层。可选核对 Linux 系统服务和当前账号的用户服务。识别出框架或服务同目录后，还需人工核对启动方式。
- 在「我的应用」点击名称，查看登记版本、实测版本、发布记录、日志、监控与设置。检查一次不会添加持续监控。
- Compose 的「项目服务与数据」展示项目内的容器、依赖、镜像、挂载和日志。接管和发布仍限制为已核实的单个无状态服务。
- 试运行和发布页面直接显示缺少的权限。全局开关会影响其他已授权的应用或主机。核对范围后逐项确认，授权会持续生效。

## 从现有服务开始

在 macOS 双击 [Demo-Adoption.command](Demo-Adoption.command)，Linux 可运行 `sh Demo-Adoption.command`。选 1 体验 Python 订单 API，选 2 体验带独立 worker 的 Compose 项目。Python 只看状态和日志无需 Docker。试跑和 Compose 演练需要本机 Docker 与[相应的试验镜像](docs/ADOPTION.md)。终端会显示临时地址、管理员口令、原服务版本地址和发布目标。

登录后自动进入本机示例，先核对并保存允许查看的目录。要试运行或使用 Compose 时，按页面提示核对 Docker 管理授权。依次体验识别、核对、隔离试跑、同版本接管，再单独授权发布。发布控制台可准备新版本、发布和回退。退回接管时的版本后，可在接入记录中恢复原来的管理方式。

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
- **运维监控** 分开展示资源、服务状态、TCP、HTTP 与可选运行版本。支持单独检查公网网址、服务地址与端口。发布验证单独执行。

单实例、单进程、同一时间一项写任务。FastLog 自身的 Compose 部署与业务项目独立。控制台容器不默认挂载宿主 Docker 套接字。业务项目暂不支持整栈重建、在线构建、多副本切换、远程 Windows、批量发布和数据库回滚。

## 部署边界

默认数据目录 `~/.fastlog-oss`。可用 `FASTLOG_OSS_HOME` 指定全新专用目录。管理员可以配置文件读取位置、SSH 主机、服务和脚本，须视为可信运维人员。建议使用低权限运行账户，只开放必要的目标目录和服务。请保留回环监听，在受控网络内使用。口令、私钥、实例目录和实际制品均应单独保管。

## 开发验证

```sh
python -m pip install --prefer-binary -r requirements-dev.txt
python -m pytest -q
python -m ruff check .
```

[CI](.github/workflows/verify.yml) 包括 Windows、Linux、macOS、离线升级恢复、临时已注册服务、Compose 重建和浏览器流程。独立浏览器测试与手工验收方法见[测试手册](docs/TESTING.md)。

## 许可证

本次提供公开测试源码，尚未选定或附加开源许可证。
