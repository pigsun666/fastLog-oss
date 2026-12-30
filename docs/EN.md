# FastLog OSS · 1.0.0 local acceptance build

FastLog is a single-process web console for file logs, service checks and application releases. The interface is in Chinese. This public preview has no software license attached yet.

For an isolated rehearsal, run `python scripts/demo_upgrade.py` after installing dependencies. The admin page under 配置中心 → 备份与恢复 → 整个控制台 shows read-only checks and commands. Stop the old console, then use the new environment to run `python -m fastlog doctor --home OLD` followed by `python -m fastlog upgrade --home OLD --backup BACKUP --to NEW`. Use absolute, separate paths with existing parents. Keep the original program and instance. Verify with `python -m fastlog verify BACKUP`. To recover, run `python -m fastlog restore BACKUP --to RESTORED`. Start only one copy using `FASTLOG_OSS_HOME` or the bundled Compose setting `FASTLOG_OSS_CONTAINER_HOME`. Recovery requires the same runtime platform. Back up application data, external credentials and service definitions separately. See the [platform guide](UPGRADE.md).

From a fresh checkout on Linux or macOS with Python 3.11 or 3.12, run the following commands.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --prefer-binary -r requirements.txt
.venv/bin/python -m fastlog init --sample
./scripts/start.sh
```

On Windows, use `py -3.12 -m venv .venv`, `.venv\Scripts\python.exe` and `scripts\start.bat`. Set a local admin passphrase when prompted. Visit [the local console](http://127.0.0.1:18088/). Search the synthetic log for `WARN`. Press Ctrl+C to stop the server.

- Native hosts can read local files and use SSH/SFTP to manage Linux targets. Windows uses registered services, including WinSW. Linux supports existing systemd units or a preconfigured update script with a separate incoming file. Static sites accept ZIP and TAR.GZ.
- Containers can read mounted logs. They cannot control host services or inspect host resources. Use a dedicated SSH target for remote Linux operations.
- Releases and manual service control start disabled. A release requires both global and application permission. Preview plans expire after ten minutes. A failed script or interrupted release needs manual inspection before new writes.
- Use a fresh directory for `FASTLOG_OSS_HOME`. The default is `~/.fastlog-oss`. Supply `FASTLOG_OSS_ADMIN_TOKEN` for unattended operation and optionally `FASTLOG_OSS_VIEWER_TOKEN` for read-only access. Use distinct secrets. Admins can manage file sources and executable scripts. Restrict access to trusted operators.
- Keep instance files, credentials and backups outside the checkout. Stop the instance and back up its entire state before changing versions.

See the [installation guide](INSTALL.md), [release rehearsal](TESTING.md) and [operations guide](OPERATIONS.md).


## Operational alerts

Administrators can opt in under 配置中心 → 告警与通知. The console uses scheduled checks and optional native CPU, memory and disk limits. By default three consecutive failures open one incident and two consecutive successes resolve it. Acknowledgement leaves the incident open. Maintenance mute pauses automatic delivery for one hour while local records continue. Alerts never trigger a release or restart.

Run `python scripts/demo_alerts.py` for a disposable loopback drill with a simulated inbox. Real email (implicit TLS) and HTTPS Webhook delivery require [server environment variables](OPERATIONS.md#通知渠道) and separate switches. Manual tests send even when automatic delivery is off. Failed deliveries require explicit retries. Rules and recent records live in `data/alerts.json`, outside configuration backups.

## Rolling out to multiple targets

Register each deployment as its own application. Under **发布控制台**, choose the first application and click **分批更新**. Select 2–12 targets in the same environment using the same deployment method. Sites and service-managed JARs reuse the first application's package. Each Python or Compose target needs its own matching prepared release.

Approve the first target, verify the result, then preview and approve each subsequent group of 1–5 targets. Updates run one at a time. A failure stops further targets. Use **分批记录** to return to the rollout, stop after the current target or preview recovery for a single target. Completed targets stay on their updated versions until individually restored. Traffic routing and shared data are outside the rollout.

For an isolated three-site exercise on a native host, run `python scripts/demo_batches.py` and open both local addresses printed in the terminal. The second page reads each deployed homepage every four seconds.

## Backups and recovery

Administrators can open **配置中心 → 备份与恢复**. The first tab saves the active console settings and registrations inside the instance. Preview changes and type `恢复配置` to restore a compatible snapshot. FastLog saves the current configuration first. Passwords, key contents, drafts, adoption records, health policy files, tasks and business data require separate backups.

The second tab covers static sites on native hosts and JARs managed by Windows services or Linux systemd, including remote Linux targets. Manual copies leave the application running. Restoring a site replaces its full directory, including uploads. Existing contents are saved as a separate backup. Use the original registration to rebuild a missing site. Python and Compose retain their own version rollback flow.

Keep off-host backups separately. By default you can review removal of backups older than seven days while retaining at least two verified copies per target. Cleanup is explicit and separate from package cleanup.

## Inspect Caddy routes

As an administrator, open **配置中心 → 服务器与账号 → 查看 Caddy 域名** and select **看示例** for a fictional example. Select a sanitized [Caddyfile](../examples/caddy/Caddyfile) or [Caddy JSON](../examples/caddy/caddy.json) copy to send it to your FastLog console for one inspection. Alternatively, specify one regular file by absolute path on a supported host. Both options accept up to 256 KiB of UTF-8 text and 256 route entries.

The view lists hosts, paths, upstreams, static directories and possible app matches on the selected server. Check the matches manually, especially for shared ports and Compose service names. FastLog does not follow imports, resolve variables, probe sites, call the Caddy API, save a copy or modify services. The file may differ from the live configuration.

## Manual GitHub imports

In the release console, choose a public GitHub repository, branch, tag or full commit ID for a Python app or a prebuilt static site. Review the pinned commit and optionally select a subdirectory. The server downloads the entire archive before selecting files. Both download and package size are limited to the smaller of 128 MiB and the configured package limit. Selected files can expand to 512 MiB. No credentials, builds, webhooks or automatic releases are involved.

The pending package still needs preview and confirmation. Enter the actual Python application version when a version endpoint is configured. The release history retains the repository, selected path and commit. Java and Compose continue to use JARs and images.

## Python and Compose

See [the phase two guide](PHASE2.md) for the isolated loopback demo. Run `python scripts/demo_python.py` in an environment with project dependencies on macOS or Linux. The printed credentials, services and directories are temporary.

Native Python releases use an existing service, an immutable source archive and a separate venv for each version. Prepare locked wheels before confirming a switch. The Compose adapter pins one existing service to an image digest in a registered final override. Other services stay in place. Switching may interrupt traffic. Neither operation can undo database writes or other persistent side effects.

The console reads schemas 1, 2 and 3. Review the first upgrade, keep a full independent backup, and only grant Docker access to trusted operators. Docker and journal output are administrator-only. The FastLog container itself still uses mounted logs and dedicated SSH targets for remote work.

## 0.4.1 · Existing projects

Use Servers → Find existing projects to inspect an approved folder and its immediate children. Optional systemd hints match the working directory of loaded system and user services. Python framework hints alone never authorize a takeover. The application name opens an overview with recorded and observed versions, history, logs and monitors. Permissions require explicit review and remain in effect until revoked.

Compose project details show dependencies, mounts, images and individual container logs. Only verified single-service replacements are supported. Restoring an image leaves business data unchanged. See [Linux validation](LINUX_VALIDATION.md) for the separate logout and reboot checks.

## 0.3.2 · Guided setup

Open 配置中心 → 快速开始. Choose 部署应用 to set up a new or existing deployment. Directory discovery covers Python and Compose. Java and static sites use explicit file or directory checks. Saving settings leaves publishing and continuous monitoring off by default. Release verification runs independently.

Use 接入日志 for a file log, 添加监控 for a public website, an HTTP service or a TCP port, and 添加服务器 for a Linux SSH connection. Each works without creating an application. A URL check supports HTTP on port 80 and HTTPS on port 443, with no redirects or credentials. A TCP check only confirms connectivity. Link a monitor or log to an application later under 我的应用. See the [Chinese step-by-step guide](../static/guide.html). Back up the entire instance before upgrading. Older versions cannot read the new `monitors` list.

## 0.3.0 · Existing applications

Use `sh Demo-Adoption.command` on macOS or Linux with a local Docker engine. Choose the Python orders service or a Compose API with a separate worker. Read the [local walkthrough](ADOPTION.md) for image prerequisites. The disposable console prints a loopback URL, a temporary admin passphrase and version details. Exit with Ctrl+C after all jobs finish.

Discover a project under an approved directory, review the findings, run an isolated trial, prepare the original version and review adoption separately. Only verified single-instance, stateless HTTP services qualify. Trials run with no external network or business mounts and are removed after verification. The first adoption backs up the current configuration before enabling schema 3. Grant publishing separately, prepare and switch a release, then roll back to the original baseline before returning control. Quick handback is available for seven days. Detaching keeps the running entry point and files. Neither workflow restores application data. Review unresolved jobs against the actual service before taking further action.

## 0.2.1

New application forms start with publishing and manual control disabled. Environment checks operate only on the selected host and account. Locked dependency reports distinguish planned downloads, cache reuse and confirmed installs. The deployment policy lives in `config/health-policy.json`, separate from v1/v2 YAML. HTTP readiness and rollback use consecutive successful checks (default 3, two seconds apart). If configured, the version endpoint must match too. Resource estimates do not authorize deletion. Use the existing preview and confirmation workflow to reclaim eligible data.
