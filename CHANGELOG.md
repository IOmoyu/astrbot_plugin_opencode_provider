# Changelog

All notable changes to this plugin are documented here.

## [0.3.0] - 2026-12-18

适配 AstrBot 4.30.5 原生 OpenCode Go，新旧版 AstrBot 与插件配置平滑兼容。行为变更：Go 对话改为沿用 AstrBot 官方适配器的会话标识规则，从 v0.2.0 升级后会话标识会变化一次（不影响正常使用）。

### Changed

- **原生 Go 接管与旧版兼容**：AstrBot 4.30.5+ 由官方原生管理 OpenCode Go，插件不再重复注册；4.30.0–4.30.4 自动挂载移植自 AstrBot v4.30.5 的 Go 对话适配器，日后升级 AstrBot 时无缝交由官方接管，降级回旧版 AstrBot 时也会自动补回兼容层。
- **v0.2.0 配置自动迁移**：旧版 Go 配置自动迁移为官方格式，保留已有模型 ID 与启停状态，并统一继承 Go 供应商的 Key（后续更换 Key 后所有已迁移模型立即生效）；不会覆盖已配好的官方 Go 或自动合并不同账户。
- **`/ocusage` 复用官方配置**：直接读取官方 Go 供应商的 Key 与代理设置（代理留空时继承系统环境代理），无需在插件配置中重复填 Key；收到 401 时提示在「模型提供商」更新 Go Key，且不将自定义网关凭据发往官方接口。
- **文档与测试**：精简重写 `README.md` 并对齐配置项文案，明确新版原生 Go、旧版兼容和可选 Zen 各自的用法；集成测试矩阵覆盖 AstrBot `v4.30.0`、`v4.30.4`、`v4.30.5` 与 `master`。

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
