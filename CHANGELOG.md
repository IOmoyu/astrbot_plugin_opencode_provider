# Changelog

All notable changes to this plugin are documented here.

## [0.3.0] - 2026-12-15

### Added

- **WebUI 额度看板**（AstrBot 4.30+ 独立插件页面）：`views/usage/`（`index.html` / `app.js` /
  `style.css` / `icon.svg`）+ `metadata.yaml` 的 `views` 声明，从插件详情页或侧栏打开。
  - **额度窗口**：5 小时 / 每周 / 每月已用百分比、重置倒计时、`已限流` 标记与状态点；
  - **用量概览**：近 7 / 30 天请求数、输入/输出 token、估算成本、每日趋势柱状图、Top 模型；
  - **模型月额度**：已配置 Go 模型的月额度（Go / Go Plus / Go Teams 切换）、上下文、输入/输出价，
    以及 `免费` / `地区受限` / `训练数据` / `零数据保留` / `不支持工具` / `已停用` 标签；
  - **预算**：按 `budget-policies` 展示受众、额度、周期、合并/每人/按模型、已用与占比、最高消耗对象、
    备注与过期标记；无法计算时给出明确原因；
  - **工作区信息**：`/api/v2/me` 的工作区名、Key 类型与角色；
  - 范围/计划切换、手动刷新（绕过缓存）、60 秒自动刷新、明暗主题、响应式布局；
    本地预览 `views/usage/index.html?mock=1`（`?mock=error` 看错误态）。
- 插件 Web API：`GET /astrbot_plugin_opencode_provider/dashboard`（保留 `/usage` 兼容）。
  服务端持有 API Key，按块缓存（额度 30s / 工作区·用量导出·预算 5min / 模型元数据 1h / 成员 10min）
  并独立降级；缺少 `usage:read` / `budgets:read` 或普通成员 403 时返回原因，不向前端暴露
  Key、原始 CSV 或上游响应体。
- 数据来源：`/inference/go/v1/usage`、公开 `/inference/go/v1/models`（`go.monthly_usage`、
  `training`、`zdr`、`limited_regions`）、`/console/api/v2/me`、`/console/api/v2/usage/export?range=90d`、
  `/console/api/v2/budget-policies`、`/console/api/v2/members`。
- `core.py` 纯函数：`usage_payload`、`parse_usage_csv`、`summarize_usage`、`go_models_payload`、
  `account_payload` / `account_can`、`members_payload`、`budgets_payload`。
- 测试与 CI：core 单测（CSV/汇总/Top 模型/模型元数据/账户权限/成员/预算）、host 测试
  （路由注册与清理、缓存、范围切换、权限降级、缺 Key、`api_get` 数组响应）、桩集成冒烟、
  Node DOM 冒烟（正常/错误态 + 范围/计划切换）；CI 增加 `node --check views/usage/app.js`。

### Fixed

- `api_get()` 不再要求响应必须是 JSON 对象：`GET /console/api/v2/budget-policies` 返回 JSON 数组，
  此前会被误判为"opencode.ai 返回的目录格式异常"导致预算面板不可用；现同时兼容数组与
  `{items: [...]}`，其它形状给出明确错误。
- 插件禁用/卸载时从 `context.registered_web_apis` 移除自身 Web API 路由（AstrBot 不会自动清理），
  避免旧处理器残留；热重载时同路由会由新实例替换。
- 成员分页超过 1000 人时不再静默截断：成员标签加载失败并降级（标签受众预算显示原因，其它预算照常）。

### Changed

- 版本号定为 `0.3.0`；`metadata.yaml` 更新描述与视图说明；README / SECURITY 补充数据来源、
  权限矩阵、缓存、预算口径与边界。
- 新增维护文档：`docs/opencode-usage-apis.md`（OpenCode 用量/额度接口、权限、预算口径与
  无 API 边界）与 `docs/verification.md`（本地、CI 与 AstrBot 4.30.4 实机验证记录）。
- 预算口径与降级在页面/文档中明确：已用金额按用量导出 `cost_usd` 聚合（Go 订阅内用量按官方
  计费口径可能记为 $0，预算主要约束余额/按量消费）；每日预算按今日汇总近似；标签受众需
  `members:read`；按模型选择器只按模型 ID 匹配（导出不含连接维度）；供应商/价格条件选择器暂不估算。
