# FastLog OSS

面向小型运维团队的文件日志查看、应用发布与基础监控控制台。一个 Python 进程提供网页和接口。配置与任务落盘，无需外部数据库或前端构建工具。

**0.1.0 公开测试版** · [安装与升级](docs/INSTALL.md) · [从建应用到发布](docs/TESTING.md) · [配置与恢复](docs/OPERATIONS.md) · [English](docs/EN.md)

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
| Linux 原生，前台或 systemd | 文件日志、主机指标、已有 systemd 单元、Shell 交接与静态站点 | SSH/SFTP |
| Docker Compose | 只读挂载的文件日志与控制台状态 | SSH/SFTP |
| macOS 本地试用 | 文件日志、主机指标、Shell 和静态站点 | SSH/SFTP |

- **日志** 支持 UTF-8、UTF-8-SIG、GBK、GB2312，支持追踪、暂停、时间定位、搜索上下文、跨文件检索、原始下载和筛选导出。
- **配置中心** 支持主机与账号、独立日志来源、应用向导、草稿、变更检查、版本冲突检测、手工 YAML 待确认和配置历史。
- **发布控制台** 支持手动上传 JAR、ZIP、TAR.GZ，复用已发布包，核对目标、摘要和站点变更。生产环境需输入应用 ID。任务中断后保留记录，待核实目标禁止重复写入。
- **运维监控** 分开展示资源、服务状态、TCP、HTTP 与可选运行版本。远程应用主动选择是否采样，发布验证重新发起探测。

首版限定单实例、单进程、单任务。Docker 供部署 FastLog 自身使用，业务容器只支持挂载后的文件日志。暂未提供容器编排、journald、远程 Windows、批量发布、网页自更新或 Linux 历史备份一键恢复。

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
