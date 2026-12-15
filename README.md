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
- **WebUI 额度看板**：独立页面展示 5 小时 / 每周 / 每月额度窗口、近 7/30 天用量与成本趋势、Top 模型、已启用模型的月额度/地区/数据策略标签，以及工作区预算进度；支持计划与时间范围切换、手动刷新与 60 秒自动刷新。

## 配置说明

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_key` | string | `""` | OpenCode Console API Key |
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

注：Go 额度也可直接在 WebUI 看板查看（见下节）；群聊中执行命令只会提示改用私聊，不会输出账户信息。

## WebUI 额度看板

AstrBot 4.30+ 的插件可视化视图规范下，插件自带一个独立页面：

1. WebUI → **插件** → 打开 **OpenCode 模型接入** 详情页；
2. 点击视图 **「OpenCode Go 额度」**（也可从侧栏扩展功能进入）。

页面内容（每块独立降级，缺权限时显示原因，不影响其它块）：

| 区块 | 展示内容 | 数据来源 / 权限 |
|---|---|---|
| **额度窗口** | 5 小时 / 每周 / 每月已用百分比、重置倒计时、`已限流` 标记；右上角状态点（绿/橙≥70%/红≥90% 或超预算） | `GET /inference/go/v1/usage`（Go Key 即可） |
| **用量概览** | 近 7 / 30 天的请求数、输入/输出 token、缓存读/写 token、估算成本；每日趋势柱状图；Top 模型（成本或请求占比，含供应商） | `GET /console/api/v2/usage/export?range=90d`，需要 `usage:read` 且为所有者/管理员或服务账号；普通成员 Key 会 403 |
| **模型月额度** | 已配置 Go 模型的月额度（按 Go / Go Plus / Go Teams 切换查看）、上下文、输入/输出价、`免费` / `地区受限` / `训练数据` / `零数据保留` / `不支持工具` 标签；目录未收录或缺少元数据的模型显示为未知（`—` / `目录未找到`） | 公开的 `GET /inference/go/v1/models`（`go.monthly_usage` 等字段） |
| **预算** | 每个预算策略的受众、额度、周期、合并/每人/按模型、已用与占比、最高消耗对象；选择器含供应商/价格、受众类型未知、成员缺失或缺少成员标签权限时只展示规则并说明；已过期规则保留展示但不计入进度/告警 | `GET /console/api/v2/budget-policies`（`budgets:read`）+ 用量导出聚合；`members:read` 用于标签受众 |
| **工作区信息** | 工作区名、Key 类型（个人 Key / 服务账号）、角色（所有者/管理员/成员）；不返回 Key 所有者邮箱、Key 前缀或工作区 ID | `GET /console/api/v2/me`（任意有效 Key） |

说明：

- 所有请求经插件 Web API（`GET /api/v1/plugins/extensions/astrbot_plugin_opencode_provider/dashboard`）在服务端完成，
  **API Key、原始 CSV 与上游原始响应不会下发到浏览器**。接口由 AstrBot 的 `plugin` 作用域保护：仅已登录
  Dashboard 的用户，或管理员创建的、带 `plugin` 权限的 AstrBot API Key 可调用；AstrBot 4.30 的 Dashboard 为
  单管理员账号（无按用户角色），所有已登录用户均视为管理员，看板会展示工作区聚合用量/预算与成员显示名。
  返回的账户信息不含 Key 所有者邮箱、Key 前缀或工作区 ID；如把 Dashboard/API Key 共享给他人，请自行限制访问。
  插件禁用/卸载时仅注销属于本实例的 Web API 路由（热重载不会误删新实例路由）；注册失败会回滚并恢复旧 handler。
- 缓存：额度窗口 30 秒、工作区/用量导出/预算 5 分钟、模型元数据 1 小时、成员标签 10 分钟；
  点「刷新数据」会绕过缓存重新拉取。页面每 60 秒自动刷新。Console API 全局限速 300 次/分钟，缓存可避免触发。
- **聚合与性能**：用量汇总与预算已用金额在 worker 线程中计算（不阻塞 AstrBot 事件循环），并作为派生结果缓存
  （预算结果最多 120 秒，且以最近的 UTC 零点或 `endsAt` 时刻为上限；手动刷新绕过）。因此常规轮询不会重复做
  大工作区的全量聚合；上游快照、凭据或日期/过期边界变化时自动失效。派生缓存以**凭据 + 每次成功获取的导出/策略/成员唯一快照标识**为键（不依赖秒级 `fetched_at` 或当前代次计数器）；被更新快照取代的旧 worker 只返回自己的结果，不会回填缓存，同秒并发/轮换不会串工作区。
- **凭据固定**：一次看板请求从头到尾固定使用同一个 API Key。若请求期间 Key 被修改/清除，旧快照会被丢弃并
  用新 Key 重试一次（再次变化则返回 409），不会把两个工作区的用量与预算拼在一起。
- 权限降级：`Models only` / 非管理员 Key 只会看到「额度窗口 + 模型月额度」，用量概览与预算显示缺少 `usage:read` / `budgets:read` 的原因；`Read only` 可看用量与预算但不能调用模型，需在 Console 创建合适权限的 Key。`members:read`（Read only / Full access 自带）用于标签受众的预算计算；若 Key 有 `budgets:read` 但无 `usage:read`（或导出失败），预算仍展示规则但不计算已用并提示原因。
- **模型月额度**：订阅计划等级未由公开 API 返回，页面提供 Go / Go Plus / Go Teams 切换查看；月额度为官方
  `go.monthly_usage`（"只用该模型时覆盖的月度金额"）；价格为标价（不含高峰时段倍率与长上下文阶梯价）。
  只有目录中明确给出 `go.monthly_usage: null` 的模型才标为免费；目录缺失或字段缺失按未知展示，不推断为免费/不支持工具。
  模型元数据仅缓存公开目录，每次请求都会与当前配置的模型行合并，因此在原生面板增删/启停模型会即时反映。
- **不展示**：单模型"预计可调用次数"、账户余额/充值/发票、计划等级——这些不在公开 API 中（Console 可见，页面底部有入口链接）。
- 预算的"已用"由近 90 天用量导出在服务端聚合：`combined` 为合计；`each` 取最高对象；`per: model` 按模型分组；`only/except tags` 需 `members:read`；含 `vendors` 或 `inputPriceAtLeast` 的选择器暂不计算已用；`models` 选择器只按模型 ID 匹配（导出不含连接维度）；每日预算按今日汇总近似（官方从创建时开始计数）；成员超过 1000 人时成员标签分页会降级，标签受众预算改为提示原因，其它预算不受影响。
- 预算已用金额按导出 `cost_usd` 聚合；Go 订阅内用量按官方计费口径可能记为 `$0`（预算主要约束余额/按量消费），页面与文档均有说明。
- **过期与未知受众**：`endsAt` 带时间戳的按该时刻失效、裸日期按 UTC 当日结束失效；过期规则仅展示（标记"已过期"），不计算已用、不触发超预算告警。不支持的受众类型、成员列表缺失对应成员、缺 `members:read` 会分别给出具体原因，不会互相误报。无 `usage:read` 或导出失败时，已授权的预算规则仍会展示，仅标注未计算已用。
- 未配置 API Key 或上游报错时，页面会显示对应提示（复用 `/ocusage` 的错误映射）；聊天命令 `/ocusage` 保留。
- 本地预览：在 `views/usage/` 下运行 `python3 -m http.server`，打开 `index.html?mock=1`（`?mock=error` 查看错误态）。只有显式带 `mock` 参数才会使用 mock 数据；缺少 AstrBot 页面桥接且未带 `mock` 时页面会报错，不会展示虚构数据。请求进行中切换范围或点刷新会排队，旧范围的响应不会渲染到新范围标签下。
- 用量导出响应会校验表头与行数据：空响应、HTML/JSON 错误页、缺列或坏行会标记为不可用（而不是显示 0 用量）；导出请求流式读取并限制 16 MB。
- 接口字段、权限与预算口径的完整对照见 [docs/opencode-usage-apis.md](docs/opencode-usage-apis.md)。

## 使用说明

- **修改 Key**：只在**插件配置**中维护 API Key，原生供应商详情页的 Key 字段无需填写；默认供应商名称与官方 Base URL 由插件管理，请勿在原生页面修改。
- **代理**：插件不提供独立的代理配置，目录/用量请求与模型请求都沿用 AstrBot 的全局代理（进程环境变量 `HTTP(S)_PROXY` / `http_proxy`）和供应商级代理设置。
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
| `无法连接 opencode.ai` | 网络/DNS/代理问题 | 检查出网，或检查 AstrBot 全局代理 |
| 看板显示"额度加载失败" | Key 无效、上游限流/超时或未配置 Key | 按提示处理；`/ocusage` 可交叉验证 |
| 用量概览显示"不可用" | Key 缺 `usage:read`，或是普通成员 Key；导出响应异常/超限 | 在 Console 使用所有者/管理员个人 Key 或 service account Key，或 Custom 勾选对应权限；查看页面原因 |
| 预算显示"不可用" | Key 缺 `budgets:read`，或是普通成员 Key | 使用有 Budgets › Read 的 Key |
| 预算规则可见但"无法计算已用" | 缺 `usage:read` / 导出失败 / 标签受众缺 `members:read` / 成员列表缺少记录 / 选择器含供应商或价格条件 / 受众类型不支持 | 按页面原因处理；复杂规则以 Console 为准 |
| 预算显示"已过期" | 规则 `endsAt` 已过，仅展示历史配置 | 正常行为；过期规则不参与进度与告警 |
| 页面提示无法连接页面桥接 | 直接打开视图或非 AstrBot 环境；未显式加 `?mock=1` | 从插件详情页打开；本地预览请用 `index.html?mock=1` |
| 模型月额度为空 | `go_models` 白名单为空且未启用 Go，或目录拉取失败 | 检查插件配置与网络，重载插件后刷新 |
| 模型标记"目录未找到" | 配置的模型不在公开 Go 目录（已下线/未收录） | 在模型提供商中移除或替换该模型 |
| 插件页看不到额度视图 | AstrBot < 4.30 或插件未重载 | 升级 AstrBot，重载插件后从插件详情页打开 |

## 开发与测试

```bash
pip install ruff pytest
ruff check . && ruff format --check .
node --check views/usage/app.js               # 视图脚本语法
python -m pytest tests/test_core.py          # 无需 AstrBot，Python 3.10+
```

完整集成测试需要 **Python 3.12+**（AstrBot 4.30.x 的 `requires-python = ">=3.12"`）以及 AstrBot
4.30.x 源码：把本仓库与 AstrBot 源码都加入 `PYTHONPATH`，再运行 `python -m pytest tests`。
CI 已配置 AstrBot `v4.30.4` / `master` 两个版本的集成矩阵。

前端视图在 `views/usage/`（`index.html` + `app.js` + `style.css` + `icon.svg`），不依赖构建工具或 CDN；接口与验证细节分别记录在 `docs/opencode-usage-apis.md` 与 `docs/verification.md`；
可用本地 HTTP 服务预览：在 `views/usage/` 下运行 `python3 -m http.server`，再访问 `index.html?mock=1`
（`?mock=error` 预览错误态；浏览器直接以 `file://` 打开会因 ES module 限制无法加载 `app.js`）。