- 看板不展示公开 API 不可得项：单模型"预计可调用次数"、余额/发票、订阅计划等级；页面注记并
  提供 OpenCode Console 入口。
- 依据 AstrBot 插件规范复核：数据仍保存在 `data/plugin_data/<plugin>`、仅用 httpx、错误处理
  不崩溃、`secret` 遮罩提示、视图资源本地化无 CDN、发布 ZIP < 16MB。

### Fixed（代码评审反馈）

- **授权与隐私**：看板接口要求非空 AstrBot 调用者身份（Dashboard 登录或带 `plugin` 权限的 API Key）；
  `/api/v2/me` 仅保留工作区名、Key 类型与角色，不再返回或展示 Key 所有者邮箱、Key 前缀、工作区 ID；
  README/SECURITY 明确 AstrBot 4.30 单管理员账号 + `plugin` 作用域的授权边界。
- **导出健壮性**：`api_get_csv` 改为流式读取，按 `Content-Length` 与累计字节执行 16 MB 上限；`parse_usage_csv`
  校验必需表头与行数据（日期/数值/成本），空响应、HTML/JSON 错误页、缺列、坏行不再被当作 0 用量缓存。
- **缓存一致性**：各区块以请求代次 + Key 校验后写缓存，Key 轮换或并发请求乱序不会写入旧工作区数据；
  模型目录只缓存公开元数据，每次与当前配置模型合并，原生面板增删/启停模型即时生效。
- **预算语义**：`endsAt` 带时间戳按时刻失效、裸日期按 UTC 当日结束失效；过期规则不计算已用、不显示超预算徽标、
  不参与状态点；未知受众类型、成员列表缺失记录、缺 `members:read` 分别给出准确原因；Key 有 `budgets:read`
  但无 `usage:read`（或导出失败）时仍展示预算规则并标记未计算已用。
- **路由生命周期**：`unregister_web_apis` 仅移除绑定到当前实例的 handler，热重载旧实例 teardown 不再误删新实例路由；
  注册第二个路由失败时回滚本次注册并恢复被替换的旧 handler。
- **前端**：缺少页面桥接且未显式 `?mock=1` 时报错而非展示 mock 数据；请求进行中切换范围/刷新会排队，
  过期范围的响应不渲染，最新范围返回后重绘；过期预算不参与状态点；缓存读/写分别标注；目录缺失或元数据缺失的
  模型显示为未知（`—`/`目录未找到`），不再按免费/不支持工具展示。
- **评审第三轮（凭据固定与聚合性能）**：一次看板聚合固定同一 API Key；Key 在请求期间变化时丢弃快照并用新 Key
  重试一次（再次变化返回 409），不再混合工作区；CSV 解析、用量汇总与预算聚合移入 worker 线程（`asyncio.to_thread`），
  并缓存派生结果（预算 TTL ≤120s 且以最近 UTC 零点/`endsAt` 为上限，手动刷新绕过），避免大工作区阻塞事件循环或
  在 60s 自动刷新时重复全量计算。
- **评审第四轮（派生缓存与输入快照绑定）**：每次成功获取导出、预算策略、成员都会生成唯一快照标识；用量汇总按
  `(凭据, 导出快照, range, UTC 日期)`、预算按 `(凭据, 导出快照, 策略快照, 成员快照, 成员需求, UTC 日期)` 缓存，
  不再使用秒级 `fetched_at` 或当前代次计数器；派生化写入前校验凭据与全部输入快照仍为当前值，被取代的旧 worker
  不会回填缓存；同秒并发/Key 轮换下不会把工作区 A 的用量或旧策略结果用于工作区 B。
- **测试**：新增月界安全 fixture、刷新时配额缓存断言、路由所有权/回滚、缓存竞态、CSV 流式限制、JS 行为检查
  （无桥接报错/范围竞态/过期预算状态/缓存标签/未知模型）、凭据轮换重试、聚合卸载（事件循环不被阻塞）、派生缓存、
  同秒跨 Key 汇总隔离与旧策略 worker 拒绝回填；另补 `budget_next_boundary` 单测。CI 矩阵覆盖 25 core + 26 host = 51 tests。

