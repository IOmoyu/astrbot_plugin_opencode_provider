# OpenCode 模型接入 · OpenCode Provider

[![Works with OpenCode](assets/works-with-opencode.png)](https://opencode.ai/)

只需填写一个 OpenCode Console API Key，即可在 AstrBot 原生「模型提供商」中接入并管理 **OpenCode Go** 与可选的 **OpenCode Zen** 对话模型，无需部署 OpenCode CLI 或中转服务。

## 三步上手

> 环境要求：AstrBot `>= 4.30, < 5`（`httpx>=0.27,<1` 自动安装）与有效的 OpenCode Console API Key。

1. **安装插件**：在 AstrBot WebUI 中上传插件 ZIP 包（或通过插件仓库地址）安装。
2. **填写 Key**：打开插件配置，填入你的 OpenCode Console API Key，保存并重载插件。
3. **选用模型**：前往「模型提供商 → 对话」，选择 **OpenCode Go**（或在插件配置开启 Zen 后选择 **OpenCode Zen**），即可直接刷新目录、增删、启停和测试模型。

## 核心特性

- **原生面板管理**：自动注册 `OpenCode Go` 与 `OpenCode Zen` 原生供应商，模型管理完全沿用 AstrBot 原生交互。
- **Go / Zen 独立控制**：默认仅导入 Go 的 `chat` 对话模型；Zen 默认关闭，开启后按量计费，仅导入有明示计费的 `chat` 模型（自动排除 `-free` 等客户端专用免费模型）。
- **轻量安全设计**：请求直连官方 `https://opencode.ai` 接口，Go 按会话生成稳定的 `x-opencode-session` 标识；API Key 仅保存在本机插件配置，不写入原生模型配置。

## 配置说明

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_key` | string | `""` | OpenCode Console API Key |
| `enable_go` | bool | `true` | 启用 Go 计划模型 |
| `enable_zen` | bool | `false` | 启用 Zen 按量计费模型 |
| `go_models` | list | `[]` | Go 模型白名单；留空导入账户可用的全部 `chat` 模型 |
| `zen_models` | list | `[]` | Zen 模型白名单；留空导入有明示价格的可用 `chat` 模型 |

## 管理命令

| 命令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ocsetup` | 管理员（建议私聊） | 重新同步 OpenCode 模型目录与插件配置 |
| `/ocusage` | 管理员（建议私聊） | 查询 Go 计划的 5 小时 / 本周 / 本月额度使用率与重置时间 |

注：受 AstrBot 面板扩展能力限制，Go 额度暂通过 `/ocusage` 查询。

## 使用说明

- **修改 Key**：只在**插件配置**中维护 API Key，原生供应商详情页的 Key 字段无需填写；默认供应商名称与官方 Base URL 由插件管理，请勿在原生页面修改。
- **重载与筛选**：重载后会保留你在原生页面中的模型增删与启停状态（不含自定义高级参数）；若在插件配置中修改了 `go_models` / `zen_models`，将按新名单重新同步。
- **禁用与卸载**：禁用或卸载时仅清理本插件创建的供应商与模型，不影响其他供应商；卸载前请先切换仍在引用本插件模型的配置。

## 参考文档

- [OpenCode Go 文档](https://opencode.ai/docs/console/go/)
- [OpenCode Models API](https://opencode.ai/docs/console/api/models)
- [OpenCode Inference API](https://opencode.ai/docs/console/api/inference)
- [AstrBot 插件开发文档](https://docs.astrbot.app/dev/star/plugin-new.html)

## 许可与声明

- 本插件为第三方开源项目，与 OpenCode、AstrBot 官方无关，源码基于 [AGPL-3.0](LICENSE) 协议开源。
- 插件图标由 [OpenCode 官方标志](https://github.com/anomalyco/opencode/blob/dev/services/site/public/brand/files/opencode-logo-light.png) 与 [AstrBot 标志](https://github.com/AstrBotDevs/AstrBot/blob/master/docs/public/logo.png) 组合而成，仅用于标示兼容性。OpenCode 标志及顶部兼容性徽章归 Anomaly 所有，使用遵循 [OpenCode Brand Guidelines](https://opencode.ai/brand)，不包含在本插件源码许可范围内。
