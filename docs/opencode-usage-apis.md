# OpenCode 用量与额度接口参考

本文档整理本插件 WebUI 额度看板所依赖的 OpenCode 官方接口、字段、权限与边界，供维护者对照官方文档排障或扩展功能。

- 调研基准：OpenCode 官方文档（Console / Go / Models / Inference / Usage export / Budget policies / Management）、公开 Console API 索引与 OpenAPI（`/console/api/v2`、`/console/api/v2/openapi.json`）、Console 更新日志，以及公开模型目录实测（2026-12）。
- 官方文档与线上行为可能变化；若接口返回结构变化，以官方文档与实测为准，并更新本文件与 `core.py` 解析逻辑。

## 1. 接口总览

| 接口 | 用途 | 认证 / 权限 | 本插件使用情况 |
|---|---|---|---|
| `GET https://opencode.ai/inference/go/v1/usage` | Go 额度窗口（5h / 每周 / 每月） | Go Key（个人或 service account；Go Teams 任意成员 Key） | ✅ 额度窗口（30 s 缓存） |
| `GET https://opencode.ai/inference/go/v1/models` | Go 模型目录 + 月额度/数据策略元数据 | 公开（可带 Key；本插件不带 Key 调用） | ✅ 模型月额度（1 h 缓存） |
| `GET https://opencode.ai/console/api/v2/usage/export` | 工作区用量 CSV（按天/成员/模型/成本） | `usage:read`；所有者/管理员个人 Key 或 service account Key | ✅ 用量概览 + 预算聚合（5 min 缓存，固定 `range=90d`） |
| `GET https://opencode.ai/console/api/v2/me` | 工作区、Key 类型、角色、scopes | 任意有效 Key | ✅ 工作区信息 + 权限判定（5 min 缓存） |
| `GET https://opencode.ai/console/api/v2/budget-policies` | 预算策略列表 | `budgets:read`；所有者/管理员或 service account | ✅ 预算规则（5 min 缓存） |
| `GET https://opencode.ai/console/api/v2/members` | 成员列表（含标签） | `members:read`；所有者/管理员或 service account | ✅ 仅标签受众预算需要（10 min 缓存，分页上限 1000） |
| `GET https://opencode.ai/console/api/v1/models` | 工作区可用模型目录（插件同步用） | Key；任何成员可读；service account 需 `models:read` | 既有模型同步逻辑 |
| `GET https://opencode.ai/inference/v1/models` | OpenCode Models（Zen）公开目录 | 可选 Key | 未单独使用 |
| `/console/api/v2`、`/console/api/v2/llms.txt`、`/console/api/v2/openapi.json` | 端点索引 / Agent 参考 / OpenAPI 3.1 | 公开 | 排障参考 |

所有接口均为 HTTPS、固定域名 `opencode.ai`；插件请求不跟随重定向并限制响应体大小。

## 2. Go 额度窗口

`GET https://opencode.ai/inference/go/v1/usage`（Bearer Go Key）

```json
{
  "usage": {
    "rolling": { "status": "ok", "percent": 37, "resetsAt": "2026-12-15T19:05:00.000Z" },
    "weekly":  { "status": "ok", "percent": 19, "resetsAt": "2026-12-21T00:00:00.000Z" },
    "monthly": { "status": "ok", "percent": 82, "resetsAt": "2026-12-23T00:00:00.000Z" }
  }
}
```

| 字段 | 含义 |
|---|---|
| `rolling` | 5 小时窗口，上限为月度额度的 20%；从首次使用额度起计 5 小时 |
| `weekly` | 每周窗口，上限为月度额度的 50%；周一 00:00 UTC 重置 |
| `monthly` | 月度窗口，按账单周期重置 |
| `status` | `ok` 或 `rate-limited` |
| `percent` | 已用百分比（0–100） |
| `resetsAt` | ISO 8601 重置时间；5 小时窗口未开始时为"当前时间 + 5 小时" |

- 错误：`401` Key 无效；`403` 不被 Go 订阅覆盖（`EntitlementError`：`OpenCode Go subscription required.`）。
- 官方规则：付费模型共享一个 allowance（Go Teams 每成员独立）；切换模型共用同一额度；达到上限后可继续使用免费模型，或开启 "Use balance" 走余额；决策/嵌入模型按原价、无 Go 折扣。
- 看板展示 5 小时 / 每周 / 每月百分比、重置倒计时、`已限流` 标记，并在标题 tooltip 中注明上述窗口规则。

