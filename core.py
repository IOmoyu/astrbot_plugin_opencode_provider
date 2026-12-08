"""Pure configuration and request policy for OpenCode's documented API."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

OWNER = "IOmoyu/astrbot_plugin_opencode_provider"
ADAPTER = "iomoyu_opencode_provider_chat"
BASES = {
    "go": "https://opencode.ai/inference/go/openai/v1",
    "zen": "https://opencode.ai/inference/openai/v1",
}
CATALOG = "https://opencode.ai/console/api/v1/models"
USAGE = "https://opencode.ai/inference/go/v1/usage"
USER_AGENT = "astrbot-opencode-provider/0.1.1"
SOURCE_IDS = {"go": "OpenCode Go", "zen": "OpenCode Zen"}
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")


def available_models(payload, plan, selected=()):
    if not isinstance(payload, dict):
        raise ValueError("unexpected model catalog")
    provider = payload.get("opencode-go" if plan == "go" else "opencode", {})
    models = provider.get("models", {}) if isinstance(provider, dict) else {}
    if not isinstance(models, dict):
        raise ValueError("unexpected model catalog")
    wanted = {m for m in selected if isinstance(m, str)} if isinstance(selected, list) else set(selected)
    result = []
    for name, item in models.items():
        if not isinstance(name, str) or not MODEL_ID.fullmatch(name) or not isinstance(item, dict):
            continue
        if item.get("type") != "chat" or (wanted and name not in wanted):
            continue
        # Free-tier chat models are restricted to OpenCode itself, per official docs.
        if plan == "zen":
            # External clients cannot use OpenCode-only free chat models.
            cost = item.get("cost", {}).get("text", {})
            prices = [cost.get(side, {}).get("price") for side in ("input", "output")]
            if name.endswith("-free") or not any(isinstance(p, (int, float)) and p > 0 for p in prices):
                continue
        result.append(name)
    return sorted(result)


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
    return (isinstance(config, Mapping) and config.get("type") == ADAPTER
            and config.get("oc_provider_owner") == OWNER
            and config.get("oc_provider_plan") in BASES
            and config.get("api_base") == BASES[config["oc_provider_plan"]]
            and isinstance(config.get("model"), str)
            and MODEL_ID.fullmatch(config["model"]) is not None
            and config.get("id") == make_config(config["oc_provider_plan"], config["model"])["id"])


def session_id(conversation, fallback):
    return "astrbot-" + hashlib.sha256((conversation or fallback).encode()).hexdigest()[:32]


def usage_text(data):
    u = data.get("usage")
    if not isinstance(u, dict):
        return "未返回用量窗口，请在 OpenCode Console 查看。"
    rows = []
    for name, label in (("rolling", "5小时"), ("weekly", "本周"), ("monthly", "本月")):
        value = u.get(name)
        if not isinstance(value, dict):
            continue
        pct = value.get("percent")
        if isinstance(pct, (int, float)) and 0 <= pct <= 100:
            reset = value.get("resetsAt")
            suffix = f" · 重置 {reset}" if isinstance(reset, str) else ""
            rows.append(f"{label}：已用 {pct:.0f}%{suffix}")
    return "\n".join(rows) or "未返回有效用量窗口。"