## [0.2.0] - 2026-12-10

审计修复版本。行为变更：Go 的 `x-opencode-session` 改为加盐哈希，升级后每个会话的标识会变化一次（仅影响 OpenCode 侧路由/缓存优化，不影响计费）。

### Security

- **P0-1** 会话标识改用 `HMAC-SHA256(每次安装随机 salt, 会话 ID)`，salt 保存在
  `native-models.json` 的 `_meta.salt`；避免可枚举会话 ID 被反查或跨安装关联。
- **P0-2** 目录/用量请求不跟随重定向并限制响应体大小，避免 API Key 被重定向到非预期
  主机；代理行为恢复为继承 AstrBot 原生设置（环境变量与供应商级代理），不再引入插件
  级 `proxy` 配置或 `trust_env=False`。
- **P0-3** 新增状态码映射（401/403/404/429/超时/连接失败）与脱敏日志，错误信息不再
  只有异常类名，也不会包含上游响应体。
- **P0-4** `/ocsetup`、`/ocusage` 在群聊中只提示改用私聊，不输出账户信息。

### Fixed

- **P1-1** 白名单全部无效时中止同步并保留原配置，不再删除该计划下所有模型；
  部分无效时忽略无效项并提示。
- **P1-2** 启动不再同步阻塞：先用本地缓存恢复模型目录，再后台刷新；首次安装才做一次
  ≤8 秒的目录请求，失败时降级为明确提示而不是拖慢启动。
- **P1-3** 同步过程逐行容错：单个模型创建/迁移/删除/加载失败不再中断整批，状态中
  汇总失败数量与首个原因。
- **P1-4** `terminate()` 使用 `try/finally` 保证适配器与全局注册表一定被清理，清理
  失败后重新加载不会再报 "already registered"。
- **P1-5** 删除供应商抽为独立方法并注明锁顺序（禁止在持有 `manager.resource_lock`
  时调用），避免 `asyncio.Lock` 重入死锁。
- **P1-6** 状态文件写入失败会在 `/ocsetup` 状态中提示"重启后原生模型选择可能丢失"。

### Added

- `allow_free_models`、`sync_on_startup` 配置项。
- `compat.py`：集中探测 AstrBot 私有 provider API，缺失时给出明确的不兼容提示。
- `/ocusage` 展示官方 `status` 字段（`rate-limited` 显示"已限流"）。
- CI（`ruff` + 单元测试 + AstrBot 4.30.4/master 集成测试）、`.gitignore`、
  `SECURITY.md`、12 个安全回归用例。
- `metadata.yaml` 补充 `repo` 字段。

### Fixed (review feedback)

- 热重载/重启时从 `native-models.json` 恢复供应商与模型配置：冷启动只恢复配置交给
  ProviderManager 加载（避免实例翻倍），热重载按需 `reload`；`sync_on_startup=False`
  与后台目录请求失败时不再出现"重启后 0 个模型"。
- `compat.py` 补充 `inst_map`、`providers_config`、`provider_sources_config`、
  `acm.default_conf.save_config` 检查；`/ocsetup` 与 `_sync()` 入口统一拦截不兼容环境，
  避免绕过检查后抛 `AttributeError`。
- 禁用计划（如 `enable_zen=False`）的旧白名单不再触发状态告警。
- README/CHANGELOG 明确 Zen（免费仅官方客户端 → 排除）与 Go（免费/Contributor 对外部
  客户端可用 → 保留）的免费模型策略，并加回归测试锁定。

### Changed

- `requirements.txt` 对齐宿主要求：`httpx>=0.28,<1`（AstrBot 4.30.4 要求
  `httpx[socks]>=0.28.1`）。
- 版本号提升到 `0.2.0`；`USER_AGENT` 与 `metadata.yaml` 版本一致性由测试保证。

## [0.1.1] - 2026-12-08

- 初始发布：原生 Go/Zen 供应商、模型目录导入、逐会话 `x-opencode-session`、
  `/ocsetup`、`/ocusage`。
