# 升级 FastLog 控制台与找回旧数据

想先练一遍？在装好依赖的新程序目录运行 `python scripts/demo_upgrade.py`。用终端里的临时地址和口令登录，按提示检查、升级、模拟误改、恢复。对比三份订单提醒设置，最后应看到 **3 次、8 次、3 次**。关掉终端前按 Ctrl+C 清理示例。

## 先选对入口

| 目的 | 该用哪个功能 |
| --- | --- |
| 改错了应用登记或日志设置 | 备份与恢复 → 控制台配置 |
| 想退回刚发布的业务版本 | 备份与恢复 → 应用文件，或发布控制台的版本退回 |
| 要换 FastLog 版本，保留当前设置、任务、制品和历史 | 备份与恢复 → 整个控制台 → 升级控制台 |
| 从完整备份重新建立 FastLog | 备份与恢复 → 整个控制台 → 从备份恢复。控制台打不开时也可直接执行下方的恢复命令 |

v1.0.0 的网页仅做在线初检和生成操作指引，不会停服。v0.9.0 还没有这个入口，可直接用下载的新版工具。先在单独目录解压新程序，按[安装说明](INSTALL.md)创建新的 Python 3.11 或 3.12 环境并安装依赖，**不要在新位置运行 init**。旧程序、旧环境和旧数据留在原地。

## 开始前核对

1. 记下原程序目录、实际数据目录、服务运行账号、环境变量来源和启动方式。检查主机和应用清单、任务及日志。保存以下步骤，停机后网页会断开。
2. 完成或结束分批更新、发布和接入，核实中断的操作。处理未生效的配置，等通知发完。只停 FastLog，业务可以继续运行。此时控制台的日志查看、定期检查和通知都会暂停。
3. 用相同运行账号操作。原目录、备份、新副本三个位置必须独立。指定绝对路径，目标本身不能存在，上一级要事先创建并授予运行账号读写权限。不要放进程序目录、业务目录、日志来源或另一个实例。按完整文件大小给备份和新副本各留一份空间，另留余量。
4. 每条命令成功后再执行下一条。`doctor` 和 `upgrade` 会尝试取得实例锁，发现仍在运行、文件不完整、待处理操作或不兼容配置时会停下。命令不会自动切换服务，也不会升级应用的配置格式或启动发布。

## macOS 和 Linux 前台

以下在新程序根目录操作。默认实例在用户目录下，其他安装方式请替换 `old`。路径里有空格时保留引号。

```sh
old="$HOME/.fastlog-oss"
backup="$HOME/fastlog-before-100"
new="$HOME/fastlog-100"
.venv/bin/python -m fastlog doctor --home "$old"
.venv/bin/python -m fastlog upgrade --home "$old" --backup "$backup" --to "$new"
.venv/bin/python -m fastlog verify "$backup"
```

前三个操作都成功后，执行 `FASTLOG_OSS_HOME="$new" ./scripts/start.sh`。该设置只影响这次启动。确认后再将新路径写入自己的启动设置。日后要从备份找回数据，先停当前控制台，再运行下面两条命令。

```sh
.venv/bin/python -m fastlog restore "$backup" --to "$HOME/fastlog-recovered"
FASTLOG_OSS_HOME="$HOME/fastlog-recovered" ./scripts/start.sh
```

**Linux systemd**　使用安装模板时先停止 `FastLogOSS.service`。默认旧数据位于 `/var/lib/fastlog-oss`，通常无权在 `/var/lib` 下直接创建同级目录。请管理员先准备一个独立的可写上级目录，例如 `/var/lib/fastlog-copies`，归 `fastlogoss` 所有。以该账号执行检查和升级，备份与新副本均放在此目录下。切换前核对服务的 `WorkingDirectory`、`ExecStart`、`StateDirectory` 和 `FASTLOG_OSS_HOME`，同时检查 `/etc/fastlog-oss/fastlog.env` 中是否覆盖了路径。保存旧单元，更新后执行 `systemctl daemon-reload`，再启动 FastLogOSS 服务。退回时还原旧单元和环境设置。

## Windows 前台和 WinSW

使用 PowerShell，按实际位置修改以下路径。前台默认在用户目录下。安装模板使用 `C:\ProgramData\FastLogOSS\instance`，请确保服务运行账号对新目录也有读写权限。

```powershell
$old = Join-Path $HOME '.fastlog-oss'
$backup = Join-Path $HOME 'fastlog-before-100'
$new = Join-Path $HOME 'fastlog-100'
.\.venv\Scripts\python.exe -m fastlog doctor --home $old
.\.venv\Scripts\python.exe -m fastlog upgrade --home $old --backup $backup --to $new
.\.venv\Scripts\python.exe -m fastlog verify $backup
```

