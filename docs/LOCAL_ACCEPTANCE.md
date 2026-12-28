# FastLog OSS v0.2.1 和 v0.3.0 本地验收记录

本轮以本地 v0.2.0 的 `b7301b4` 为基线，先验证 v0.2.1 再集成 v0.3.0。全部使用临时控制台、独立示例、回环地址和随机命名的 Docker 项目。未连接云端，未接入现有站点。操作步骤见[本机接入测试指南](ADOPTION.md)。

## 测试结果

| 环境与范围 | 验证结果 |
| --- | --- |
| v0.2.1 · macOS、Python 3.12 | 补齐 Compose 5.x 环境检测后，从 `1deb56b` 生成的压缩包解压复验，163 项通过 |
| v0.3.0 · macOS、Python 3.12 | 207 项通过。包括旧 YAML、默认权限、依赖、就绪、接管、发布中断、权限撤销与恢复验证 |
| Linux · python:3.12-slim | Docker 非 root、无外网、只读根文件系统，190 项通过，14 项依赖原生主机的旧发布场景按设计跳过。补测 `test_adoptions.py` 的 15 项全部通过，包含另加的 3 个场景。跳过的用例在 macOS 原生环境运行 |
| Chromium | 旧站点发布、Python 与 Compose 普通发布、主机检测和健康策略回归。两种接入向导都走通草稿刷新、识别、仅观察、试运行时刷新、同版接管、单独授权、准备、生产确认、切换、回退与撤销。测试接入页 390 和 1380 像素宽度 |
| Python 实际进程 | 两组脚本、独立虚拟环境与端口，1.4.2 同版接管 → 1.5.0 → 1.4.2 → 交还原入口。另测模拟验收失败后恢复一次，旧进程已恢复但链接清理中断时按证据核实，无重复启动 |
| Docker Desktop 与 Compose | 既有标签首次固定原摘要、合规声明仅登记两条路径。3.12 → 3.13 → 按受管文件链单服务重建 → 退回 3.12 → 交还。核查指定镜像、真实 HTTP、旁路 worker 和 SQLite 容器 ID、启动时间及两条合成订单内容 |
| 故障与中断 | 实测持续 HTTP 503 后旧镜像恢复，注入接管验收失败并验证单次恢复。模拟配置落盘失败、服务已切换但结果写入中断、控制台重启、授权失效、停止试验、运行身份变化、重复确认和过期。无法辨认目标时保持冻结 |
| 接入权限 | 无全局 Docker 权限禁止 Compose 探测，试跑与接管独立授权。慢识别期间其他请求能刷新状态，变更权限后旧识别结果不会生效 |
| 交付检查 | Ruff、JavaScript 语法、Git 空白检查。两种临时演练均核对启动、登录、原服务版本、预填和 Ctrl+C 清理 |

各套测试有重叠，不累加为单一总数。FastAPI 的 TestClient 与 httpx 产生一条依赖弃用警告。Compose 在多个重型测试并行时曾有一次 503 恢复场景未通过，未确认单一原因。后续两次单独运行 `tests/compose_smoke.py --api` 均验证恢复后旧版本实际返回 HTTP 200。建议串行运行 Docker 集成脚本。

## 复测方式与边界

在独立的 macOS 或 Linux 测试目录安装 `requirements-dev.txt`，浏览器用例另需 Playwright 及 Chromium。Docker 脚本要求本机已有 `python:3.12-slim` 和 `python:3.13-slim` 的同平台镜像及缓存摘要。先用 Python 3.12 的虚拟环境执行以下命令。

```sh
python -m ruff check .
python -m pytest -q
python tests/compose_smoke.py --api
python tests/adopt_python_smoke.py
python tests/adopt_compose_smoke.py
python tests/adoption_smoke.py
python tests/adoption_browser.py
python tests/adoption_compose_browser.py
```

本轮没有在原生 systemd 主机上验证用户退出、重启、journald 或系统单元权限。单元归属、常驻与启动策略使用受控测试。没有重新进行 Windows WinSW、远程 SSH 业务切换、私有仓库、跨网络故障或云上站点验收。CI 配置已更新，本地测试不代表 GitHub Actions 已运行。隔离试验只验证空数据启动和健康情况，不会复制真实数据库或执行数据库回退。

---

# FastLog OSS v0.2.0 本地验收记录

本轮以 v0.1.0 开源工程的 `e937854` 为基线。测试使用临时实例、回环地址、临时 SSH 服务和独立的 Compose 测试项目。没有使用 Google Cloud、生产 FastLog、生产制品或生产配置。

## 已验证

| 项目 | 结果 |
| --- | --- |
| macOS x86_64 · Python 3.12 | 138 项通过。最后将接口测试中的模拟 Linux 路径改成平台临时路径，在交付目录复验 7 项通过 |
| Linux · Python 3.12 slim · 非 root · 无外网 | 124 项通过，14 项旧版本机发布用例按设计跳过。这些用例已在 macOS 原生环境运行 |
| 本地真实 OpenSSH / SFTP | Linux 脚本服务上传、独立虚拟环境、切换、故障恢复、主动退回与服务启停 |
| 真实 Python 浏览器流程 | 首次 v2 升级、配置生效、上传、候选跨页面恢复、正式发布、人工退回、持续 503 后恢复。确认服务实际运行版本 |
| 依赖管理 | 真实离线 wheel 安装、目标已有 wheel 目录、哈希错误、缺件、锁清单解析、已安装清单对比、篡改或漂移拦截。在线索引配置与凭据限制已验证 |
| Docker Desktop · 引擎 29.2.1 · Compose 5.1.0 | 真实 API 与 Chromium 操作已登记项目。Python 3.12 → 3.13 → 3.12，业务 HTTP 复验，独立修改其他声明后退回 API，旁路 Worker 容器 ID 和启动时间不变 |
| 失败与恢复 | 实际 HTTP 503 回退，错误生产 ID 拦截，重复请求、确认会话变化、候选放弃与旧计划失效、进程中断及人工核实的受控测试 |
| 日志与历史 | 文件日志浏览器回归、容器输出读取与搜索、独立容器启停和重启、任务历史与清理保护 |
| 旧版兼容 | 静态站点浏览器发布，已有引擎、角色、文件日志、配置草稿、版本迁移与备份回归 |
| 交付检查 | Ruff 和 JavaScript 语法检查通过。演练启动器已在交付目录验证控制台启动、订单 API 及退出清理 |

两套 pytest 结果分别统计，同一业务用例可能在两个平台各跑一次。FastAPI 的 TestClient 与 httpx 组合产生一条依赖弃用警告，未导致失败。

## 边界与后续测试

- 本轮未接入真实 systemd 作为 PID 1 的主机。systemd 单元和进程身份使用受控测试，journald 仍需在真实服务上验证。Windows WinSW 没有在这一轮重新进行实机演练。
- Compose 实测使用本机预先拉取的两张官方镜像。远端 Docker 主机、私有镜像库标签解析、实际在线依赖镜像源和跨网络中断仍需结合目标环境验证。
- 下一次云端验收先用独立目录、测试服务名与端口，确认只读日志、HTTP 可达、旧版本基线和恢复条件。再安排一次成功发布、一次 503 故障恢复和一次主动退回。避免一开始接管实际业务。
- 这份交付为本地测试版。使用 [二期验收指南](PHASE2.md) 和 [Python 演练入口](../Demo-Python.command) 开始测试。
