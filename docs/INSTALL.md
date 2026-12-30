# 安装、升级与卸载 FastLog OSS

首次体验建议在独立测试环境使用前台启动或 Docker Compose，登录后先查看示例日志。准备长期运行时，可选择 Windows 的 WinSW 或 Linux 的 systemd。所有方式都运行单个 Web 进程，同一份实例数据同一时间只能由一个进程使用。

| 运行方式 | 启动入口 | 默认实例位置 |
| --- | --- | --- |
| macOS 前台 | [Start-FastLog-OSS.command](../Start-FastLog-OSS.command) 或 [scripts/start.sh](../scripts/start.sh) | 默认用户目录下的 `.fastlog-oss`，双击启动的实际路径见终端提示 |
| Linux 前台 | [scripts/start.sh](../scripts/start.sh) | 当前用户的 `~/.fastlog-oss` |
| Windows 前台 | [scripts/start.bat](../scripts/start.bat) | 当前用户的 `%USERPROFILE%\.fastlog-oss` |
| Linux systemd | [FastLogOSS.service](../scripts/FastLogOSS.service) | `/var/lib/fastlog-oss` |
| Windows WinSW | [FastLogOSS.xml](../scripts/FastLogOSS.xml) | `%ProgramData%\FastLogOSS\instance` |
| Docker Compose | [compose.yaml](../compose.yaml) | `fastlog-state` 卷内的 `instance` 目录 |