## 3. Go 模型目录与月额度

`GET https://opencode.ai/inference/go/v1/models` → OpenAI list 形状；Go 模型额外带 `go` 字段：

| 字段 | 含义 |
|---|---|
| `go.monthly_usage` | 各计划的月度额度上限（美元）：`go` / `go-plus` / `go-teams`；免费模型为 `null` |
| `go.training` | 是否用请求数据训练 |
| `go.zdr` | 是否零数据保留 |
| `go.limited_regions` | 是否在部分地区不可用 |
| `go.featured` | 官方推荐模型（实测存在） |
| `cost` | 标价（含 `text.input/output.price`、`multipliers` 高峰倍率、`overrides` 长上下文阶梯） |
| `limit` / `capabilities` / `api` | 上下文/输出、工具/推理能力、协议 |

- 示例（2026-12 实测）：`deepseek-v4.1-flash` → `{"go":100,"go-plus":200,"go-teams":105}`；`gpt-6-luna` → `{"go":15,"go-plus":60,"go-teams":20}`；免费模型（`beam-contributor`、`subq-savant-1.4-free` 等）→ `monthly_usage: null`。
- 月额度含义：如果整个月只用该模型，计划覆盖的消费金额；实际按共享 allowance 计算。
- 订阅计划等级（Go / Go Plus / Go Teams）**不从公开 API 返回**；看板提供计划切换，按所选计划展示 `monthly_usage`。
- 只有目录中明确给出 `go.monthly_usage: null` 的模型才标为免费；目录缺失或缺少 `go` 字段时，月额度/数据策略/工具能力按**未知**展示（`—` / `目录未找到`），不推断为免费或不支持工具。
- 公开目录元数据缓存 1 小时，但每次请求都会与**当前**配置的模型行即时合并，因此原生面板增删/启停模型无需等待缓存过期。
- 免费模型不占额度，但可能受地区或隐私设置限制（如 Beam 对中国等地区不可用；部分模型需开启训练数据授权）。
- 模型卡片的输入/输出价为基础标价，不含高峰时段倍率与长上下文阶梯。

## 4. 用量导出 CSV

`GET https://opencode.ai/console/api/v2/usage/export?range=7d|30d|90d[&user_id=...]`

- 认证：`Authorization: Bearer oc_sk_...`；需要 `usage:read`（Read only / Full access 预设自带；Custom 需勾选 `Usage: Read`；Models only 无）。
- 仅**所有者/管理员个人 Key** 或 **service account Key** 可读；普通成员 Key 返回 `403`。
- `range`：`7d` / `30d` / `90d`；按 UTC 整日计，**包含今天**；无用量日期无行；每日汇总可能滞后约 1 分钟；最多 90 天。
- `user_id`（可选）：按成员 ID（`user_...`）或 service account ID（`svcacct_...`）过滤；本插件不传，聚合整个工作区。
- 响应：`text/csv; charset=utf-8`、`Content-Disposition: attachment`、`Cache-Control: private, no-store`，最新日期在前；格式异常/未就绪分别返回 `400`/`503`，限流 `429`（`Retry-After`）。

列：

| 列 | 含义 |
|---|---|
| `day` | UTC 日期 `YYYY-MM-DD` |
| `user_type` / `user_id` / `user_name` | `member` 或 `service_account` 及显示名 |
| `provider` / `model` | 供应该请求的 provider 与模型 ID |
| `requests` | 请求数 |
| `input_tokens` / `output_tokens` | 输入/输出 token |
| `cache_read_tokens` / `cache_write_5m_tokens` / `cache_write_1h_tokens` | 缓存读写 token |
| `cost_micro_cents` / `cost_usd` | 成本（1 USD = 100,000,000 micro-cents；`cost_usd` 十进制字符串） |