## 参考文档

项目内文档：

- [OpenCode 用量与额度接口参考](docs/opencode-usage-apis.md)：看板依赖的接口、字段、权限、预算口径与边界
- [验证记录（v0.3.0）](docs/verification.md)：本地/CI/实机验证范围与已知边界
- [CHANGELOG](CHANGELOG.md) · [SECURITY](SECURITY.md)

OpenCode 官方文档：

- [OpenCode Go 文档](https://opencode.ai/docs/console/go/)
- [OpenCode Models API](https://opencode.ai/docs/console/api/models)
- [OpenCode Inference API](https://opencode.ai/docs/console/api/inference)
- [Usage export API](https://opencode.ai/docs/console/api/usage-export/)
- [Budget policies API](https://opencode.ai/docs/console/api/budget-policies/)
- [Management API（`/me`、成员、权限）](https://opencode.ai/docs/console/api/management/)
- [AstrBot 插件开发文档](https://docs.astrbot.app/dev/star/plugin-new.html)

## 许可与声明

- 本插件为第三方开源项目，与 OpenCode、AstrBot 官方无关，源码基于 [AGPL-3.0](LICENSE) 协议开源。
- 插件图标由 [OpenCode 官方标志](https://github.com/anomalyco/opencode/blob/dev/services/site/public/brand/files/opencode-logo-light.png) 与 [AstrBot 标志](https://github.com/AstrBotDevs/AstrBot/blob/master/docs/public/logo.png) 组合而成，仅用于标示兼容性。OpenCode 标志及顶部兼容性徽章归 Anomaly 所有，使用遵循 [OpenCode Brand Guidelines](https://opencode.ai/brand)，不包含在本插件源码许可范围内。