本机默认访问 [http://127.0.0.1:18088](http://127.0.0.1:18088)。仅在服务器上安装时，可从本地电脑打开到该服务器回环端口的 SSH 转发。需要在局域网提供服务时，应先配置受控的 HTTPS 入口和访问规则。修改监听地址或端口后需要重启进程。

## 1. 初始配置

- 原生安装使用 Python 3.11 或 3.12，命令从项目根目录执行。Linux 需要可用的 `venv` 模块。容器安装直接跳到第 4 节。
- `FASTLOG_OSS_HOME` 指定专用的绝对路径。初次使用空目录或尚不存在的目录。实例标识、配置、账号摘要、历史、制品和任务数据都要保留。切勿指向其他应用的数据目录、程序目录或已有业务配置。
- `python -m fastlog init --sample` 用于首次初始化并添加合成日志。不需要样例时省略 `--sample`。初始化时可按提示设置管理员口令，至少 12 个字符。启动时也能创建缺失的空实例，管理员口令未配置前不能登录。
- 可以在进程环境中注入 `FASTLOG_OSS_ADMIN_TOKEN`，其优先级高于本地保存的管理员口令。可选的 `FASTLOG_OSS_VIEWER_TOKEN` 是独立的只读口令，不能与管理员口令相同。不要把真实口令写入代码、XML、Compose 文件或命令历史。
- 前台与托管服务的默认实例目录不同。需要沿用前台初始化结果时，先停止前台进程，再为服务配置同一目录和正确权限。新装实例的发布与独立启停默认关闭。

## 2. Linux

### 直接运行

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m fastlog init --sample
./scripts/start.sh
```

脚本定位到项目根目录，执行 `.venv/bin/python -m fastlog serve`。窗口内按 Ctrl+C 停止。使用 Python 3.11 时替换第一条命令的解释器名称。没有 systemd 的 Linux 也可以使用此前台方式。

### 注册为 systemd 服务

示例使用程序目录 `/opt/fastlog-oss`、系统账户 `fastlogoss` 和独立的实例目录。先把程序放到该目录，在最终安装位置创建虚拟环境、安装依赖，保证服务账户能读取程序并执行解释器。下面的创建命令用于全新安装，账户或目录已存在时先核对归属。

```sh
cd /opt/fastlog-oss
sudo useradd --system --user-group --home-dir /var/lib/fastlog-oss --no-create-home --shell /usr/sbin/nologin fastlogoss
sudo install -d -m 0700 -o fastlogoss -g fastlogoss /var/lib/fastlog-oss
sudo -u fastlogoss env FASTLOG_OSS_HOME=/var/lib/fastlog-oss .venv/bin/python -m fastlog init --sample
sudo install -m 0644 scripts/FastLogOSS.service /etc/systemd/system/FastLogOSS.service
sudo systemctl daemon-reload
sudo systemctl enable --now FastLogOSS.service
systemctl status FastLogOSS.service
```

可选环境文件为 `/etc/fastlog-oss/fastlog.env`，每行写一个 `变量名=值`，建议由管理员维护并限制为仅 root 可读。修改后执行 `sudo systemctl restart FastLogOSS.service`。用 `journalctl -u FastLogOSS.service -n 100` 查看启动日志。

如果要管理已有的业务 systemd 单元，请只授予指定业务单元的操作权限。勾选非交互 sudo 时，发布动作调用 `sudo -n systemctl stop -- <业务单元>` 和 `sudo -n systemctl start -- <业务单元>`。目标账户还要能在应用目录暂存、校验文件并保留所需属主和权限。使用已有 Shell 更新脚本时，先阅读[交接契约与隔离演练](../examples/shell/README.md)。

## 3. Windows

### 直接运行

以下命令在 PowerShell 的项目根目录执行。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m fastlog init --sample
.\scripts\start.bat
```

前台窗口按 Ctrl+C 停止。安装服务前先关闭前台实例，避免占用相同端口。长期运行时，Python 解释器和虚拟环境都要允许服务账户执行，建议使用所有用户均可访问的 Python 安装位置。

### 通过 WinSW 注册服务

模板按 [WinSW 2.12.0 的 XML 配置](https://github.com/winsw/winsw/blob/v2.12.0/doc/xmlConfigFile.md) 编写。自行从 [WinSW 发布页](https://github.com/winsw/winsw/releases/tag/v2.12.0) 选择匹配系统的二进制并核对来源，将其重命名为 `FastLogOSS.exe`，与 `scripts\FastLogOSS.xml` 放在一起。仓库不附带该可执行文件。

建议使用独立的程序目录，例如 `C:\Apps\FastLog-OSS`。模板使用 LocalService，管理服务名固定为 `FastLogOSS`。以管理员身份在最终安装目录运行以下 PowerShell 命令。先确认该服务名尚未被使用。

```powershell
$base = Join-Path $env:ProgramData 'FastLogOSS'
$env:FASTLOG_OSS_HOME = Join-Path $base 'instance'
$serviceLogs = Join-Path $base 'service-logs'
New-Item -ItemType Directory -Path $env:FASTLOG_OSS_HOME, $serviceLogs -Force
icacls $base /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)M'
.\.venv\Scripts\python.exe -m fastlog init --sample
.\scripts\service.bat install
.\scripts\service.bat start
.\scripts\service.bat status
```

上面的权限设置仅适用于新建的专用目录，分别授予 SYSTEM 和管理员完全控制、LocalService 修改权限。服务账户还需要对程序、虚拟环境和业务日志有读取权限。初始化使用的环境变量只对当前终端生效，服务实例目录由 XML 独立设置。服务输出位于 `%ProgramData%\FastLogOSS\service-logs`。

用 `.\scripts\service.bat stop` 停止服务。脚本会等待 Windows 返回已停止状态。若等待超时，先检查服务和未结束的任务，再更换文件或卸载。接入业务服务时，请填写已有的 Windows 服务注册名，并按需单独授予服务控制和目标目录权限。不要把管理服务自身设为业务目标。

## 4. Docker Compose

需要能构建 Linux 镜像的 Docker 环境和 Compose 插件。首次在项目根目录执行以下命令。

```sh
docker compose config --quiet
docker compose build
docker compose run --rm --no-deps fastlog init --sample
docker compose up -d
docker compose ps
docker compose logs --tail 100 fastlog
```

镜像运行账户为 UID/GID `10001:10001`。容器使用 `FASTLOG_OSS_CONTAINER=1`，内部默认监听 `0.0.0.0:18088`，宿主机只发布到 `127.0.0.1:18088`。如需改宿主机端口，可只修改 Compose 端口映射的中间一项。修改容器内端口时还要同步修改端口映射和镜像健康检查。

**实例数据。** 命名卷挂到 `/var/lib/fastlog-oss`。镜像中预建了归运行账户所有的 `instance` 子目录，首次使用空卷时由 [Docker 的卷初始化机制](https://docs.docker.com/engine/storage/volumes/#mounting-a-volume-over-existing-data) 填充。若改为绑定宿主机数据目录，须提前准备可供 UID 10001 读写的 `instance` 子目录。请挂载整个数据目录，以便配置和快照可以原子替换。保持相同的 Compose 项目名以便重用原卷。

**升级副本。** 新版另将 `fastlog-copies` 卷挂到 `/var/lib/fastlog-copies`，用其中的 `instances` 目录存放备份和新副本。使用 `FASTLOG_OSS_CONTAINER_HOME` 指定要启动的容器内数据路径，未设置时仍使用原目录。详细步骤见[升级与恢复](UPGRADE.md)。

**只读业务日志。** 默认把仓库内的 `examples/logs` 绑定到容器的 `/logs`。在日志来源中选择本机，填写 `/logs` 和 `*.txt` 即可试读。要换成真实日志，请在启动 Compose 前设置 `FASTLOG_OSS_LOG_DIR` 为已有的宿主机绝对目录，为 UID 10001 授予目录遍历和文件读取权限，然后执行 `docker compose up -d`。按实际文件名调整匹配规则。不要挂载整个宿主机文件系统或 Docker 套接字。

**权限边界。** 容器内的本机仅支持文件日志和 FastLog 自身状态。管理宿主机或其他 Linux 主机时，应将其登记为 SSH 目标。将核对过的 `known_hosts` 和私钥单独以只读方式挂载，在配置中心使用容器内的绝对路径。若采用密码环境变量，在 Compose 的 `environment` 下再列出对应的 `FASTLOG_OSS_SSH_*` 变量名，由运行环境注入值。

## 5. 首次验证与维护

1. 请求 `GET /api/health`。Linux 可执行 `curl -fsS http://127.0.0.1:18088/api/health`，PowerShell 可执行 `Invoke-RestMethod http://127.0.0.1:18088/api/health`。服务健康只代表 FastLog 自身可访问。
2. 登录管理员账号，查看示例日志，搜索 `WARN`。确认实际实例位置正确，再添加只读业务日志目录并试读。需要远程连接时，先核对主机指纹和账号权限。
3. 重启一次，确认配置、任务和审计记录仍在。内存会话需要重新登录。遇到“已有进程”时，请确认没有前台、系统服务或容器同时使用这份数据。
4. 需要上线发布功能时，先在专用测试目标演练备份、停止失败和探测失败。系统级业务发布开关与独立启停开关分别管理。HTTP 和 TCP 探测从 FastLog 进程所在网络发出，SSH 连接本身不会转发探测流量。

### 升级和退回

使用 v0.3.0 接管已有项目时，首次正式接管才启用 v3 管理关系。升级前保存完整实例与业务恢复材料。降级前先交还接管项目或安排其他维护者接手，核实运行方式再恢复旧程序及其匹配的实例备份。详见[接管与降级说明](ADOPTION.md)。

先保留原程序和原数据，在独立目录准备新程序与依赖。在「配置中心 → 备份与恢复 → 整个控制台」查看在线检查。旧版没有入口时，直接使用新程序的命令。结束未完成任务，停下 FastLog，再运行 `doctor` 和 `upgrade`。校验通过后用新副本启动，确认登录、配置和日志。需要退回时先停新版，再用旧程序打开原目录。

[按平台升级、恢复和退回](UPGRADE.md) · [先用订单示例演练](TESTING.md#控制台升级与恢复演练)

### 卸载

- 前台运行时按 Ctrl+C 停止，确认实例位置后移除程序和虚拟环境。
- systemd 执行 `sudo systemctl disable --now FastLogOSS.service`，仅移除本次安装的 `/etc/systemd/system/FastLogOSS.service`，再执行 `sudo systemctl daemon-reload`。
- WinSW 依次执行 `.\scripts\service.bat stop` 和 `.\scripts\service.bat uninstall`，之后再移除包装器和程序。
- Docker Compose 执行 `docker compose down`，保留状态卷。不要加 `-v`，该选项会同时删除命名卷。

默认保留实例数据、业务日志、发布备份和外部凭据。彻底清理前，先确认归属和备份可用性。