- 范围包括工作区所有成员的模型请求；免费模型、成员自带 Claude Code/Codex 订阅的请求以 `$0` 计入；不含 web search 等托管服务。
- 本插件固定请求 `range=90d` 并缓存 5 分钟：一次性支撑 7/30 天概览（服务端按 UTC 日切片，补零成每日序列、Top 模型、其他汇总）与预算月度已用。响应流式读取，CSV 上限 16 MB（超限立即中止）；空响应、HTML/JSON 错误页、缺必需列或坏行会标记为导出不可用，不会被当作 0 用量。`cache_read_tokens` 与 `cache_write_*` 在看板中分别汇总展示。

## 5. 工作区、凭证与权限

`GET https://opencode.ai/console/api/v2/me`（任意有效 Key）

- `workspace {id, name}`、`credential {kind: service_key|personal_key|session, service_account?, member?, key_id, key_prefix, expires_at}`、`effective_role`、`permissions`（`all` / `read` / `restricted`）、`scopes`（由预设与勾选解析出的完整列表）、`links`。
- 插件仅保留 workspace 名称、凭证类型/标签与角色用于页头；**不**返回或展示 Key 所有者邮箱、Key 前缀、workspace ID。
- 插件用 `scopes` 判定 `usage:read`、`budgets:read`、`members:read`：缺少时**直接跳过**对应上游请求并展示原因，而不是发请求后再报 403；`/me` 不可用时退化为按请求结果处理。

Key 权限预设（官方说明）：

| 预设 | 能力 |
|---|---|
| `Models only` | 只能列模型和调用模型；无 `usage:read` / `budgets:read` |
| `Read only` | 可读所有资源（含用量、预算、成员），但不能调用模型 |
| `Full access` | 成员/服务账号全部能力；管理写操作仍建议用 Custom 显式勾选 |
| `Custom` | 按资源勾选；用量看板需 `Usage: Read`、`Budgets: Read`，标签受众预算需 `Members: Read` |

- `Models only` 的 Key 仍可读额度窗口（Go usage）与模型月额度（公开目录），因此看板主要区块可用，只隐藏用量概览/预算。

## 6. 成员（标签受众预算）

`GET https://opencode.ai/console/api/v2/members?limit=100&cursor=...`（`members:read`）

- 返回 `{items: [{id, email, name, role, status, tags, managed_tags, joined_at}], total, next_cursor}`。
- 插件只读取 `id` / `name` / `tags`，用于匹配 `only` / `except` 标签受众并显示"最高消耗对象"。
- 分页上限 1000 人（10 页 × 100）；超过时抛错降级：成员标签不可用 → 标签受众预算显示原因，其它预算照常计算，不会静默截断。

## 7. 预算策略

`GET https://opencode.ai/console/api/v2/budget-policies`（`budgets:read`；写操作需 `budgets:write`）

- 响应为**JSON 数组**（本插件同时兼容 `{items: [...]}`）：

```json
[{
  "id": "pol_...",
  "audience": { "mode": "only", "tags": ["platform"] },
  "rules": [{
    "id": "rule_...",
    "kind": "budget",
    "limitDollars": 100,
    "period": "month",
    "scope": "each",
    "per": "set",
    "selector": { "models": [{"connectionID": "conn_...", "modelID": "deepseek-v4.1-flash"}] },
    "note": "...",
    "endsAt": "2026-12-31T00:00:00.000Z"
  }],
  "createdAt": "...", "updatedAt": "..."
}]
```

- **列表只返回规则配置，不返回已花金额**；Console UI 的已用/剩余由服务端按用量导出聚合。本插件同样用导出 CSV 近似。
- `audience.mode`：`workspace`（整个工作区，合并上限）、`everyone`（所有成员）、`only`/`except`（按成员标签；服务账号不在内）、`members`/`except-members`（指定成员 ID）、`all-service-accounts`、`service-accounts`/`except-service-accounts`。
- `scope`：`combined`（合并上限）或 `each`（每个对象独立上限）；`per`：`set`（整套匹配消费合计）或 `model`（每个匹配模型单独上限）。
- `selector`（可选）：`models`（连接 + 模型 ID）、`vendors`、`inputPriceAtLeast`、`includeUnknownPrice`。
- `period`：`month`（UTC 自然月，1 日重置）或 `day`（UTC 自然日；官方从保存时开始计数，日汇总只能近似）。
- `endsAt`：之后不再生效；已过期的策略仍会出现在列表中（本插件标记"已过期"）。带时间戳的值按该时刻失效（`now >= endsAt`）；裸日期 `YYYY-MM-DD` 按官方语义在整个 UTC 当日有效（`today > date` 才过期）。
- 旧版 `/api/v2/budgets/members`（含 monthly spend）已弃用，本插件不调用。

