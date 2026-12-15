# 验证记录（v0.3.0）

记录 v0.3.0 看板与 Web API 的验证范围、结果与已知边界。环境：Linux 沙箱（Python 3.11.2）+ GitHub Actions（Python 3.12 / AstrBot 4.30.4 & master）+ AstrBot 4.30.4 实机。

## 1. 本地（无 AstrBot 运行时）

| 检查 | 命令 | 结果 |
|---|---|---|
| 代码风格 | `ruff check .` / `ruff format --check .` | 通过 |
| 宿主无关单测 | `python -m pytest tests/test_core.py` | **25 passed** |
| 视图脚本语法 | `node --check views/usage/app.js` | 通过 |
| 视图行为检查 | 临时 Node DOM shim（mock / 无桥接 / 范围竞态 / 过期预算 / 缓存标签 / 未知模型） | 通过 |
| 发布包校验 | 解包后 metadata/views/schema、core 单测、compileall、静态资源 MIME | 通过 |

- `test_core.py` 覆盖：CSV 严格解析（空响应/HTML/缺列/坏行/成本回退）、汇总与缓存读/写拆分、Go 模型元数据与未知字段、账户最小化（不含邮箱/前缀/workspace ID）与 scope 判定、成员、预算（`combined`/`each`/`per: model`、标签受众、每日近似、过期时间戳/裸日期、未知受众、成员缺失、无导出配置态）。
- 视图行为检查用最小 DOM shim 执行 `views/usage/app.js`（临时脚本，不随仓库发布）：验证显式 mock 才启用、无桥接报错、请求中切换范围排队且不渲染过期响应、过期预算不改变状态点、缓存读/写标签、未知模型显示 `—`/`目录未找到`。

## 2. CI（GitHub Actions，`ci.yml`）

PR #2（`feat/usage-dashboard` → `main`）全部通过：

| Job | 内容 | 结果 |
|---|---|---|
| unit (py3.11 / py3.12) | `ruff check`、`ruff format --check`、`node --check views/usage/app.js`、24 core tests | ✅ |
| integration (AstrBot v4.30.4) | 安装 AstrBot 依赖并运行 `pytest tests`（**51 tests** = 25 core + 26 host） | ✅ |
| integration (AstrBot master) | 同上，检测上游 API 漂移 | ✅ |
| bot review | Sourcery / Codex 自动审查（首轮 25 条 + 复评 2 条 + 再评 2 条，共 29 条均已逐条修复/回复/解决） | ✅ |

**评审反馈轮**：
- 首轮 25 条未解决评论（Codex 9 条、Sourcery 16 条）全部处理，覆盖授权与 PII 最小化、CSV 流式限制与格式校验、缓存代次/Key 竞态、模型目录缓存与本地配置合并、预算过期/未知受众/成员缺失/无导出、路由所有权与回滚、前端范围竞态与 mock 兜底、缓存标签、未知模型元数据及测试加固。
- 第二轮 Codex 2 条（凭据固定、聚合卸载）也已修复：整个聚合固定同一 Key（变化时重试/409）、解析与聚合移入 worker 线程并缓存派生结果（TTL 受 UTC 零点与 `endsAt` 限制）；新增凭据轮换一致性测试、事件循环不阻塞测试与 `budget_next_boundary` 单测。
- 第三轮 Codex 2 条（派生缓存键绑定）也已修复：每次成功获取导出/策略/成员生成唯一快照标识，汇总/预算派生缓存以凭据 + 实际输入快照为键（不再依赖秒级 `fetched_at` 或可变代次计数器）；写入前校验所有输入快照仍为当前值，被取代的旧 worker 不会回填缓存。新增同秒跨 Key 汇总隔离与旧策略 worker 拒绝回填测试。

- 首轮 CI 曾失败一次：`test_dashboard_api` 未在宿主配置中播种 Go 模型行，真实宿主下 `models.items` 为空（桩冒烟因走 `initialize()` 未暴露）。已改为直接播种 source/model 行，并补桩冒烟场景；修复后通过（该临时桩脚本已清理，host 测试保留）。

## 3. AstrBot 4.30.4 实机

- 用户环境（Docker，AstrBot 4.30.4）装载并打开「OpenCode Go 额度」页面：浅色主题、侧栏/插件页路由、模型月额度卡片、`免费` / `地区受限` / `训练数据` / `零数据保留` 标签、Go/Go Plus/Go Teams 切换与工作区信息均正常渲染。
- 实机发现预算接口问题：`/console/api/v2/budget-policies` 返回 JSON 数组，被 `api_get()` 的 dict 校验误判为"目录格式异常"；已修复并纳入回归测试。
- 真实宿主集成测试在本地沙箱无法执行（AstrBot 4.30.4 要求 Python ≥3.12，本地为 3.11），由 CI 的 v4.30.4 / master 矩阵覆盖。

## 4. 已知边界

- 看板不显示公开 API 不可得项：单模型预计调用次数、余额/发票、订阅计划等级。
- 预算已用为近似值：按导出 `cost_usd` 聚合（Go 订阅内可能为 `$0`）；每日预算按今日汇总近似；`models` 选择器仅按模型 ID 匹配；`vendors` / `inputPriceAtLeast` 选择器不估算；标签受众需 `members:read` 且成员数 ≤ 1000；过期规则仅展示、不计入进度/告警。
- 看板由 AstrBot `plugin` 作用域保护（Dashboard 登录或带 `plugin` 权限的 API Key）；AstrBot 4.30 Dashboard 为单管理员账号，无按用户角色，已登录用户均视为管理员；页面展示聚合用量/预算与成员显示名，不含 Key 所有者邮箱/前缀/workspace ID。共享 Dashboard 或 API Key 的部署需自行控制访问。
- 视图文案目前仅中文；未做真实付费流的端到端测试（避免产生真实扣费）；上游错误通过桩与错误码映射测试覆盖。

## 5. 复现

```bash
# 单元测试（无需 AstrBot，Python 3.10+）
pip install ruff pytest
ruff check . && ruff format --check .
node --check views/usage/app.js
python -m pytest tests/test_core.py

# 集成测试（Python 3.12+，AstrBot 4.30.x 源码加入 PYTHONPATH）
python -m pytest tests

# 视图本地预览（mock 数据）
cd views/usage && python3 -m http.server
# 打开 http://127.0.0.1:8000/index.html?mock=1 （?mock=error 看错误态）
```
