# 从源码运行 OneBot Fleet

只使用 Orca 侧栏的用户可以直接阅读[安装教程](install-orca.md)。下列步骤用于开发、搭建独立网关或暂存宿主插件。

## 准备开发环境

需要 Python 3.12–3.14。使用 Git 克隆仓库并进入根目录。若已安装 uv，可以直接使用仓库中的锁文件。

```sh
git clone https://github.com/abworks-dev/onebot-fleet.git
cd onebot-fleet
uv sync --frozen --extra dev
uv run --frozen python -m onebot_fleet.cli --help
```

也可在独立虚拟环境中运行 `python -m pip install -e ".[dev]"`。下面的 `python` 均指该虚拟环境的解释器。在源码根目录使用 `uv run --frozen python` 可达到相同目的。

## 独立网关

Windows 使用 [examples](../examples/) 中的 JSON。Linux 和 macOS 使用 [examples/posix](../examples/posix/) 中的对应文件。两组示例共用同一套环境变量清单和授权规则。请先把占位路径换成目标机器上的绝对路径。Orca 桌面插件的自动安装器只支持 Windows x64。

已有 OneBot 11 正向 WebSocket 服务时，从[配置示例](../examples/gateway-v08.json)开始。把配置放到仓库之外。账号和各个应用使用不同的授权引用，只把对应的值注入需要的进程。校验路径、端口和规则后再启动。

```sh
onebot-fleet-gateway validate --config /absolute/path/to/gateway.json
onebot-fleet-gateway serve --config /absolute/path/to/gateway.json
```

请替换示例路径。网关保持运行时，可以选择 [Orca Bot](orca-bot.md) 或 [Alma](alma.md) 作为对应应用的订阅端。不要再启动负责同一组 OneBot 连接的嵌入式入口。授权、事件格式、回执和回退见[网关文档](gateway.md)。

## AstrBot

在仓库根目录执行以下命令，目标目录必须尚不存在。

```sh
python -m onebot_fleet.cli stage-astrbot --destination ./dist/astrbot_plugin_onebot_fleet
```

把生成的完整目录安装到 AstrBot 的插件目录，再按[原生平台配置](../astrbot_plugin_onebot_fleet/README.md)配置。直接复制源码模板会缺少运行时模块。启用私聊范围时必须显式提供允许的用户和物理账号。

## Alma

```sh
python -m onebot_fleet.cli stage-alma --destination ./dist/alma_plugin_onebot_fleet
```

按 [Alma 文档](alma.md)配置回环中继和通道。暂存命令只生成文件，不注册通道，不连接 QQ。真实客户端兼容性仍需核验。

## Hermes

在独立的 Hermes profile 中安装。先准备新 profile，例如 `hermes profile create onebot-fleet-test --no-alias`。在源码仓库根目录暂存插件，参数填入该 profile 的实际绝对路径。

```sh
python -m hermes_onebot_fleet.cli stage-plugin --hermes-home /absolute/path/to/profile
```

使用 Hermes 自己的插件管理器完成安装，参考 [配置示例](../examples/config.yaml)、[环境变量](variables.md)和[权限边界](permissions.md)。不要将开发依赖安装到 Hermes 管理的 Python 环境中。

## 测试与发行

```sh
python -m ruff check src tests tools plugin orca_plugin_onebot_fleet/runtime
python -m ruff format --check src tests tools plugin orca_plugin_onebot_fleet/runtime
python -m pytest -q
python tools/orca_installer/build.py --check
```

修改内嵌运行时或锁文件后，先执行 `python tools/orca_installer/build.py` 重新生成插件载荷，再复查差异。Windows 面板测试、离线验证及打包步骤见[插件构建指南](../tools/orca_installer/README.md)。

发布前确保 Git 暂存内容不包含运行目录、真实号码、密钥、会话或测试记录。截图只使用离线测试生成的数据。请使用构建工具生成可分发压缩包，不要直接打包已经运行过的目录。
