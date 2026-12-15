# 验证记录（v0.3.0）

记录 v0.3.0 看板与 Web API 的验证范围、结果与已知边界。环境：Linux 沙箱（Python 3.11.2）+ GitHub Actions（Python 3.12 / AstrBot 4.30.4 & master）+ AstrBot 4.30.4 实机。

## 1. 本地（无 AstrBot 运行时）

| 检查 | 命令 | 结果 |
|---|---|---|
| 代码风格 | `ruff check .` / `ruff format --check .` | 通过 |
| 宿主无关单测 | `python -m pytest tests/test_core.py` | **24 passed** |
| 视图脚本语法 | `node --check views/usage/app.js` | 通过 |
| 桩集成冒烟 | `python smoke_test.py`（临时脚本，不入库） | **9 场景通过** |
| Node DOM 冒烟 | mock 正常/错误 + 7↔30 天 + Go↔Go Plus 切换 | 通过 |
| 发布包校验 | 解包后 metadata/views/schema、core 单测、compileall、静态资源 MIME | 通过 |

- 桩冒烟场景：主流程（同步/白名单/重启/清理）、HTTP 策略（origin/重定向/大小/错误映射/脱敏/`api_get` 数组响应）、逐行容错、清理失败恢复、冷启动去重、同名外部 source 保护、`/usage` 页面（缓存/400/502/路由清理）、dashboard 聚合（额度/账户/模型/7-30 天/预算/缓存/刷新）、直接配置模型行（无需 `initialize()`）。
- Node DOM 冒烟用最小 DOM shim 执行 `views/usage/app.js`（mock 数据），断言额度卡、统计、柱状图、Top 模型、模型卡、预算卡、账户 chips、状态点、错误态与 localStorage 切换；仅本地验证，不随仓库发布。

## 2. CI（GitHub Actions，`ci.yml`）

PR #2（`feat/usage-dashboard` → `main`，含功能与文档两个提交）全部通过：

| Job | 内容 | 结果 |
|---|---|---|
| unit (py3.11 / py3.12) | `ruff check`、`ruff format --check`、`node --check views/usage/app.js`、24 core tests | ✅ |
| integration (AstrBot v4.30.4) | 安装 AstrBot 依赖并运行 `pytest tests`（41 tests = 24 core + 17 host） | ✅ |
| integration (AstrBot master) | 同上，检测上游 API 漂移 | ✅ |
| Sourcery review | 自动代码审查 | ✅ |

- 首轮 CI 失败过一次：`test_dashboard_api` 未在宿主配置中播种 Go 模型行，真实宿主下 `models.items` 为空（桩冒烟因走 `initialize()` 未暴露）。已改为直接播种 source/model 行，并补桩冒烟场景；修复后全部通过。
- host 测试覆盖：路由注册/注销、`/dashboard` 聚合、缓存与 `refresh=1`、`range=7d/30d`、缺 scope 降级、缺 Key、`api_get` 数组响应、`usage` 页面、以及既有的同步/白名单/冷启动/清理失败/外部 source 保护。

## 3. AstrBot 4.30.4 实机

- 用户环境（Docker，AstrBot 4.30.4）装载并打开「OpenCode Go 额度」页面：浅色主题、侧栏/插件页路由、模型月额度卡片、`免费` / `地区受限` / `训练数据` / `零数据保留` 标签、Go/Go Plus/Go Teams 切换与工作区信息均正常渲染。
- 实机发现预算接口问题：`/console/api/v2/budget-policies` 返回 JSON 数组，被 `api_get()` 的 dict 校验误判为"目录格式异常"；已修复并纳入回归测试（本版本包含）。
- 真实宿主集成测试在本地沙箱无法执行（AstrBot 4.30.4 要求 Python ≥3.12，本地为 3.11），由 CI 的 v4.30.4 / master 矩阵覆盖。

## 4. 未覆盖 / 已知边界

- 看板不显示公开 API 不可得项：单模型预计调用次数、余额/发票、订阅计划等级。
- 预算已用为近似值：按导出 `cost_usd` 聚合（Go 订阅内可能为 `$0`）；每日预算按今日汇总近似；`models` 选择器仅按模型 ID 匹配；`vendors` / `inputPriceAtLeast` 选择器不估算；标签受众需 `members:read` 且成员数 ≤ 1000。
- 视图文案目前仅中文；AstrBot 多用户 Dashboard 场景下看板展示聚合用量与成员显示名，部署方需自行控制 Dashboard 访问权限。
- 未做真实付费流的端到端测试（避免产生真实扣费）；上游错误通过桩与错误码映射测试覆盖。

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
