# FastLog OSS · 0.2.1 local preview

FastLog is a single-process web console for file logs, service checks and application releases. The interface is in Chinese. This public preview has no software license attached yet.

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


## Python and Compose

See [the phase two guide](PHASE2.md) for the isolated loopback demo. Run `python scripts/demo_python.py` in an environment with project dependencies on macOS or Linux. The printed credentials, services and directories are temporary.

Native Python releases use an existing service, an immutable source archive and a separate venv for each version. Prepare locked wheels before confirming a switch. The Compose adapter pins one existing service to an image digest in a registered final override. Other services stay in place. Switching may interrupt traffic. Neither operation can undo database writes or other persistent side effects.

The console reads schema 1 and 2. Review the first upgrade, keep a full independent backup, and only grant Docker access to trusted operators. Docker and journal output are administrator-only. The FastLog container itself still uses mounted logs and dedicated SSH targets for remote work.

## 0.2.1

New application forms start with publishing and manual control disabled. Environment checks operate only on the selected host and account. Locked dependency reports distinguish planned downloads, cache reuse and confirmed installs. The deployment policy lives in `config/health-policy.json`, separate from v1/v2 YAML. HTTP readiness and rollback use consecutive successful checks (default 3, two seconds apart). If configured, the version endpoint must match too. Resource estimates do not authorize deletion. Use the existing preview and confirmation workflow to reclaim eligible data.