本插件的预算聚合口径与降级：

| 情况 | 处理 |
|---|---|
| `combined` + `per: set` | 已用 = 匹配行合计；占比 = 已用 / 上限 |
| `each` + `per: set` | 按 `user_id` 分组，取最高对象作为进度；同时显示对象数与对象名 |
| `per: model` | 按模型（或 模型×成员）分组，取最高模型作为进度 |
| `only`/`except` 标签 | 需要 `members:read`；成员分页超限、权限不足，或用量行中的成员不在当前成员列表时只展示规则并给出具体原因（不会把缺失成员当作"无标签"） |
| 未知/不支持的 `audience.mode` | 明确报告"不支持的受众类型"，不误报为缺少 `members:read` |
| 已过期（`endsAt`） | 保留规则展示并标"已过期"；不计算已用、不显示超预算徽标、不参与状态点 |
| 无 `usage:read` / 导出失败 | 仍获取并展示已授权的预算规则；已用金额标记为未计算并给出原因 |
| `selector.models` | 仅按 `modelID` 匹配（用量导出无连接维度），页面注明近似 |
| `selector.vendors` / `inputPriceAtLeast` | 导出无供应商/价格维度，暂不估算已用，仅展示规则与原因 |
| `period: day` | 用今日汇总近似；注明官方从创建时计数 |
| Go 订阅内用量 | 导出 `cost_usd` 可能为 `$0`（Go 为订阅制）；预算主要约束余额/按量消费，页面与文档注明 |
| 成员 > 1000 | 标签受众预算降级提示原因，其它预算不受影响 |

## 8. 每次请求的用量/额度元数据（非查询接口）

推理响应（OpenAI/Anthropic `usage` 或 Gemini `usageMetadata`）会带：

```json
"usage": {
  "prompt_tokens": 1200, "completion_tokens": 300, "cost": 0.00412,
  "opencode": {
    "billing_source": "balance",
    "list_cost": 0.00412,
    "allowance": 0.00412,
    "tokens": {"input": 1200, "output": 300, "reasoning": 120, "cache_read": 8000, "cache_write_5m": 0, "cache_write_1h": 0}
  }
}
```

- `opencode.allowance`（Go 专用）：该次请求计入 Go 月度额度的美元金额；`billing_source`：`free` / `balance` / `go` / `go-plus` / `byok`；`list_cost`：按标价（含倍率/阶梯）；`estimated`：BYOK 估算标记；`tokens`：计费 token 拆分。
- 插件 Provider 层不向外暴露原始响应 `usage`，因此看板不依赖该字段；用于额度时以 `/inference/go/v1/usage` 为准。

## 9. 发现入口

| URL | 内容 |
|---|---|
| `https://opencode.ai/console/api/v2` | Console API 端点索引（含 access / conditional_access） |
| `https://opencode.ai/console/api/v2/llms.txt` | Agent 参考：端点、scope、错误码 |
| `https://opencode.ai/console/api/v2/openapi.json` | OpenAPI 3.1（`x-required-access`） |
| `https://opencode.ai/inference/go/v1/models` | Go 公开模型目录（含 `go` 元数据） |
| `https://opencode.ai/inference/v1/models` | OpenCode Models 公开目录 |

## 10. 没有公开 API 的看板元素

| Console 元素 | 说明 |
|---|---|
| 单模型"预计可调用次数" | Console Go 页基于典型用量估算，仅 UI；无接口。看板以 `go.monthly_usage`（月度金额）替代，不伪造次数 |
| 余额 / 信用额度 / 自动充值 / 发票 | 仅 Console `Settings › Billing` 与 Activity 卡片；无公开读取 API |
| 订阅计划等级（Go / Go Plus / Go Teams） | `/usage` 与 `/me` 均不返回；看板提供切换查看，不自动推断 |
| 预测 / forecast | Console UI 计算，无接口 |
| "最常用模型" | 无专用接口；由用量导出聚合（本插件 Top 模型） |

