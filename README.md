# OpenCode 模型接入 · OpenCode Provider

[![Works with OpenCode](assets/works-with-opencode.png)](https://opencode.ai/)

为 AstrBot 接入 OpenCode API，无需额外运行 OpenCode CLI 或中转服务：

- **AstrBot 4.30.5 及以上**：Go 对话模型由 AstrBot 原生管理，本插件提供 `/ocusage` 额度查询与可选的 Zen 按量模型接入。
- **AstrBot 4.30.0–4.30.4**：提供 OpenCode Go 对话模型的一键接入与额度查询，同时支持可选的 Zen 模型。

## 快速上手

| 使用场景 | 操作步骤 |
| :--- | :--- |
| **AstrBot 4.30.5+**（已有原生 Go） | 在「模型提供商 → 对话」直接添加官方 OpenCode Go。安装本插件后无需重复填写 Key，管理员私聊发送 `/ocusage` 即可查额度。 |
| **AstrBot 4.30.4 及以下**（无原生 Go） | 安装插件 ZIP，在插件配置中填入 OpenCode API Key，保存并重载，随后在「模型提供商」面板选用已导入的模型。 |

Go 模型接入完成后，Key、代理与模型启停统一在 AstrBot「模型提供商」面板管理；如开启了 Zen，Zen 模型仍由本插件管理。

## 版本兼容与平滑升级

新旧插件与新旧版 AstrBot（`4.30.0–4.30.4` 和 `4.30.5+`）之间**全组合兼容**，不需要按特定顺序升级，也无需推倒重配：

| 变更路径 | 实际表现 |
| :--- | :--- |
| **旧插件（v0.2.0）+ 旧 AstrBot → 先升 AstrBot 到 4.30.5+** | 原有配置继续可用；后续再升到新版插件时，旧 Go 配置会自动迁移为原生格式。 |
| **旧插件（v0.2.0）+ 旧 AstrBot → 先升插件到 v0.3.0** | 自动迁移为原生 Go 格式并由插件提供兼容适配器；日后升级 AstrBot 时无缝交由官方接管。 |
| **旧插件（v0.2.0）+ 旧 AstrBot → 同时升级插件与 AstrBot** | 自动迁移已有 Go 模型与启停状态，直接交由新版 AstrBot 原生管理。 |
| **新插件（v0.3.0）+ 新 AstrBot → 降级回旧 AstrBot（≤4.30.4）** | 插件自动补回 Go 兼容适配器，原有原生 Go 配置继续可用。 |
| **新插件（v0.3.0）+ 新 AstrBot → 卸载本插件** | 原生 Go 对话不受影响，仅失去 `/ocusage` 额度查询与插件管理的 Zen。 |

升级前建议先备份 AstrBot 配置与插件数据：

- 升级不会覆盖已配好的官方 Go，也不会自动合并不同账户的配置；若新旧配置同时存在，插件会提示手动核对。
- 从 v0.2.0 升级时，已有的 Go 模型和启停状态会自动保留；若旧版里给单个模型改过自定义代理或额外参数，卸载旧版时会被清理，升级后需在面板手动补回。
- 4.30.4 及以下仅支持 Go 对话模型（不含 Embedding / System One），卸载插件后会失去对应适配器。

## 配置项

仅使用新版原生 Go + 额度查询时，以下配置均可保持默认（无需填写 `api_key`）。

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_key` | string | `""` | OpenCode API Key，用于旧版 Go 首次导入或启用 Zen |
| `enable_go` | bool | `true` | 开启旧版 Go 自动导入与 v0.2.0 配置迁移（不影响新版原生 Go） |
| `enable_zen` | bool | `false` | 启用 Zen 按量计费模型 |
| `go_models` | list | `[]` | 旧版首次导入 Go 时的模型白名单；留空导入全部对话模型 |
| `zen_models` | list | `[]` | Zen 模型白名单；留空导入标明价格的可用对话模型 |
| `allow_free_models` | bool | `false` | 允许导入 Zen 的免费或未标价模型（谨慎开启） |
| `sync_on_startup` | bool | `true` | 启动后自动后台同步目录；关闭后需手动执行 `/ocsetup` |

**白名单与免费模型规则**

- 白名单中若**全部**模型都不在目录内（或全被价格规则过滤），插件会中止同步并保留现有配置，不会误删已有模型；仅部分无效时会跳过无效项（Zen 同步还会列出被跳过的名称）。目录暂时拉取失败时同样不会清空已有模型。
- Zen 免费模型按官方说明仅限 OpenCode 客户端使用，因此默认排除；确认账户有权限后再开启 `allow_free_models`。
- Go 的免费 / Contributor 模型允许 API 调用，插件会正常导入；若调用返回 `403`，请前往 OpenCode Console → Settings → Privacy 开启「允许训练数据的付费端点」并勾选 Global 地区。

## 管理命令

| 命令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ocsetup` | 管理员（仅私聊） | 手动同步旧版 Go 或已启用的 Zen 模型（新版官方 Go 请在面板管理） |
| `/ocusage` | 管理员（仅私聊） | 查询 Go 计划的 5 小时 / 本周 / 本月额度使用率与重置时间 |

在群聊中触发这两个命令只会提示改用私聊，不会泄露账户或额度信息。

## 注意事项

- **凭据与代理**：AstrBot 面板会对 Key 做遮罩显示，但配置文件在磁盘上仍是明文保存，分享配置或备份前请注意脱敏。`/ocusage` 会沿用官方 Go 供应商配置的代理（留空时继承系统环境代理），且不会将自定义网关的凭据发送给 OpenCode 官方接口。
- **计费与条款**：OpenCode Go 官方定位面向编码 Agent 并设有滥用监控，用于高频日常闲聊存在账号风险，请自行评估。Zen 为按量计费，开启前请确认账户余额与单价。
- **第三方说明**：本插件为第三方实现，不在 OpenCode「已验证客户端」列表中；Go 对话沿用 AstrBot 官方适配器的请求方式与会话标识规则（从 v0.2.0 升级后会话标识会重置一次，不影响正常使用）。

## 故障排查

| 提示或现象 | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| `API Key 无效或已吊销` | Key 填错、已失效或缺少权限 | 在 OpenCode Console 重新生成；原生 Go 去「模型提供商」更新，旧版/Zen 去插件配置更新 |
| `当前账户无权使用该计划` | 未订阅 Go、无 Zen 权限，或触发区域/免费模型限制 | 检查订阅状态；Go 返回 403 时核对 Console 隐私设置与 Global 地区 |
| `请求过于频繁` | 触发 5 小时窗口限流 | 用 `/ocusage` 查看重置时间，等待窗口恢复 |
| `接口不存在` | 上游 API 路径变更 | 检查并更新插件到最新版本 |
| `无法连接 opencode.ai` | 网络、DNS 或代理异常 | 检查服务器出网，或核对 AstrBot / Go 供应商的代理配置 |

## 开发与测试

```bash
pip install ruff pytest
ruff check . && ruff format --check .
python -m pytest tests/test_core.py          # 仅需 Python 3.10+，不依赖 AstrBot
```

运行完整集成测试需要 Python 3.12+ 与 AstrBot 4.30.x 源码：将本仓库和 AstrBot 源码目录加入 `PYTHONPATH` 后执行 `python -m pytest tests`。测试矩阵覆盖 AstrBot `v4.30.0`、`v4.30.4`、`v4.30.5` 与 `master`，OpenCode HTTP 请求均通过模拟响应完成。

## 参考文档

- [OpenCode Go 文档](https://opencode.ai/docs/console/go/)
- [OpenCode Models API](https://opencode.ai/docs/console/api/models)
- [OpenCode Inference API](https://opencode.ai/docs/console/api/inference)
- [AstrBot 插件开发文档](https://docs.astrbot.app/dev/star/plugin-new.html)

## 许可与声明

- 本插件为第三方开源项目，与 OpenCode、AstrBot 官方无隶属关系，源码采用 [AGPL-3.0](LICENSE) 协议开源。旧版 AstrBot 使用的 Go 对话适配器移植自 [AstrBot v4.30.5](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.5/astrbot/core/provider/sources/opencode_go_source.py)，保留上游出处。
- 插件图标由 [OpenCode 官方标志](https://github.com/anomalyco/opencode/blob/dev/services/site/public/brand/files/opencode-logo-light.png) 与 [AstrBot 标志](https://github.com/AstrBotDevs/AstrBot/blob/master/docs/public/logo.png) 组合而成，仅作兼容性标识。OpenCode 标志及顶部徽章版权归 Anomaly 所有，遵循 [OpenCode Brand Guidelines](https://opencode.ai/brand)，不包含在本插件源码许可范围内。