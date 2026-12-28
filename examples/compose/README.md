# 单服务接入样例

这里的仓库和摘要是占位符。不要对未替换占位符的样例执行部署。需要完全隔离的本地演练时，请从项目根目录运行下方集成脚本。该脚本仅依赖预先下载的两张官方 Python 镜像，创建一个独立测试项目和回环端口，最后清理它创建的容器与网络。

```sh
docker pull python:3.12-slim
docker pull python:3.13-slim
python tests/compose_smoke.py --api
```

## 已有项目

1. 运维确认目标使用 Docker Unix socket 和支持 `config --format json`、`config --hash` 及 `up --no-deps --no-build --pull never` 的 Compose 插件。管理员为目标显式启用 Docker。远程账号需要相应的 Docker 与文件操作权限。
2. 选定无状态、单副本且可独立重建的服务，例如 `shop/api`。将已验证的旧镜像精确仓库摘要登记到最后的 `compose.fastlog.yaml`。覆盖文件只允许服务名和不可变镜像引用。现有 worker、数据库、卷及其他配置留在原文件中。
3. 目标机上原有启动流程必须使用同一项目名、工作目录、文件顺序、环境文件及 profiles。若项目依赖 .env 插值请显式登记环境文件。在接管前由运维用同样参数建立当前运行基线，核实当时的旧镜像在本机可用，且目标容器确实是从这些声明启动的。
4. 确认已在部署目标安装运行依赖，不通过页面提交任意脚本或 Compose 文件。镜像标签需要目标机的 Buildx 插件能解析仓库摘要。离线环境直接填写本地存在的 `sha256:…`，配置版本接口时另填期望的业务版本。容器引擎当前支持 Linux 标准套接字，以及本机 macOS Docker Desktop 用户套接字。

## 只读检查命令

在自己的项目目录中，替换示例文件和项目名称后核对生效服务与配置指纹。若使用额外环境文件或 profiles，同步加到以下命令中。

```sh
docker compose --project-directory "$PWD" -p shop -f compose.yaml -f compose.fastlog.yaml config --services
docker compose --project-directory "$PWD" -p shop -f compose.yaml -f compose.fastlog.yaml config --hash api
```

本期发布会阻止目标挂载卷、现场构建、跨服务共享命名空间等无法限定影响范围的情况。退回只还原指定服务的镜像声明。项目其他服务的变更以及数据库和持久数据不参与回退。