## 11. 与插件实现的映射

| 看板区块 | 接口 | 缓存 | 失败/降级 |
|---|---|---|---|
| 额度窗口 | `/inference/go/v1/usage` | 30 s | 401/403/超时 → 显示原因；仍展示模型月额度 |
| 用量概览 | `/usage/export?range=90d` | 5 min | 缺 `usage:read` 跳过；403/429/503 → 原因 |
| 模型月额度 | `/inference/go/v1/models`（公开） | 1 h | 失败 → 区块原因；不阻塞其它区块 |
| 预算 | `/budget-policies` + 用量导出 + `/members` | 5 min / 10 min | 缺 `budgets:read` 跳过；标签受众缺成员标签 → 仅规则 |
| 工作区信息 | `/api/v2/me` | 5 min | 失败 → 仅显示默认标题；其余区块按未知权限尝试并降级 |

- `?range=7d|30d` 只影响概览聚合范围（数据仍来自同一份 90 天导出缓存）；`?refresh=1` 绕过缓存。
- Console API 全局限速 300 次/分钟/账号，缓存避免多人刷新打满；手动刷新为单次显式绕过。
- 各区块缓存（额度/工作区/模型目录/导出/预算/成员）按请求代次与 Key 校验后写入：Key 轮换或并发请求乱序完成时不会把旧工作区数据写进缓存。
- 一次看板聚合固定使用同一个凭据：请求期间 Key 变化时丢弃旧快照并用新 Key 重试一次（再变返回 409），避免工作区 A 的导出与工作区 B 的预算混用。
- `parse_usage_csv`、`summarize_usage`、`budgets_payload` 在 worker 线程执行。每次成功获取导出/预算策略/成员都会生成唯一快照标识；用量汇总按 `(凭据, 导出快照, range, UTC 日期)` 缓存，预算结果按 `(凭据, 导出快照, 策略快照, 成员快照, 是否需要成员, UTC 日期)` 缓存（不使用秒级 `fetched_at` 或可变代次计数器），TTL 取 min(120s, 距下一个 UTC 零点或 endsAt 的秒数)，`refresh=1` 绕过派生缓存。
- 被新快照取代的旧 worker（轮换/并发乱序）仍可把自身快照的结果返回给发起它的请求，但不会写入派生缓存（写入前校验凭据与所有输入快照仍是当前值）；配合请求级凭据固定与重试，不会出现 A 的用量配 B 的预算。
- 看板接口由 AstrBot `plugin` 作用域保护（Dashboard 登录或带 `plugin` 权限的 API Key）；handler 还会拒绝没有调用者身份的请求。AstrBot 4.30 Dashboard 为单管理员账号，无按用户角色，因此已登录用户均视为管理员。
- 预算区块独立于用量导出：只要 Key 有 `budgets:read`，即使没有 `usage:read` 或导出失败也会展示规则（仅未计算已用）；预算请求失败才会整体标记不可用。
- 前端只有显式 `?mock=1` 才使用 mock 数据；缺少页面桥接时报错。请求进行中切换范围/刷新会排队，过期范围的响应不会渲染到新标签下。

## 12. 官方文档链接

- Go（额度、估算、限制、模型、Usage、Privacy）：<https://opencode.ai/docs/console/go/>
- Inference API（认证、端点、Cost/`opencode.allowance`）：<https://opencode.ai/docs/console/api/inference/>
- Models API（Console/Inference 模型列表、Go 字段）：<https://opencode.ai/docs/console/api/models/>
- Usage export API：<https://opencode.ai/docs/console/api/usage-export/>
- Budget policies API：<https://opencode.ai/docs/console/api/budget-policies/>
- Management API（`/api/v2/me`、成员、权限、错误格式）：<https://opencode.ai/docs/console/api/management/>
- Console API 概览：<https://opencode.ai/docs/console/api/>
- Budgets 概念：<https://opencode.ai/docs/console/budgets/>
- Billing（余额/充值/发票，仅 UI）：<https://opencode.ai/docs/console/billing/>
- 更新日志：<https://opencode.ai/console/changelog/activity>、<https://opencode.ai/console/changelog/subscription-usage>、<https://opencode.ai/console/changelog/budgets-in-policies>
