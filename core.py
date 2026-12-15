"""Pure configuration and request policy for OpenCode's documented API.

This module deliberately imports only the standard library: it is the part of
the plugin covered by fast, host-independent unit tests.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone

OWNER = "IOmoyu/astrbot_plugin_opencode_provider"
PLUGIN_NAME = "astrbot_plugin_opencode_provider"
ADAPTER = "iomoyu_opencode_provider_chat"
PLUGIN_VERSION = "0.3.0"
USER_AGENT = f"astrbot-opencode-provider/{PLUGIN_VERSION}"

BASES = {
    "go": "https://opencode.ai/inference/go/openai/v1",
    "zen": "https://opencode.ai/inference/openai/v1",
}
CATALOG = "https://opencode.ai/console/api/v1/models"
USAGE = "https://opencode.ai/inference/go/v1/usage"
GO_MODELS = "https://opencode.ai/inference/go/v1/models"
CONSOLE_ME = "https://opencode.ai/console/api/v2/me"
CONSOLE_MEMBERS = "https://opencode.ai/console/api/v2/members"
CONSOLE_USAGE_EXPORT = "https://opencode.ai/console/api/v2/usage/export"
CONSOLE_BUDGET_POLICIES = "https://opencode.ai/console/api/v2/budget-policies"

SOURCE_IDS = {"go": "OpenCode Go", "zen": "OpenCode Zen"}

#: Ranges supported by the Console usage export endpoint (UTC days incl. today).
USAGE_RANGE_DAYS = {"7d": 7, "30d": 30}
#: Plan keys found in each Go model's ``go.monthly_usage`` mapping.
GO_PLAN_KEYS = ("go", "go-plus", "go-teams")

#: Window order/labels used by the WebUI quota dashboard.
USAGE_WINDOWS = (
    ("rolling", "5 小时"),
    ("weekly", "每周"),
    ("monthly", "每月"),
)

MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")

#: Version of the on-disk state schema written by ``main.py``.
STATE_VERSION = 2
#: Number of hex characters of the per-install session salt.
SALT_BYTES = 32


def _provider_models(payload: object, plan: str) -> dict[str, Mapping]:
    """Return the validated ``models`` mapping for one OpenCode provider."""
    if not isinstance(payload, Mapping):
        raise ValueError("unexpected model catalog")
    provider_id = "opencode-go" if plan == "go" else "opencode"
    provider = payload.get(provider_id, {})
    if not isinstance(provider, Mapping):
        raise ValueError("unexpected model catalog")
    models = provider.get("models", {})
    if not isinstance(models, Mapping):
        raise ValueError("unexpected model catalog")
    return {name: item for name, item in models.items() if isinstance(name, str)}


def _chat_models(payload: object, plan: str) -> dict[str, Mapping]:
    """Return the chat-only models with a safe-to-forward model id."""
    return {
        name: item
        for name, item in _provider_models(payload, plan).items()
        if MODEL_ID.fullmatch(name) is not None
        and isinstance(item, Mapping)
        and item.get("type") == "chat"
    }


def _is_paid(model: Mapping) -> bool:
    """Whether a Zen model declares a positive text price in the catalog."""
    cost = model.get("cost", {})
    if not isinstance(cost, Mapping):
        return False
    text = cost.get("text", {})
    if not isinstance(text, Mapping):
        return False
    for side in ("input", "output"):
        price = text.get(side, {})
        if not isinstance(price, Mapping):
            continue
        value = price.get("price")
        # bool is an int subclass; a JSON `true` must not count as a price.
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    return False


def available_models(payload, plan, selected=(), *, allow_free=False):
    """Return the sorted model ids this plugin may expose for ``plan``.

    ``selected`` is an optional user whitelist; ``allow_free`` opts Zen into
    models that are free or have no explicit price (off by default, because
    free-tier chat models are documented to be OpenCode-client only).
    """
    if plan not in BASES:
        raise ValueError("invalid plan")
    wanted = (
        {m for m in selected if isinstance(m, str)}
        if isinstance(selected, (list, tuple, set))
        else set()
    )
    result = []
    for name, item in _chat_models(payload, plan).items():
        if wanted and name not in wanted:
            continue
        if plan == "zen" and not allow_free and (name.endswith("-free") or not _is_paid(item)):
            continue
        result.append(name)
    return sorted(result)


def selection_report(payload, plan, selected, *, allow_free=False):
    """Classify an explicit whitelist against the catalog.

    Returns ``{"valid": [...], "unknown": [...], "filtered": [...]}`` so the
    caller can refuse an entirely unusable whitelist *before* deleting any
    provider row, and can report partial problems precisely.
    """
    if plan not in BASES:
        raise ValueError("invalid plan")
    offered = _chat_models(payload, plan)
    wanted = sorted({m for m in selected if isinstance(m, str)})
    unknown = [m for m in wanted if m not in offered]
    valid = available_models(payload, plan, wanted, allow_free=allow_free)
    valid_set = set(valid)
    filtered = [m for m in wanted if m in offered and m not in valid_set]
    return {"valid": valid, "unknown": unknown, "filtered": filtered}


def make_config(plan, model):
    if plan not in BASES or not MODEL_ID.fullmatch(model):
        raise ValueError("invalid model or plan")
    token = hashlib.sha256(model.encode()).hexdigest()[:10]
    return {
        "id": f"oc-provider-{plan}-{model.replace('/', '-')}-{token}",
        "provider": "opencode",
        "type": ADAPTER,
        "provider_type": "chat_completion",
        "enable": True,
        "model": model,
        "key": [],
        "api_base": BASES[plan],
        "timeout": 120,
        "proxy": "",
        "custom_headers": {"User-Agent": USER_AGENT},
        "oc_provider_owner": OWNER,
        "oc_provider_plan": plan,
    }


def make_source(plan):
    if plan not in BASES:
        raise ValueError("invalid plan")
    return {
        "id": SOURCE_IDS[plan],
        "provider": "opencode",
        "type": ADAPTER,
        "provider_type": "chat_completion",
        "key": [],
        "api_base": BASES[plan],
        "timeout": 120,
        "proxy": "",
        "oc_provider_owner": OWNER,
        "oc_provider_plan": plan,
    }


def source_owned(config):
    return (
        isinstance(config, Mapping)
        and config.get("type") == ADAPTER
        and config.get("oc_provider_owner") == OWNER
        and config.get("oc_provider_plan") in SOURCE_IDS
        and config.get("id") == SOURCE_IDS[config["oc_provider_plan"]]
        and config.get("api_base") == BASES[config["oc_provider_plan"]]
    )


def linked_model(config, source):
    """Recognize native model rows by their reference to a validated owned source."""
    return (
        source_owned(source)
        and isinstance(config, Mapping)
        and config.get("provider_source_id") == source["id"]
        and isinstance(config.get("model"), str)
        and MODEL_ID.fullmatch(config["model"]) is not None
    )


def native_model(plan, model, *, provider_id=None, enable=True):
    """Use the v0.1.0 IDs by default so existing profile model selections survive."""
    old = make_config(plan, model)
    return {
        "id": provider_id or old["id"],
        "provider_source_id": SOURCE_IDS[plan],
        "model": model,
        "enable": enable,
        "modalities": ["text", "tool_use"],
        "custom_extra_body": {},
    }


def runtime_plan(config):
    """A source-list probe, a legacy generated row, or a native merged model."""
    if source_owned(config) or owned(config):
        return config["oc_provider_plan"]
    if not isinstance(config, Mapping):
        return None
    plan = config.get("oc_provider_plan")
    if (
        plan in SOURCE_IDS
        and config.get("type") == ADAPTER
        and config.get("oc_provider_owner") == OWNER
        and config.get("provider_source_id") == SOURCE_IDS[plan]
        and config.get("api_base") == BASES[plan]
        and isinstance(config.get("model"), str)
        and MODEL_ID.fullmatch(config["model"]) is not None
    ):
        return plan
    return None


def owned(config):
    return (
        isinstance(config, Mapping)
        and config.get("type") == ADAPTER
        and config.get("oc_provider_owner") == OWNER
        and config.get("oc_provider_plan") in BASES
        and config.get("api_base") == BASES[config["oc_provider_plan"]]
        and isinstance(config.get("model"), str)
        and MODEL_ID.fullmatch(config["model"]) is not None
        and config.get("id") == make_config(config["oc_provider_plan"], config["model"])["id"]
    )


def session_id(conversation, fallback, salt):
    """Return the pseudonymous ``x-opencode-session`` value.

    A per-install random salt keeps the identifier stable per conversation but
    not guessable (and not comparable across installations), which a plain
    SHA-256 of a conversation id would not guarantee.
    """
    key = salt.encode("utf-8") if isinstance(salt, str) else salt
    if not key:
        raise ValueError("session salt must not be empty")
    material = (conversation or fallback or "").encode("utf-8")
    return "astrbot-" + hmac.new(key, material, hashlib.sha256).hexdigest()[:32]


def usage_text(data):
    u = data.get("usage") if isinstance(data, Mapping) else None
    if not isinstance(u, Mapping):
        return "未返回用量窗口，请在 OpenCode Console 查看。"
    rows = []
    for name, label in (("rolling", "5小时"), ("weekly", "本周"), ("monthly", "本月")):
        value = u.get(name)
        if not isinstance(value, Mapping):
            continue
        pct = value.get("percent")
        if not (isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct <= 100):
            continue
        status = "（已限流）" if value.get("status") == "rate-limited" else ""
        reset = value.get("resetsAt")
        suffix = f" · 重置 {reset}" if isinstance(reset, str) else ""
        rows.append(f"{label}：已用 {pct:.0f}%{status}{suffix}")
    return "\n".join(rows) or "未返回有效用量窗口。"


def usage_payload(data):
    """Normalize the OpenCode Go usage response for the WebUI dashboard.

    Returns ``{"windows": [...], "usable": bool}`` where each window carries
    ``key``, ``label``, ``percent``, ``status``, ``rate_limited`` and
    ``resets_at``.  Only the documented percentage windows are exposed; model
    level remaining-call estimates are not part of the public usage API.
    """
    if not isinstance(data, Mapping):
        raise ValueError("unexpected usage payload")
    usage = data.get("usage")
    windows = []
    if isinstance(usage, Mapping):
        for key, label in USAGE_WINDOWS:
            value = usage.get(key)
            if not isinstance(value, Mapping):
                continue
            pct = value.get("percent")
            if not (
                isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct <= 100
            ):
                continue
            status = value.get("status")
            reset = value.get("resetsAt")
            windows.append(
                {
                    "key": key,
                    "label": label,
                    "percent": round(float(pct), 1),
                    "status": status if isinstance(status, str) else "unknown",
                    "rate_limited": status == "rate-limited",
                    "resets_at": reset if isinstance(reset, str) else None,
                }
            )
    return {"windows": windows, "usable": bool(windows)}


# --------------------------------------------------------------------------
# WebUI dashboard helpers (pure, host independent)
# --------------------------------------------------------------------------

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _utc_date(value=None) -> date:
    if value is None:
        return datetime.now(timezone.utc).date()
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise ValueError("invalid date")


def _empty_totals() -> dict:
    return {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_tokens": 0,
        "cost_usd": 0.0,
    }


def _csv_int(row: Mapping, key: str) -> int:
    try:
        return int(float(row.get(key, "") or 0))
    except (TypeError, ValueError):
        return 0


def _csv_float(row: Mapping, key: str) -> float:
    try:
        return float(row.get(key, "") or 0)
    except (TypeError, ValueError):
        return 0.0


def parse_usage_csv(text) -> list[dict]:
    """Parse the CSV returned by ``GET /console/api/v2/usage/export``.

    Tolerates a BOM and whitespace around header names; malformed rows are
    skipped instead of failing the whole dashboard.
    """
    if not isinstance(text, str):
        raise ValueError("unexpected usage export")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []
    rows: list[dict] = []
    for raw in reader:
        if not isinstance(raw, dict):
            continue
        norm = {
            str(k).strip(): (v.strip() if isinstance(v, str) else "")
            for k, v in raw.items()
            if k is not None
        }
        day = norm.get("day", "")
        if not _DATE_RE.fullmatch(day):
            continue

        cost = _csv_float(norm, "cost_usd")
        if cost == 0:
            micro = _csv_int(norm, "cost_micro_cents")
            if micro:
                cost = micro / 100_000_000
        rows.append(
            {
                "day": day,
                "user_type": norm.get("user_type", ""),
                "user_id": norm.get("user_id", ""),
                "user_name": norm.get("user_name", ""),
                "provider": norm.get("provider", ""),
                "model": norm.get("model", ""),
                "requests": _csv_int(norm, "requests"),
                "input_tokens": _csv_int(norm, "input_tokens"),
                "output_tokens": _csv_int(norm, "output_tokens"),
                "cache_read_tokens": _csv_int(norm, "cache_read_tokens"),
                "cache_write_tokens": _csv_int(norm, "cache_write_5m_tokens")
                + _csv_int(norm, "cache_write_1h_tokens"),
                "cache_tokens": _csv_int(norm, "cache_read_tokens")
                + _csv_int(norm, "cache_write_5m_tokens")
                + _csv_int(norm, "cache_write_1h_tokens"),
                "cost_usd": cost,
            }
        )
    return rows


def summarize_usage(rows, range_key="7d", today=None) -> dict:
    """Aggregate usage rows into daily series, totals and top models."""
    if range_key not in USAGE_RANGE_DAYS:
        raise ValueError("invalid range")
    if not isinstance(rows, list):
        raise ValueError("unexpected usage rows")
    end = _utc_date(today)
    start = end - timedelta(days=USAGE_RANGE_DAYS[range_key] - 1)
    start_str, end_str = start.isoformat(), end.isoformat()

    daily: dict[str, dict] = {}
    for offset in range(USAGE_RANGE_DAYS[range_key]):
        day = (start + timedelta(days=offset)).isoformat()
        daily[day] = {"day": day, **_empty_totals()}
    totals = _empty_totals()
    models: dict[tuple[str, str], dict] = {}

    for row in rows:
        if not isinstance(row, Mapping):
            continue
        day = row.get("day")
        if not isinstance(day, str) or not (start_str <= day <= end_str):
            continue
        bucket = daily.get(day)
        if bucket is None:
            continue
        try:
            cost = float(row.get("cost_usd") or 0.0)
            req = int(row.get("requests") or 0)
            inp = int(row.get("input_tokens") or 0)
            out = int(row.get("output_tokens") or 0)
            cache = int(row.get("cache_tokens") or 0)
        except (TypeError, ValueError):
            continue
        for target in (bucket, totals):
            target["requests"] += req
            target["input_tokens"] += inp
            target["output_tokens"] += out
            target["cache_tokens"] += cache
            target["cost_usd"] += cost
        key = (str(row.get("provider") or ""), str(row.get("model") or ""))
        model = models.get(key)
        if model is None:
            model = {"provider": key[0], "model": key[1], **_empty_totals()}
            models[key] = model
        model["requests"] += req
        model["input_tokens"] += inp
        model["output_tokens"] += out
        model["cache_tokens"] += cache
        model["cost_usd"] += cost

    for item in [totals, *daily.values(), *models.values()]:
        item["cost_usd"] = round(item["cost_usd"], 6)

    total_cost = totals["cost_usd"]
    total_requests = totals["requests"]
    ranked = sorted(
        models.values(),
        key=lambda m: (-m["cost_usd"], -m["requests"], m["model"]),
    )
    top = ranked[:8]
    for model in top:
        if total_cost > 0:
            model["share"] = round(model["cost_usd"] / total_cost, 4)
            model["share_basis"] = "cost"
        elif total_requests > 0:
            model["share"] = round(model["requests"] / total_requests, 4)
            model["share_basis"] = "requests"
        else:
            model["share"] = 0.0
            model["share_basis"] = "requests"
    rest = ranked[len(top) :]
    other = {
        "count": len(rest),
        "requests": sum(m["requests"] for m in rest),
        "cost_usd": round(sum(m["cost_usd"] for m in rest), 6),
    }
    return {
        "range": range_key,
        "from": start_str,
        "to": end_str,
        "days": [
            daily[(start + timedelta(days=i)).isoformat()]
            for i in range(USAGE_RANGE_DAYS[range_key])
        ],
        "totals": totals,
        "top_models": top,
        "other": other,
    }


def go_models_payload(data, configured=()) -> dict:
    """Attach Go quota/privacy metadata to the models configured for Go."""
    if not isinstance(data, Mapping):
        raise ValueError("unexpected model catalog")
    raw_items = data.get("data")
    if not isinstance(raw_items, list):
        raise ValueError("unexpected model catalog")
    catalog: dict[str, Mapping] = {}
    for item in raw_items:
        if isinstance(item, Mapping) and isinstance(item.get("id"), str):
            catalog[item["id"]] = item

    chat_items = [i for i in catalog.values() if i.get("type") == "chat"]
    free_total = sum(
        1
        for i in chat_items
        if not isinstance(
            (i.get("go") or {}).get("monthly_usage") if isinstance(i.get("go"), Mapping) else None,
            Mapping,
        )
    )

    def _price(text_cost: Mapping, side: str):
        node = text_cost.get(side)
        if isinstance(node, Mapping):
            value = node.get("price")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return round(float(value), 4)
        return None

    items = []
    for entry in configured:
        if not isinstance(entry, Mapping):
            continue
        model = entry.get("model")
        if not isinstance(model, str) or not model:
            continue
        raw = catalog.get(model) or {}
        go = raw.get("go") if isinstance(raw.get("go"), Mapping) else {}
        monthly_raw = go.get("monthly_usage")
        monthly = None
        if isinstance(monthly_raw, Mapping):
            parsed = {
                key: round(float(value), 2)
                for key, value in monthly_raw.items()
                if key in GO_PLAN_KEYS
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            }
            monthly = parsed or None
        limits = raw.get("limit") if isinstance(raw.get("limit"), Mapping) else {}
        caps = raw.get("capabilities") if isinstance(raw.get("capabilities"), Mapping) else {}
        tools = caps.get("tools") if isinstance(caps.get("tools"), Mapping) else {}
        cost = raw.get("cost") if isinstance(raw.get("cost"), Mapping) else {}
        text_cost = cost.get("text") if isinstance(cost.get("text"), Mapping) else {}
        items.append(
            {
                "id": model,
                "name": raw.get("name")
                if isinstance(raw.get("name"), str) and raw.get("name")
                else model,
                "enabled": bool(entry.get("enable", True)),
                "known": bool(raw),
                "free": monthly is None,
                "monthly_usage": monthly,
                "training": bool(go.get("training", False)),
                "zdr": bool(go.get("zdr", False)),
                "limited_regions": bool(go.get("limited_regions", False)),
                "context": limits.get("context")
                if isinstance(limits.get("context"), int)
                else None,
                "tools": bool(tools.get("supported", False)),
                "input_price": _price(text_cost, "input"),
                "output_price": _price(text_cost, "output"),
            }
        )
    return {
        "items": items,
        "enabled": sum(1 for i in items if i["enabled"]),
        "catalog_total": len(chat_items),
        "free_total": free_total,
    }


def account_payload(data) -> dict:
    """Normalize ``GET /console/api/v2/me`` for the dashboard header."""
    if not isinstance(data, Mapping):
        raise ValueError("unexpected account payload")
    ws = data.get("workspace") if isinstance(data.get("workspace"), Mapping) else {}
    cred = data.get("credential") if isinstance(data.get("credential"), Mapping) else {}
    kind = cred.get("kind") if isinstance(cred.get("kind"), str) else "unknown"
    label = "OpenCode Key"
    if kind == "service_key":
        sa = cred.get("service_account") if isinstance(cred.get("service_account"), Mapping) else {}
        name = sa.get("name") or sa.get("id")
        label = f"服务账号 · {name}" if name else "服务账号 Key"
    elif kind == "personal_key":
        member = cred.get("member") if isinstance(cred.get("member"), Mapping) else {}
        who = member.get("email") or member.get("name") or cred.get("key_prefix")
        label = f"个人 Key · {who}" if who else "个人 Key"
    elif kind == "session":
        label = "浏览器会话"
    scopes = data.get("scopes")
    scopes = [s for s in scopes if isinstance(s, str)] if isinstance(scopes, list) else []
    return {
        "workspace": {
            "id": str(ws.get("id") or ""),
            "name": str(ws.get("name") or ""),
        },
        "credential": {
            "kind": kind,
            "label": label,
            "key_prefix": cred.get("key_prefix")
            if isinstance(cred.get("key_prefix"), str)
            else None,
        },
        "effective_role": data.get("effective_role")
        if isinstance(data.get("effective_role"), str)
        else None,
        "permissions": data.get("permissions")
        if isinstance(data.get("permissions"), str)
        else None,
        "scopes": scopes,
    }


def account_can(account, scope: str):
    """Best-effort scope check from ``/api/v2/me``; None means unknown."""
    if not isinstance(account, Mapping):
        return None
    scopes = account.get("scopes")
    if isinstance(scopes, list) and scope in scopes:
        return True
    permissions = account.get("permissions")
    if permissions in ("all", "read"):
        return True
    if isinstance(scopes, list) and scopes:
        return False
    if permissions == "restricted":
        return False
    return None


def members_payload(data) -> dict:
    """Normalize ``GET /console/api/v2/members`` to ``{id: {name, tags}}``."""
    if not isinstance(data, Mapping):
        raise ValueError("unexpected members payload")
    items = data.get("items") if isinstance(data.get("items"), list) else []
    result: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        uid = item.get("id")
        if not isinstance(uid, str) or not uid:
            continue
        tags = item.get("tags")
        tags = [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else []
        name = item.get("name") or item.get("email") or uid
        result[uid] = {
            "name": str(name),
            "email": item.get("email") if isinstance(item.get("email"), str) else None,
            "tags": tags,
        }
    return result


def _audience_text(audience) -> str:
    if not isinstance(audience, Mapping):
        return "未知范围"
    mode = audience.get("mode")
    if mode == "workspace":
        return "整个工作区"
    if mode == "everyone":
        return "所有成员"
    if mode in ("only", "except"):
        tags = [t for t in (audience.get("tags") or []) if isinstance(t, str)]
        return ("标签：" if mode == "only" else "除标签：") + ("、".join(tags) or "—")
    if mode in ("members", "except-members"):
        ids = [i for i in (audience.get("userIDs") or []) if isinstance(i, str)]
        return ("指定成员：" if mode == "members" else "除指定成员：") + f"{len(ids)} 人"
    if mode == "all-service-accounts":
        return "所有服务账号"
    if mode in ("service-accounts", "except-service-accounts"):
        ids = [i for i in (audience.get("serviceAccountIDs") or []) if isinstance(i, str)]
        return (
            "指定服务账号：" if mode == "service-accounts" else "除指定服务账号："
        ) + f"{len(ids)} 个"
    return str(mode or "未知范围")


def _audience_match(row, audience, members):
    if not isinstance(audience, Mapping):
        return None
    mode = audience.get("mode")
    ut = row.get("user_type")
    uid = row.get("user_id")
    if mode == "workspace":
        return True
    if mode == "everyone":
        return ut == "member"
    if mode in ("only", "except"):
        if ut != "member":
            return False
        if members is None:
            return None
        tags = set((members.get(uid) or {}).get("tags", []))
        wanted = {t for t in (audience.get("tags") or []) if isinstance(t, str)}
        hit = bool(tags & wanted)
        return hit if mode == "only" else not hit
    if mode in ("members", "except-members"):
        ids = {i for i in (audience.get("userIDs") or []) if isinstance(i, str)}
        if ut != "member":
            return False
        return uid in ids if mode == "members" else uid not in ids
    if mode == "all-service-accounts":
        return ut == "service_account"
    if mode in ("service-accounts", "except-service-accounts"):
        ids = {i for i in (audience.get("serviceAccountIDs") or []) if isinstance(i, str)}
        if ut != "service_account":
            return False
        return uid in ids if mode == "service-accounts" else uid not in ids
    return None


def _selector_text(selector) -> str:
    if not isinstance(selector, Mapping):
        return "全部消费"
    if selector.get("vendors"):
        vals = [str(v) for v in selector["vendors"][:4] if isinstance(v, str)]
        return "按供应商：" + "、".join(vals)
    if selector.get("inputPriceAtLeast") is not None:
        return f"输入价 ≥ ${selector['inputPriceAtLeast']}/M"
    models = selector.get("models")
    if isinstance(models, list) and models:
        ids = [str(m.get("modelID")) for m in models if isinstance(m, Mapping) and m.get("modelID")]
        if ids:
            return "指定模型（按 ID）：" + "、".join(ids[:4]) + (" 等" if len(ids) > 4 else "")
    return "全部消费"


def _selector_match(row, selector):
    if not isinstance(selector, Mapping):
        return True
    if selector.get("vendors"):
        return None
    if selector.get("inputPriceAtLeast") is not None:
        return None
    models = selector.get("models")
    if isinstance(models, list) and models:
        ids = {
            m.get("modelID")
            for m in models
            if isinstance(m, Mapping) and isinstance(m.get("modelID"), str)
        }
        if ids:
            return row.get("model") in ids
    return True


def budgets_payload(policies, rows, members=None, today=None) -> dict:
    """Summarize budget policies and best-effort month/day spend from export rows."""
    if not isinstance(policies, list):
        raise ValueError("unexpected budget policies")
    if not isinstance(rows, list):
        raise ValueError("unexpected usage rows")
    end = _utc_date(today)
    today_str = end.isoformat()
    month_start = f"{end.year:04d}-{end.month:02d}-01"
    month_rows = [
        r
        for r in rows
        if isinstance(r, Mapping)
        and isinstance(r.get("day"), str)
        and month_start <= r["day"] <= today_str
    ]

    def _sum(items) -> float:
        return round(sum(float(i.get("cost_usd") or 0) for i in items), 6)

    month_spend = _sum(month_rows)
    policies_out = []
    order = 0
    for policy in policies:
        if not isinstance(policy, Mapping):
            continue
        audience = policy.get("audience") if isinstance(policy.get("audience"), Mapping) else {}
        rules_in = policy.get("rules") if isinstance(policy.get("rules"), list) else []
        rules_out = []
        for rule in rules_in:
            if not isinstance(rule, Mapping) or rule.get("kind") != "budget":
                continue
            try:
                limit = round(float(rule.get("limitDollars")), 2)
            except (TypeError, ValueError):
                continue
            period = "day" if rule.get("period") == "day" else "month"
            scope = "each" if rule.get("scope") == "each" else "combined"
            per = "model" if rule.get("per") == "model" else "set"
            selector = rule.get("selector") if isinstance(rule.get("selector"), Mapping) else {}
            selector_ok = not selector.get("vendors") and selector.get("inputPriceAtLeast") is None
            selector_approx = bool(selector.get("models"))
            ends_at = rule.get("endsAt") if isinstance(rule.get("endsAt"), str) else None
            expired = False
            if ends_at:
                try:
                    expired = date.fromisoformat(ends_at[:10]) < end
                except ValueError:
                    expired = False
            period_rows = [
                r
                for r in rows
                if isinstance(r, Mapping)
                and isinstance(r.get("day"), str)
                and (
                    (month_start <= r["day"] <= today_str)
                    if period == "month"
                    else r["day"] == today_str
                )
            ]
            reason = None
            matched = []
            if not selector_ok:
                reason = "选择器含供应商/价格条件，暂无法从用量导出计算"
            else:
                for r in period_rows:
                    a = _audience_match(r, audience, members)
                    if a is None:
                        reason = "需要读取成员标签（缺少 members:read 权限）"
                        break
                    if not a:
                        continue
                    if _selector_match(r, selector):
                        matched.append(r)
            entry = {
                "id": rule.get("id") if isinstance(rule.get("id"), str) else None,
                "limit": limit,
                "period": period,
                "scope": scope,
                "per": per,
                "note": rule.get("note") if isinstance(rule.get("note"), str) else None,
                "ends_at": ends_at,
                "expired": expired,
                "selector": {
                    "text": _selector_text(selector),
                    "supported": selector_ok,
                    "approx": selector_approx,
                },
                "spent": None,
                "ratio": None,
                "within": None,
                "worst": None,
                "entities": None,
                "approx": period == "day",
                "reason": reason,
            }
            if reason is None:
                if scope == "combined" and per == "set":
                    entry["spent"] = _sum(matched)
                    entry["entities"] = 1
                else:
                    groups: dict[str, list] = {}
                    for r in matched:
                        if per == "model" and scope == "combined":
                            key = str(r.get("model") or "?")
                        elif per == "model" and scope == "each":
                            key = f"{r.get('model') or '?'} · {r.get('user_id') or '?'}"
                        else:
                            key = str(r.get("user_id") or "?")
                        groups.setdefault(key, []).append(r)
                    spends = {k: _sum(v) for k, v in groups.items()}
                    entry["entities"] = len(spends)
                    entry["spent"] = round(sum(spends.values()), 6)
                    if spends:
                        key, worst = max(spends.items(), key=lambda kv: kv[1])
                        if per == "model":
                            name = key
                        else:
                            name = None
                            if members is not None:
                                name = (members.get(key) or {}).get("name")
                            if not name:
                                name = next(
                                    (
                                        r.get("user_name")
                                        for r in matched
                                        if str(r.get("user_id") or "?") == key
                                        and r.get("user_name")
                                    ),
                                    None,
                                )
                            name = name or key
                        entry["worst"] = {"name": name, "spent": round(worst, 6)}
                if entry["worst"] is not None:
                    peak = entry["worst"]["spent"]
                    entry["ratio"] = round(peak / limit, 4) if limit > 0 else None
                    entry["within"] = peak <= limit
                else:
                    spent = entry["spent"] or 0.0
                    entry["ratio"] = round(spent / limit, 4) if limit > 0 else None
                    entry["within"] = spent <= limit
            rules_out.append(entry)
            order += 1
        if rules_out:
            policies_out.append(
                {
                    "id": policy.get("id") if isinstance(policy.get("id"), str) else None,
                    "audience": {
                        "mode": audience.get("mode") or "unknown",
                        "label": _audience_text(audience),
                    },
                    "rules": rules_out,
                }
            )
    return {
        "month": f"{end.year:04d}-{end.month:02d}",
        "month_spend": month_spend,
        "policies": policies_out,
        "count": sum(len(p["rules"]) for p in policies_out),
    }
