# FastLog OSS v0.8.0 本地验收记录

从 v0.7.0 的 `64abd33` 开始。在独立副本中先回归 105 项测试及备份页面，再验证[多台服务器与分批更新](QUICK_START.md#分批更新)。使用临时目录、仅本机可访问的服务和隔离测试项目，没有连接云主机、已有业务或生产工程。

| 检查 | 结果 |
| --- | --- |
| macOS 全量回归 | Python 3.12 共 458 项通过，含 43 项新增分批测试。已有的 TestClient/httpx 弃用提醒 1 条 |
| Linux 专项 | 本机 Linux 容器 131 项通过，64 项原生主机测试跳过，已经在 macOS 全量测试中执行。普通用户、只读根目录、临时文件、离线依赖，无外网或主机目录挂载。与全量回归有重叠 |
| 发布顺序与保护 | 4 个目标按 1、2、1 逐批确认。覆盖重复请求、过期候选、生产确认、应用授权、任务冲突、文件或版本变化、上批失去响应、主动结束、自动恢复失败保护和重启不补发 |
| 三个静态网站 | 只更新主站，核对 1.1.0、1.0.0、1.0.0。确认下一批后全为 1.1.0。单独恢复东区后只有东区回到 1.0.0。文件与 HTTP 实际响应一致 |
| Python | 两个真实的本机订单 API 各自准备同一源码包。先更新一个，核对 1.5.0 和 1.4.2。都更新后只退回第一个，核对 1.4.2 和 1.5.0。单机坏版本也能自动恢复 |
| Docker Compose | 两个真实的本机 Compose 项目各有 api 和 worker。两次确认后 API 依次从 3.12 切到 3.13，只退回第一个后为 3.12 和 3.13。两侧 worker 的容器 ID 和启动时间都没变。镜像来自本机缓存 |
| SSH 与服务 | 本机模拟 SSH 目标完成真实文件传输、网站备份和 JAR 服务状态复核。另用模拟的三个 Linux 目标核对 Python 源码子目录、Compose 镜像身份和候选有效性 |
| Chromium | 分批勾选、取消、输错生产 ID、刷新后继续、查看历史和单独恢复。宽度 320、390、780、960 和 1360 像素均通过。九组浏览器回归涵盖配置中心、单机发布、备份、GitHub、Caddy、监控、诊断与 Python |

运行 `python -m pytest -q tests/test_batches.py tests/test_batch_stages.py` 和 `python tests/batches_browser.py` 可复测。浏览器脚本需要 Playwright 和 Chromium。手动测试运行 `python scripts/demo_batches.py`，详见[三个站点分批更新](TESTING.md#三个站点分批更新)。

未在多台真实服务器、Windows 服务或 Linux systemd 上实机切换。分批更新只安排应用的更新顺序，不处理负载均衡、连接排空、共享目录或数据库变更。

---

# FastLog OSS v0.7.0 本地验收记录

基线为 v0.6.0 的 `09e62f3`。先复查 106 项相关测试及 Caddy 页面，再在独立副本中开发[备份与恢复](QUICK_START.md#备份与恢复)。全部演练使用临时配置、合成站点或模拟服务，没有连接云主机、接入已有业务或操作生产工程。

| 检查 | 结果 |
| --- | --- |
| 全量回归 | macOS、Python 3.12 共 415 项通过，比上一版增加 52 项。TestClient 有 1 条 httpx 弃用提醒 |
| Linux 专项 | 本机 Python 3.12 容器内 113 项通过，37 项需要原生主机环境的用例跳过，已在 macOS 全量回归中覆盖。容器使用普通用户、只读根目录、临时目录、离线依赖，无外网和宿主目录挂载。数量与全量回归重叠 |
| 控制台配置 | 备份、差异预览、取消、输入确认、恢复前留副本、旧确认单失效、文件异常及保存失败处理 |
| 应用文件 | 手动备份、发布前备份、整站替换、恢复后撤回、原目录缺失时重建、内容变动阻止执行、检查失败切回。JAR 切换用模拟服务验证 |
| 整理备份 | 有效副本数量、保留期限、任务引用、校验失败、链接、路径重叠和挂载目录。用本机模拟 SSH 目标验证远端操作 |
| Chromium | 备份页面在 320、390、780、960、1360 像素宽度下检查。回归配置中心、Caddy、GitHub、监控、诊断及发布流程。Python 订单示例能手动回退，错误版本也可自动恢复到 1.4.2 |

专项复验可运行 `python -m pytest -q tests/test_*backups.py tests/test_backup_retention.py tests/test_engine_ssh.py` 和 `python tests/backups_browser.py`。浏览器测试需要 Playwright 和 Chromium。手动操作见[本地演练](TESTING.md)。未在实际 Windows 服务、Linux systemd 或远程业务主机上执行切换。备份与原文件同机，数据库、外部存储及整机灾备需另行安排。

---

# FastLog OSS v0.6.0 本地验收记录

从 `401e08c` 开始，在独立副本开发和验证[只读查看 Caddy 域名](QUICK_START.md#查看-caddy-域名)。使用虚构的站点、临时配置文件和本机测试服务。未接入云服务器、现有站点或生产工程。未读取实际 Caddy 配置或重载代理。

| 检查 | 结果 |
| --- | --- |
| 全量测试 | macOS、Python 3.12 共 363 项通过，含 23 项新增测试。TestClient 仍报告 1 条 httpx 弃用提醒 |
| Linux 专项 | 本机 Linux 容器 54 项通过。普通用户、只读根目录、无外网和主机挂载。与全量测试有重叠 |
| 官方格式对照 | 使用隔离的 `caddy:2-alpine` 运行 `caddy adapt`，只转换测试包里的示例。Caddyfile 和生成的 JSON 按域名、路径、类型和目标比对，7 条全部一致。包括独立规则中设置的静态目录 |
| 文件读取 | 使用临时文件和本机 SFTP 测试连接，核对账号、目录、链接、断开、编码、大小、配置变更及只读账户限制。引用文件保持未读取，未改变项目接入授权 |
| 应用对照 | 多个应用共用端口、其他主机、未启用验证的默认端口、独立监控、网页目录、Compose 服务名、IPv6 和无匹配情况 |
| Chromium | 320、390、780、960 和 1360 像素宽度操作检查。示例、服务器文件、选择副本、搜索、切换来源和过期结果均通过。另回归快速开始、GitHub 发布和监控入口 |

运行 `python -m pytest -q tests/test_caddy*.py tests/test_discovery.py` 和 `python tests/caddy_browser.py` 可复验本轮功能。浏览器检查需要 Playwright 和 Chromium。未验证云主机实际权限、真实域名连通性、运行中规则和证书状态。识别结果只供人工核对。

---

# FastLog OSS v0.5.0 本地验收记录

本轮从 `e042429` 开始，在独立工作副本复查 v0.4.1，修复后再开发 GitHub 手动发布。实际业务站点、生产工程及云服务器均未接入。运行说明见[从 GitHub 选择版本](QUICK_START.md#从-github-选择版本)。

| 检查 | 结果 |
| --- | --- |
| v0.4.1 回归 | 原有 319 项通过。补测修复了从监控和日志返回应用详情、按原条件返回查找结果、授权后重载旧包、同位置挂载来源或读写权限变化被合并的问题 |
| v0.5.0 自动化 | macOS、Python 3.12 全量 340 项通过。Ruff、JavaScript 模块语法和 Git 空白检查通过。TestClient 报告 1 条 httpx 弃用提醒 |
| Linux 专项 | 本机 Linux 容器，Python 3.12、普通用户、只读根目录、无外网和主机挂载。98 项通过，15 项需要原生主机的站点用例在容器内跳过，已在 macOS 覆盖。两套用例有重叠 |
| 真实 GitHub 读取 | 使用公开的 `pigsun666/fastLog-oss`，读取分支列表，核对 `main` 当时指向的 `7ae55a9a0c5e`，下载后只打包 `static`。临时站点预览成功，未创建目标目录和发布任务，未运行下载的代码 |
| GitHub 离线测试 | 模拟分支移动、分支与标签同名、指定提交、会话过期或切换、只读权限、下载期间改配置、损坏及超限、目录范围、旧包重发、Python 准备后重启和回退版本来源 |
| Chromium | 临时实例，GitHub 响应来自测试进程。核对分支与标签、手填提交、取消、关闭窗口后完成第二次导入且不改原选择、静态网页确认后落盘、刷新后查看来源。390 与 1280 像素宽检查弹窗和页面无横向溢出 |
| Python | 本机订单示例以测试仓库导入 1.5.0，准备时仍为 1.4.2，单独确认后切换，再退回 1.4.2。上传本地 1.5.1 故障包后自动恢复。另跑已有项目识别、试运行、接管、发布、回退及交还 |
| Docker Compose | 真实临时 Compose 项目，单服务切换、回退、持续 503 后恢复并返回 200。浏览器验证接管和交还，原声明恢复，旁路 worker 保持原样 |

GitHub 回归入口为 `tests/test_github.py`、`tests/github_browser.py`、`tests/python_browser.py`。运行浏览器脚本需要 Playwright 和 Chromium。测试仓库只在独立测试进程内提供，正式控制台只访问公开 GitHub。未验证私有仓库、真实 Linux 主机断开 SSH 后常驻及重启、实际 WinSW 或云端流水线。未复现早期并发高负荷下 Compose 恢复的偶发失败，本次通过不代表查明其原因。

---

# FastLog OSS v0.4.1 本地验收记录

本次基于 `7ae55a9`，按 v0.3.3、v0.4.0、v0.4.1 三个阶段开发，合并为一个测试包。使用 macOS 上的临时实例、随机回环端口、隔离的 Linux 测试容器和随机命名的 Compose 项目。未接入生产版本、云服务器或已有业务站点。

| 范围 | 结果 |
| --- | --- |
| 综合检查 | macOS、Python 3.12 全量 319 项通过。Ruff 与前端模块语法检查通过。FastAPI 测试客户端仍报告一条 httpx 弃用提醒 |
| v0.3.3 接入和应用详情 | Chromium 实测授权范围、未勾选时拒绝、取消不生效、逐项确认、实测版本、关联日志和独立监控、发布记录和从详情预览退回。演练期间独立启停保持关闭 |
| Python 订单 API | 使用临时进程、独立虚拟环境与本机试验镜像。接管 1.4.2，准备新版时原服务保持 1.4.2，发布后 1.5.0，回退后 1.4.2，再交还原启动方式。另测故障版本自动恢复 |
| v0.4.0 项目查找 | 测试 4 种项目、脚本提示、同目录多类型、目录切换取消与确认、范围与读取上限、链接、权限不足、敏感内容和过期授权。通过本机 Paramiko SFTP 协议测试，systemd 同目录关联用受控响应 |
| Linux 专项 | 禁用外网、无主机挂载、普通用户、只读根文件系统的 Python 3.12 容器中，发现、日志、启动、接管及 Compose 相关的 116 项测试通过。与 macOS 有重叠，不累加。新增过期结果提示后又在 macOS 全量复验 |
| v0.4.1 Compose 浏览器 | 真实 Docker Desktop 项目。服务清单、分别读取 API 和 worker 日志、接入前后查看影响、准备、切换 3.12 → 3.13、退回 3.12、交还后原声明恢复，worker 未重启。多副本日志选择和跨服务拒绝使用模拟容器数据 |
| 真实 Compose 恢复 | 连续两次运行 `tests/compose_smoke.py --api`，持续 503 后旧镜像均恢复，接口重新返回 200。另跑 `tests/adopt_compose_smoke.py` 核对登记模式、失败恢复、worker、SQLite 及示例订单。此前高负荷并发测试中偶发失败的单一原因仍未确定 |
| 兼容检查 | 旧版站点首次发布、配置历史、Python 发布与自动恢复、诊断页、日志和独立监控浏览器回归通过。检查应用详情和查找页在 390 与 1360 像素下无页面横向溢出 |

复验入口为 `tests/quick_browser.py`、`tests/adoption_browser.py`、`tests/compose_browser.py` 和 `tests/adoption_compose_browser.py`。需 Playwright、Chromium 和[演练依赖](ADOPTION.md)。浏览器与 Docker 脚本独立于 pytest，使用临时配置，执行结束自动清理演练项目。

本轮没有对真实 Linux 主机断开 SSH、退出登录或重启，没有启动实际 Windows WinSW、Java 业务，也没有运行 GitHub 托管任务。Linux 专机验证步骤和判断标准见 [Linux 服务验收](LINUX_VALIDATION.md)。未验证的启动器和数据边界保留只读识别能力。

---

# FastLog OSS v0.3.2 本地验收记录

基于 v0.3.1 的 `dfad9f6`。本轮使用 macOS、Python 3.12、Chromium、本机临时实例和隔离的 Docker 示例。未连接云服务器，未操作生产工程或现有站点。

| 验证范围 | 结果 |
| --- | --- |
| 自动测试 | 271 项通过。Ruff 检查通过。FastAPI 测试客户端报告一条关于 httpx 的弃用警告 |
| 快速开始 | 四个入口可直接使用。只有部署选择新项目或已有项目及项目类型，已有项目可选目录识别 |
| 界面布局 | 配置首页、部署选择、目录识别、日志、两种监控表单、监控设置、服务器和新建 Python 共 9 个页面在 320、390、780、960、1380 像素宽均未发生页面横向溢出 |
| 独立监控 | 真实回环 HTTP 和 TCP 测试。模拟公网网址访问、SSH 连接。验证无应用时保存、编辑、暂停、删除、关联与解除，旧网址保留原 ID 并从部署列表排除 |
| 日志 | 实际文件试读、保存、查看和关联。关联不会写入发布权限，有同一应用的未完成草稿时拒绝覆盖 |
| 新项目 | 站点首次发布真实 ZIP。Python 验证升级、故障恢复和回退。Compose 验证发现、单服务发布、输出及回退 |
| 已有项目 | Java 仅核对临时 JAR 与脚本设置，静态网页核对首页且保存不改文件。Python 1.4.2 → 1.5.0 → 1.4.2，Compose 3.12 → 3.13 → 3.12。均完成试跑、接管、发布、回退和撤销，接管不自动添加监控，Compose 的后台任务未改变 |

浏览器验收脚本位于 `tests/`，包括 `quick_browser.py`、`monitor_browser.py`、`browser_flow.py`、`diagnostics_browser.py`、`python_browser.py`、`compose_browser.py`、`adoption_browser.py`、`adoption_compose_browser.py`。需单独安装 Playwright 和 Chromium。试跑及 Compose 还需本机 Docker 和[演练镜像](ADOPTION.md)。本轮没有运行 Windows WinSW 或真实 Java 服务，没有连接真实 SSH 主机和公网网站。

# FastLog OSS v0.3.1 本地验收记录

基于 0.3.0 的 `9f657d7`，使用独立临时实例、回环地址和专用演练项目。没有接入已有站点。第一次测试请从[快捷接入说明](QUICK_START.md)开始。

| 范围 | 验收结果 |
| --- | --- |
| macOS、Python 3.12 | 253 项通过。Ruff 检查通过。FastAPI 测试客户端提示 httpx 兼容性弃用警告 |
| 快捷接入 | 本机 HTTP 服务实测状态与版本，日志文件试读、保存、跳转，静态首页与 JAR 脚本设置检查，返回换路径后不沿用发布授权 |
| 网址检查 | 本机模拟公开域名解析和响应，覆盖无效地址、变更地址、重定向、证书失败、状态保存和编辑。未访问真实公网网站 |
| 目录识别 | 先确认查看范围，只查文件。混合目录需要选择启动方式，保存草稿前无接入记录。Compose 按项目目录列出真实的接口和后台任务，只选一个端口 |
| 接入指引 | Java、静态网页、Python、Compose 章节，关键词搜索，在新标签中查阅后原表单保留。浏览器覆盖 390 和 1280 像素宽度 |
| 旧版功能回归 | 文件日志、首次建站和站点发布、主机诊断、检查策略、Python 正常发布及故障恢复、Compose 发布和回退 |
| 已有项目全流程 | Python 1.4.2 → 1.5.0 → 1.4.2，Compose 3.12 → 3.13 → 3.12。经浏览器完成识别、观察、试跑、准备、接管、发布、退回和交还，后台任务保持原样 |

本次没有在 Windows 主机运行 WinSW，没有对真实服务器执行服务切换。Java 快捷入口使用临时 JAR 和脚本验证读取与保存，未运行真实 Java 业务。完整测试需要本机 Playwright、Chromium、Docker Desktop、Compose 及演练镜像。浏览器脚本在 tests 目录下，分别为 quick_browser.py、browser_flow.py、diagnostics_browser.py、python_browser.py、compose_browser.py、adoption_browser.py 和 adoption_compose_browser.py。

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
