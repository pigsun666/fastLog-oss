# Python 源码发布演练

使用已装好 FastLog-OSS 依赖的 Python，在仓库根目录运行示例。目标机要能创建虚拟环境。下列示例只监听本机回环地址，所有业务数据放在新的用户目录中。若 18080 已占用，请换一个空闲端口，并在控制台填相同的端口。

```sh
python examples/python/setup_demo.py --root "$HOME/fastlog-orders-demo" --port 18080
```

脚本拒绝复用已有路径。它会安装标准库示例的初始版本，启动 `1.4.2` 并在 `packages/` 下放置可上传的 ZIP。选择本机 Linux 或 macOS、Python 源码和固定脚本组，在配置中心使用以下设置。

| 字段 | 值 |
| --- | --- |
| 服务脚本目录 | 命令输出的脚本目录，通常为 `$HOME/fastlog-orders-demo/bin`，填写展开后的绝对路径 |
| 部署根目录与 Python 解释器 | 使用命令输出的两个绝对路径 |
| 项目子目录 | `.` |
| 依赖 | 仅标准库、`requirements.lock`、离线 |
| 日志 | 根目录下 `shared/orders.log` |
| HTTP 检查与版本 | 端口 `18080`、`/ready`、`/version`，建议超时 15 秒 |

开启系统及应用发布开关。上传 `orders-1.5.0.zip`，以 `1.5.0` 为目标版本，先准备再确认切换。上传 `orders-1.5.1.zip` 后以同样方式切换，示例的 `/ready` 将持续返回 503，系统应恢复 `1.5.0`。主动退回上一版时应恢复 `1.4.2`。结束时在终端执行 `"$HOME/fastlog-orders-demo/bin/stop"`。

## 将已有项目接入受管目录

仅需看日志时无需调整原项目。需要发布时，先用已验证的旧版本源码包建立独立基线。务必以部署账号在目标机器本地执行，选择不存在的目录和现有的父目录，不要把脚本指向正在使用的应用目录。

```sh
python examples/python/prepare_baseline.py \
  --root /srv/orders-managed --package /tmp/orders-1.4.2.zip \
  --python /usr/bin/python3.12 --version 1.4.2 \
  --strategy pip_locked --source offline --lock requirements.lock
```

该命令只在新目录创建 `releases/r-baseline`、`shared`、`current` 与版本清单。不会切换旧服务。失败时不要移动已生成的虚拟环境，修复后在新的空路径重试。正式接入前由运维把数据、日志、环境配置等指向持久目录，在维护窗口切换固定启动入口，确认初始版本可正常处理业务，并保留原启动方式作为恢复预案。

- **脚本方式**　选择版本目录外的专用脚本目录。`start`、`stop`、`status` 均须可执行且不接收用户参数。状态脚本在运行时以退出码 0 输出 `PID 1234 r-baseline`，已停止时返回 3。其他结果表示无法确认。脚本本身只负责启停和读取状态。
- **systemd 方式**　`orders.service` 对应本示例的 `--root /srv/orders --no-start` 模式。替换用户名和路径，先在目标主机安装并确认单元正常运行。自有项目须按项目实际入口改写脚本。启动时先解析 `current` 的真实目录，将工作目录切到该版本的 `app`，再用该版本的 `.venv/bin/python` 以绝对路径启动前台主进程。Linux 会核验主进程的启动路径和工作目录，部署账号需要能读取对应的 `/proc` 条目。
- **依赖清单**　`pip_locked` 要求精确锁定直接与间接依赖，使用 `名称==版本 --hash=sha256:完整哈希`，可用反斜杠续行并提供多个 wheel 哈希。`uv_export` 同时要求 `pyproject.toml`、`uv.lock` 和已导出的清单。构建或 CI 可用 `uv export --locked --no-dev --no-emit-project --format requirements.txt --output-file requirements.lock`，并自行确认锁与项目一致。`stdlib` 使用空清单。
- **离线包**　在匹配目标系统、架构和 Python 的环境用 `python -m pip download --only-binary=:all: --require-hashes --no-deps -r requirements.lock -d wheels` 下载后，将 `wheels/` 与源码、锁清单放在同一项目目录中。私有包也可这样交付。`pypi` 模式只使用公共 PyPI，缓存按平台与锁隔离，安装时再次检查哈希。
- **版本文件**　仅在 `shared/` 或业务独立目录写日志和持久化数据。直接改动 `app/` 或 `.venv/` 中的文件将导致版本复核不通过。每次切换、恢复都需真实的旧版环境。服务输出的版本号应与发布时填写的版本完全一致。

在配置中心还可以选用目标端已有的只读 wheel 目录。需要镜像源时，在系统设置填写单个 HTTPS 索引地址，不要写入凭据。在线模式只从登记的索引解析，最终安装从已下载的本地 wheel 目录完成。
