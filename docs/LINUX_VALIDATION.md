# Linux 服务常驻、重启和日志验证

以下检查分为三层。模拟测试可在开发机上跑。临时服务仅在 GitHub 托管的 Ubuntu 运行器上创建。断开 SSH 和整机重启需要独立的 Linux 测试机，最后两项必须单独记录实际结果。

## 开发机可跑的测试

安装开发依赖后，在项目根目录运行。

```sh
python -m pytest -q tests/test_linux_lifecycle.py tests/test_adopt_python.py tests/test_native.py tests/test_policy.py
```

`test_linux_lifecycle.py` 使用临时文件和模拟的服务管理器，覆盖以下情况。

- 运行中的用户服务即使没设开机自启，也要确认退出登录后仍能常驻。常驻状态不明时，保留识别结果并阻止接管。FastLog 不更改登录策略。
- 用户账号、用户总线、单元文件或主进程信息不符时，停止操作。用户服务不会换成系统服务或改用管理员权限。
- 启动脚本可能先于 Python 进程出现。只在系统服务启动之后短暂重查进程身份，最多等待约 8 秒，不重复发起启动。
- 日志读取失败和日志时间范围内没有记录是两种情况。只显示可读的服务输出，不把系统权限提示作为正常日志。
- 使用模拟的启动记录验证同一进程、不同主机、服务重启、系统重启和自启设置变化的判断。

## GitHub 托管的临时检查

推送到 `main` 时，`verify.yml` 在托管 Ubuntu 24.04、Python 3.12 上执行 `tests/linux_systemd_ci.py --ci`。脚本仅创建随机命名、设置自动回收和 120 秒运行上限的临时订单服务。服务使用普通账号，端口只在回环地址上开放。检查就绪响应、业务版本、主进程与当前版本目录、两次读取的运行记录及启动日志，最后停止这次创建的服务。

如果运行器没有已开启的用户总线，用户服务分项会给出警告并跳过。如果运行账号无权读取日志，日志分项也会给出警告。请核对工作流日志中的警告，跳过的分项仍需单独验证。脚本不会开通常驻或设置开机自启，也不会重启运行器。

## 独立测试机上的只读检查

准备一台可中断、没有真实站点的 Linux 测试机，使用运行订单示例的普通账号，进入安装好依赖的项目目录。服务应由维护者事先配置好。以下命令假设系统服务名是 `orders.service`。如果是用户服务，三次命令都把 `--scope system` 换成 `--scope user`，并换一个新的记录文件。

1. 服务正常运行时，保存一次记录，同时核实最近一小时能读到该服务的日志。

   ```sh
   python tests/linux_systemd_probe.py --scope system --unit orders.service --check-log --record "$HOME/orders-system-before.json"
   ```

2. 退出该账号所有 SSH 会话，等到登录会话清理完成后，重新登录。重新进入项目目录并使用同一个 Python 环境。

   ```sh
   python tests/linux_systemd_probe.py --scope system --unit orders.service --after-disconnect "$HOME/orders-system-before.json"
   ```

   服务仍在运行，主机启动记录、服务启动记录和主进程号都与断开前一致，才算通过。再次访问示例自己的 `/ready` 和 `/version` 确认程序仍可用。

3. 仅在允许重启的专用测试机上，由维护者安排重启。不要手动启动服务，重新登录后执行以下命令。

   ```sh
   python tests/linux_systemd_probe.py --scope system --unit orders.service --after-reboot "$HOME/orders-system-before.json" --check-log
   ```

   需要永久自启，用户服务还需要允许退出常驻。服务管理器必须报告正在运行，主机和服务启动记录都应变化。再次核对示例的就绪和版本地址。对原来没有自启的服务，接管后仍应保持不自启，不要把这类服务按自动启动验收。

只读检查不会主动断开会话、重启、启动服务、提权、修改自启或修改日志权限。只有 `--record` 会独占创建一份仅当前账号可读写的记录，已有文件不会被覆盖。其中保存目标和启动记录摘要、服务启动标识、主进程号及自启和常驻状态，不含日志正文或命令行。对比能证明前后状态，不能证明期间没有人工干预。请在测试记录中写明服务类型、测试机、操作时间、重连与重启结果、日志可读性和实际返回版本。
