# 代理管理工具

该工具的主要功能是将多个机场订阅的节点抽出来做成代理池使用。 并兼容了部分clash的功能。clash轻度用户可以用来做代替。
Windows 上集中管理代理订阅和节点，把每个节点映射为独立的本地 HTTP / SOCKS5 端口。你可以在桌面窗口检测节点、切换系统代理，也可以通过本地 HTTP API 查询可用节点。

## 主要功能

### 节点管理与健康检测

在一张表里查看端口、协议、在线状态和延迟，按名称、地区或端口搜索节点。支持置顶、启停、重命名和修改端口。可手动检测单个节点或当前列表，也可开启定时检测。

![主界面展示节点的本地端口、地区、状态和延迟](docs/images/node-monitor.png)

### 批量导入与订阅刷新

可逐行粘贴多个订阅地址，也可在「自建 V2 节点」中批量导入分享链接。每个订阅可独立设置刷新周期。刷新时先预览新增、变更和移除的节点，确认后应用。刷新失败时保留上次可用的节点。

![订阅管理窗口展示订阅刷新周期、节点数和同步状态](docs/images/subscriptions.png)

### Windows 系统代理、随机端口与 TUN

点击节点行的电脑图标即可将该节点设为 Windows 系统代理。可通过托盘切换节点或关闭系统代理。随机端口为每条新 TCP 连接从已启用且在线的节点中选择一个出口。用管理员权限运行时，可在设置中开启 TUN。

![网络代理设置展示系统代理端口、随机端口、代理模式和 TUN 开关](docs/images/network-settings.png)

### 分流规则与固定端口直连

桌面代理和 TUN 在规则模式下按顺序匹配域名后缀、网段或 Windows 进程名，再执行代理、直连或拒绝。固定节点端口也可以配置独立的内网直连白名单。

![规则设置窗口展示域名后缀、网段和进程名的分流规则](docs/images/routing-rules.png)

### 本地 HTTP API

脚本可通过 `GET /api/nodes` 读取节点状态，通过 `GET /api/check` 启动检测。代理用户名和密码与 API Bearer Token 可以独立配置。浏览器打开窗口底部显示的 API 地址即可查看内置说明页。

![API 使用说明页展示节点状态和立即检测接口](docs/images/api.png)

以上截图使用演示数据。

## 工作原理

1. **导入节点。** Python 解析器将订阅与分享链接转换成 Mihomo 节点配置，应用为启用的节点分配本地端口。
2. **转发流量。** 应用生成配置并管理 Mihomo 进程。每个固定端口由 Mihomo 同时提供 HTTP 和 SOCKS5 入口。未命中内网直连白名单时，流量按端口绑定的节点转发，节点不可用时该请求失败。系统代理和 TUN 使用当前桌面节点及对应规则。
3. **检测和维护。** 健康检测经各节点端口请求配置的 HTTPS 探测地址，记录状态和延迟。节点名称无法识别地区时，应用可通过在线节点访问 `ipwho.is` 查询出口地区。应用会验证核心配置和监听端口，并尝试恢复异常退出的核心。

## 快速开始

需要 Windows 10（1809 或更新版本）或 Windows 11、64 位 x86 Python 3.12，以及自备的节点分享链接或订阅地址。TUN 需要管理员权限。

1. 克隆仓库或下载源码 ZIP，并在解压后的项目根目录打开 PowerShell。
2. 从 [Mihomo 官方发布页](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.34) 下载 Windows x64 包，例如 [mihomo-windows-amd64-v1-v1.19.34.zip](https://github.com/MetaCubeX/mihomo/releases/download/v1.19.34/mihomo-windows-amd64-v1-v1.19.34.zip)。解压可执行文件，将其重命名为 `mihomo.exe`，放在与 `app.py` 同一目录。
3. 安装依赖后启动。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\mihomo.exe -v
.\.venv\Scripts\python.exe app.py
```

4. 打开「订阅管理 → 添加订阅」并刷新，或者打开「订阅管理 → 自建 V2 节点 → 添加节点」导入分享链接。
5. 点击「立即检测」。选择在线节点，在详情区复制它的本地代理地址。也可点击节点行的电脑图标直接启用系统代理。

假设节点分配到 `20001`，可用以下命令测试。实际端口以主界面为准。

```powershell
curl.exe -x http://127.0.0.1:20001 https://example.com/
```

## API 调用

API 默认使用 `http://127.0.0.1:10081`，端口冲突时会向后尝试。请以窗口底部显示的实际地址为准。

```powershell
curl.exe http://127.0.0.1:10081/api/nodes
curl.exe http://127.0.0.1:10081/api/check
```

启用 Token 后，每个 API 请求都要带 `Authorization: Bearer <Token>` 请求头。`/api/check` 返回 HTTP `202` 表示已启动检测，随后调用 `/api/nodes` 获取状态。

## 运行数据

节点配置、订阅地址、认证信息和核心日志保存在 `%LOCALAPPDATA%\ProxyManager`。其中 `nodes.json` 和 `runtime.json` 可能包含节点凭据，请勿提交或公开分享。

代理和 API 默认监听 `127.0.0.1`。如需允许局域网访问，应在可信网络内配置监听地址、代理认证和独立的 API Token。

## 第三方项目与免责声明

- 转发核心由 [MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) 提供，按其自身许可证分发。
- 国旗图标来自 [Flag Icons](https://github.com/lipis/flag-icons)，适用 [随附的 MIT 许可](assets/flags/LICENSE)。
- 使用前请阅读 [免责声明](DISCLAIMER.md)。
