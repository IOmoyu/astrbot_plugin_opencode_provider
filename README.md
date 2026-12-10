# OpenCode 模型接入 · OpenCode Provider

[![Works with OpenCode](assets/works-with-opencode.png)](https://opencode.ai/)

只需填写一个 OpenCode Console API Key，即可在 AstrBot 原生「模型提供商」中接入并管理 **OpenCode Go** 与可选的 **OpenCode Zen** 对话模型，无需部署 OpenCode CLI 或中转服务。

## 三步上手

> 环境要求：AstrBot `>= 4.30, < 5`（`httpx>=0.28,<1` 自动安装）与有效的 OpenCode Console API Key。

1. **安装插件**：在 AstrBot WebUI 中上传插件 ZIP 包（或通过插件仓库地址）安装。
2. **填写 Key**：打开插件配置，填入你的 OpenCode Console API Key，保存并重载插件。
3. **选用模型**：前往「模型提供商 → 对话」，选择 **OpenCode Go**（或在插件配置开启 Zen 后选择 **OpenCode Zen**），即可直接刷新目录、增删、启停和测试模型。

## 核心特性

- **原生面板管理**：自动注册 `OpenCode Go` 与 `OpenCode Zen` 原生供应商，模型管理完全沿用 AstrBot 原生交互。
- **Go / Zen 独立控制**：Go 导入目录中全部 `chat` 模型（含免费/Contributor，它们对外部客户端可用，但受工作区隐私与地区策略限制）；Zen 默认关闭，开启后按量计费，只导入有明示计费的 `chat` 模型（排除 `-free` 等仅限 OpenCode 官方客户端的免费模型）。
- **启动不阻塞**：模型目录缓存在本地，重启时先用缓存恢复，再在后台刷新；网络异常不会拖慢 AstrBot 启动。
- **轻量安全设计**：请求直连官方 `https://opencode.ai` 接口，Go 按会话生成**加盐哈希**的 `x-opencode-session` 标识；API Key 仅保存在本机插件配置，不写入原生模型配置，也不会出现在日志里。

## 配置说明

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_key` | string | `""` | OpenCode Console API Key |
| `proxy` | string | `""` | 代理地址，如 `http://127.0.0.1:7890`；留空则直连并忽略环境变量代理 |
| `enable_go` | bool | `true` | 启用 Go 计划模型 |
| `enable_zen` | bool | `false` | 启用 Zen 按量计费模型 |
| `go_models` | list | `[]` | Go 模型白名单；留空导入账户可用的全部 `chat` 模型 |
| `zen_models` | list | `[]` | Zen 模型白名单；留空导入有明示价格的可用 `chat` 模型 |
| `allow_free_models` | bool | `false` | 允许 Zen 免费/无明示价格模型（OpenCode 文档称免费对话模型仅限官方客户端，谨慎开启） |
| `sync_on_startup` | bool | `true` | 启动后在后台同步模型目录；关闭后需手动 `/ocsetup` |

> 白名单校验：如果填写的模型**全部**不在目录中（或全部被 Zen 价格过滤），插件会中止本次同步并保留原有配置，不会删除已有模型；部分无效时只忽略无效项并提示。
>
> **免费模型策略**：Zen 的免费模型官方仅限 OpenCode 客户端，插件默认排除（`allow_free_models` 可强制导入）；Go 的免费/Contributor 模型对 API 客户端可用，插件全部导入，若返回 403 请在 OpenCode Console → Settings › Privacy 开启"允许训练数据的付费端点"并允许 Global 地区。

## 管理命令

| 命令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ocsetup` | 管理员（仅私聊） | 重新同步 OpenCode 模型目录与插件配置 |
| `/ocusage` | 管理员（仅私聊） | 查询 Go 计划的 5 小时 / 本周 / 本月额度使用率与重置时间 |

注：受 AstrBot 面板扩展能力限制，Go 额度暂通过 `/ocusage` 查询；群聊中执行只会提示改用私聊，不会输出账户信息。

## 使用说明

- **修改 Key**：只在**插件配置**中维护 API Key，原生供应商详情页的 Key 字段无需填写；默认供应商名称与官方 Base URL 由插件管理，请勿在原生页面修改。
- **代理**：插件内置的目录/用量请求默认忽略系统代理；需要代理时在插件配置填写 `proxy`，两条链路都会使用该代理。未填写时，模型请求沿用 AstrBot 原有的代理/环境变量行为。
- **重载与筛选**：重载后会保留你在原生页面中的模型增删与启停状态（不含自定义高级参数）；若在插件配置中修改了 `go_models` / `zen_models`，将按新名单重新同步。
- **禁用与卸载**：禁用或卸载时仅清理本插件创建的供应商与模型，不影响其他供应商；插件会在 `data/plugin_data/astrbot_plugin_opencode_provider/native-models.json` 保存一份选择状态，重新安装后自动恢复。卸载前请先切换仍在引用本插件模型的配置。

## 安全与隐私

- **请求出口唯一**：插件所有网络请求只发往 `https://opencode.ai`（HTTPS），并校验模型请求的主机、端口、路径和模型白名单；目录/用量请求不跟随重定向。可用下面命令自查：

  ```bash
  # 在运行 AstrBot 的容器/主机上查看该进程的对外连接
  ss -tnp | grep -i python
  ```

- **API Key 存储**：Key 保存在 AstrBot 插件配置中，WebUI 的 `secret` 只是**遮罩显示**，磁盘上是明文（这是 AstrBot 配置机制，不是本插件额外落盘）。建议使用可随时吊销的专用 Key。
- **日志**：插件不会记录 API Key；错误信息只包含状态码与固定提示，不包含上游响应体。
- **会话标识**：Go 请求的 `x-opencode-session` 由「每次安装随机生成的 salt + 会话 ID」经 HMAC-SHA256 得到，同一会话稳定，但不能被反查或被其他安装关联。
- **数据范围**：本地只保存模型 ID、启停状态和 salt，不保存提示词、消息内容或 Key。

## 合规与使用边界

- OpenCode Go 官方文档说明该服务**面向 OpenCode 及产生类似请求的编码 Agent**，并对流量做滥用监控；将它用于高频闲聊等非编码场景存在账号风险，请自行评估。免费额度和条款以官方为准。
- 本插件是第三方客户端，不属于 OpenCode 官方"已验证客户端"列表；插件已按官方要求发送自有 User-Agent 和 `x-opencode-session`，但官方不保证第三方客户端行为。
- Zen 为按量计费，开启前请确认账户余额与价格；`allow_free_models` 默认关闭，避免使用仅限官方客户端的免费模型。

## 故障排查

| 现象 | 可能原因 | 处理 |
| :--- | :--- | :--- |
| `API Key 无效或已吊销` | Key 错误、被吊销或无 Console 权限 | 在 OpenCode Console 重新创建 Key |
| `当前账户无权使用该计划` | 未订阅 Go / 无 Zen 权限 / 免费模型限制 | 检查订阅；Zen 免费模型需谨慎 |
| `请求过于频繁` | 5 小时窗口限流 | 等待窗口重置，`/ocusage` 查看 |
| `接口不存在` | 上游 API 变更 | 更新插件 |
| `无法连接 opencode.ai` | 网络/DNS/代理问题 | 配置 `proxy` 或检查出网 |

## 开发与测试

```bash
pip install ruff pytest
ruff check . && ruff format --check .
python -m pytest tests/test_core.py          # 无需 AstrBot，Python 3.10+
```

完整集成测试需要 **Python 3.12+**（AstrBot 4.30.x 的 `requires-python = ">=3.12"`）以及 AstrBot
4.30.x 源码：把本仓库与 AstrBot 源码都加入 `PYTHONPATH`，再运行 `python -m pytest tests`。
CI 已配置 AstrBot `v4.30.4` / `master` 两个版本的集成矩阵。

## 参考文档

- [OpenCode Go 文档](https://opencode.ai/docs/console/go/)
- [OpenCode Models API](https://opencode.ai/docs/console/api/models)
- [OpenCode Inference API](https://opencode.ai/docs/console/api/inference)
- [AstrBot 插件开发文档](https://docs.astrbot.app/dev/star/plugin-new.html)

## 许可与声明

- 本插件为第三方开源项目，与 OpenCode、AstrBot 官方无关，源码基于 [AGPL-3.0](LICENSE) 协议开源。
- 插件图标由 [OpenCode 官方标志](https://github.com/anomalyco/opencode/blob/dev/services/site/public/brand/files/opencode-logo-light.png) 与 [AstrBot 标志](https://github.com/AstrBotDevs/AstrBot/blob/master/docs/public/logo.png) 组合而成，仅用于标示兼容性。OpenCode 标志及顶部兼容性徽章归 Anomaly 所有，使用遵循 [OpenCode Brand Guidelines](https://opencode.ai/brand)，不包含在本插件源码许可范围内。