前台验证时，在当前窗口设置 `$env:FASTLOG_OSS_HOME = $new` 后运行 `.\scripts\start.bat`。仅在需要恢复时执行下列命令。

```powershell
$restored = Join-Path $HOME 'fastlog-recovered'
.\.venv\Scripts\python.exe -m fastlog restore $backup --to $restored
$env:FASTLOG_OSS_HOME = $restored
.\scripts\start.bat
```

**WinSW**　先通过原有包装器停止 FastLogOSS 服务。保留旧 XML 和包装器。在服务配置里同步调整 `executable`、`workingdirectory` 和 `FASTLOG_OSS_HOME`，保留服务账号、口令来源和日志路径。使用原包装器位置时核对 `%BASE%` 的实际位置。若改变包装器位置，按[安装说明](INSTALL.md)重新注册服务。只启动一个版本。退回时恢复旧程序路径和配套的数据目录。

## Docker Compose

使用新版 `compose.yaml`，在新目录沿用**原 Compose 项目名**、日志挂载、外部凭据及端口设置。先记下原程序目录和镜像，保留可退回的旧镜像标记。换了解压目录时，可显式设置 `COMPOSE_PROJECT_NAME` 为原项目名。若找不到原数据卷请停下核对，不要初始化空实例。

默认旧数据在 `fastlog-state` 卷。新版另挂载 `fastlog-copies` 卷，容器内 `/var/lib/fastlog-copies/instances` 供 UID 10001 写入，兼容旧卷只可写 `instance` 子目录的情况。下面用的是容器内绝对路径。在旧版已停止后逐条运行。

```sh
docker compose config --quiet
docker compose build fastlog
old=/var/lib/fastlog-oss/instance
copies=/var/lib/fastlog-copies/instances
docker compose run --rm --no-deps fastlog doctor --home "$old"
docker compose run --rm --no-deps fastlog upgrade --home "$old" --backup "$copies/before-100" --to "$copies/v100"
docker compose run --rm --no-deps fastlog verify "$copies/before-100"
export FASTLOG_OSS_CONTAINER_HOME="$copies/v100"
docker compose up -d --no-deps fastlog
```

切换成功后将 `FASTLOG_OSS_CONTAINER_HOME` 固定在该项目的环境配置中，避免下次重建容器时又打开默认旧目录。容器内的 `FASTLOG_OSS_HOME` 由 Compose 映射。要恢复时先停当前控制台，用相同项目名、相同的两个卷执行以下命令。

```sh
docker compose stop fastlog
docker compose run --rm --no-deps fastlog restore "$copies/before-100" --to "$copies/recovered"
export FASTLOG_OSS_CONTAINER_HOME="$copies/recovered"
docker compose up -d --no-deps fastlog
```

旧版回退要使用保留的旧镜像和旧数据卷。不要执行 `docker compose down -v`。备份和新副本同处一台主机，另存一份离机备份才能防止整机故障。

## 怎样判断成功

- 登录控制台，查看 `GET /api/health`、实际版本和数据路径。对照原清单核对应用、日志来源、任务、接入记录和告警设置，实际打开一条日志。确认外部路径、账号和服务仍对应现场，再恢复日常发布。
- 如果只是新程序无法启动，停掉新程序，恢复旧启动配置，用旧程序和原目录启动。升级后产生的新记录不会自动合并回旧目录。若已操作过真实业务，先核对线上实际版本与任务状态。
- 只有备份可用时，先 `verify` 再 `restore` 到另一个新目录。恢复会再次校验。出现磁盘空间不足、文件发生变化、校验失败等情况，保留现场，换位置或找回另一份完整备份。不要直接把 `backup/instance` 当作运行目录。

## 备份范围和限制

单独做备份可执行 `python -m fastlog snapshot /绝对路径/新备份 --home /绝对路径/原实例`。五个维护命令均可在末尾加 `--json`，失败返回非零状态。清单中的版本号是生成备份的工具版本。保管好备份目录里的隐藏标记、`manifest.json` 和 `instance`，不要向备份目录添加其他文件。

- 包含实例内的配置、登录校验信息、接入与发布记录、制品、告警和通知记录、草稿及历史。进程锁 `.running` 除外。文件按 SHA-256 和大小逐一核对，旧版共用同一个文件的发布包会独立复制。只调整副本中指向内置示例日志的登记路径。
- 支持相同平台恢复，Windows、Linux 原生、macOS 和 Docker 分别核对。不能直接把 Windows 路径转换为 Linux 路径。外部业务文件、数据库、服务定义、SSH 密钥、环境变量、邮件与 Webhook 凭据需另行保管。
- 备份未加密，校验只能检查内容一致性。仅从可信来源恢复，按原实例标准限制读写权限。使用服务账号恢复时核对文件属主和访问权限，工具不复制系统账号、ACL 或服务注册信息。
