"""Pure configuration and request policy for OpenCode's documented API.

This module deliberately imports only the standard library: it is the part of
the plugin covered by fast, host-independent unit tests.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping

OWNER = "IOmoyu/astrbot_plugin_opencode_provider"
ADAPTER = "iomoyu_opencode_provider_chat"
PLUGIN_VERSION = "0.2.0"
USER_AGENT = f"astrbot-opencode-provider/{PLUGIN_VERSION}"

BASES = {
    "go": "https://opencode.ai/inference/go/openai/v1",
    "zen": "https://opencode.ai/inference/openai/v1",
}
CATALOG = "https://opencode.ai/console/api/v1/models"
USAGE = "https://opencode.ai/inference/go/v1/usage"

SOURCE_IDS = {"go": "OpenCode Go", "zen": "OpenCode Zen"}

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
