"""One-time conversion of v0.2.0 Go rows to the upstream provider schema."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .compat import NATIVE_GO_TYPE
from .core import ADAPTER, BASES, MODEL_ID, OWNER, SOURCE_IDS, native_model, owned

GO_CATALOG = "https://opencode.ai/inference/go/v1/models"
GO_SOURCE_ID = "opencode-go"
LEGACY_SOURCE_ID = SOURCE_IDS["go"]


def official_base(value) -> bool:
    return value is None or (
        isinstance(value, str) and (not value.strip() or value.strip().rstrip("/") == BASES["go"])
    )


def key_list(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [key.strip() for key in value if isinstance(key, str) and key.strip()]


def upstream_models(catalog, selected):
    data = catalog.get("data") if isinstance(catalog, dict) else None
    if not isinstance(data, list):
        raise ValueError("Go 目录格式不符，未改变配置。")
    names = {
        model_id.strip()
        for row in data
        if isinstance(row, dict)
        and row.get("type") in (None, "chat")
        and isinstance(model_id := row.get("id"), str)
        and MODEL_ID.fullmatch(model_id.strip())
    }
    wanted = set(selected)
    keep = sorted(names & wanted if wanted else names)
    if not keep:
        raise ValueError("Go 目录未返回可导入的对话模型或白名单无匹配；未改变配置。")
    return keep


def native_sources(sources):
    return [s for s in sources if isinstance(s, dict) and s.get("type") == NATIVE_GO_TYPE]


def source_for_usage(sources):
    sources = [s for s in native_sources(sources) if s.get("enable", True)]
    if not sources:
        raise ValueError("尚无已启用的原生 Go 供应商，请在「模型提供商」配置 OpenCode Go。")
    if len(sources) != 1:
        raise ValueError("有多个 Go 供应商，无法确定要查询的账户；未发送请求。")
    source = sources[0]
    if not official_base(source.get("api_base")):
        raise ValueError("此 Go 供应商使用自定义网关，不会把网关凭据发送给 OpenCode。")
    headers = source.get("custom_headers") or {}
    if not isinstance(headers, dict) or any(str(h).lower() == "authorization" for h in headers):
        raise ValueError("此 Go 供应商使用自定义鉴权，无法确定额度账户。")
    return source


def legacy_cache(state):
    entry = state.get("go")
    return (
        entry.get("models")
        if isinstance(entry, dict)
        and not entry.get("handed_off")
        and isinstance(entry.get("models"), list)
        else None
    )


def legacy_source(s):
    return (
        isinstance(s, dict)
        and s.get("type") == ADAPTER
        and s.get("oc_provider_owner") == OWNER
        and s.get("id") == LEGACY_SOURCE_ID
        and s.get("oc_provider_plan") == "go"
    )


def checked_credentials(row, plugin_key):
    # v0.2.0 replaced provider/model-level keys and headers with its own
    # active credential. Do not enable a dormant second account on migration.
    other = set(key_list(row.get("key")))
    if other and other != {plugin_key}:
        raise ValueError("旧 Go 行有与插件 Key 不同的凭据；请先核对账户，未修改配置。")
    headers = row.get("custom_headers") or {}
    if not isinstance(headers, dict) or any(str(h).lower() == "authorization" for h in headers):
        raise ValueError("旧 Go 行含自定义鉴权，请先核对；未修改配置。")


def old_direct(row):
    return owned(row) and row.get("oc_provider_plan") == "go"


def has_legacy(sources, rows, state):
    return (
        legacy_cache(state) is not None
        or any(legacy_source(s) for s in sources)
        or any(old_direct(row) for row in rows)
    )


@dataclass
class Handoff:
    sources: list
    rows: list
    changed_ids: set[str]


def _new_source(source_id, keys):
    # Mirrors the upstream v4.30.5 OpenCode Go source template, except for
    # keeping a pre-existing source ID (profiles/other plugins may refer to it).
    return {
        "id": source_id,
        "provider": "opencode",
        "type": NATIVE_GO_TYPE,
        "provider_type": "chat_completion",
        "enable": True,
        "key": keys,
        "api_base": BASES["go"],
        "timeout": 120,
        "proxy": "",
        "custom_headers": {},
    }


def _validate_link(row, source_id, old_source, *, direct=False):
    if (
        not isinstance(row.get("id"), str)
        or not row["id"]
        or not isinstance(row.get("model"), str)
        or not MODEL_ID.fullmatch(row["model"])
    ):
        raise ValueError("旧 Go 模型缺少有效标识，未修改原配置。")
    if (
        row.get("type") not in (None, ADAPTER, NATIVE_GO_TYPE)
        or row.get("provider_type", "chat_completion") != "chat_completion"
    ):
        raise ValueError("旧 Go 模型含其他适配器覆盖，未修改原配置。")
    if row.get("provider") not in (None, "opencode", "openai"):
        raise ValueError("旧 Go 模型指定了其他供应商，未修改原配置。")
    if not official_base(row.get("api_base", old_source.get("api_base"))):
        # v0.2.0 guarded chat requests against foreign origins; inherited
        # credentials must not silently start going to another gateway.
        raise ValueError("旧 Go 模型覆盖了网关地址；请先在原生面板核对，未迁移或发送 Key。")
    out = dict(row)
    out["provider_source_id"] = source_id
    # Some v0.1 direct rows say provider=openai. The native Go source must
    # supply the effective vendor identity as well as the chat adapter type.
    out.pop("provider", None)
    out.pop("provider_type", None)
    out.pop("oc_provider_owner", None)
    out.pop("oc_provider_plan", None)
    if "type" in out:
        del out["type"]
    # checked_credentials already rejected a different account. Inherit the
    # native source key so future rotations also reach this model.
    out.pop("key", None)
    if direct:
        out.setdefault("modalities", ["text", "tool_use"])
        out.setdefault("custom_extra_body", {})
    return out


def prepare(sources, rows, state, plugin_key, *, seed_models=None):
    """Build the entire migration first; refusals never alter the input rows.

    The live v0.2 layout wins over snapshots (including user deletions). A
    snapshot is only a fallback after the old plugin's teardown removed rows.
    """
    cached = legacy_cache(state)
    direct = [p for p in rows if old_direct(p)]
    old_sources = [s for s in sources if legacy_source(s)]
    old = old_sources[0] if old_sources else None
    old_mode = old is not None or bool(direct) or cached is not None
    if not old_mode and seed_models is None:
        return None
    present = native_sources(sources)
    if present:
        if old_mode:
            raise ValueError("已有原生 Go 供应商且还留有旧 Go 记录；请核对两份配置，未覆盖或合并。")
        return None
    source_id = LEGACY_SOURCE_ID if old_mode else GO_SOURCE_ID
    same = [s for s in sources if isinstance(s, dict) and s.get("id") == source_id]
    if len(same) != len(old_sources) or len(old_sources) > 1:
        raise ValueError("Go 供应商 ID 已被占用；未覆盖其他来源。")
    if old is not None:
        if not official_base(old.get("api_base")):
            raise ValueError("旧 Go 来源使用其他网关，未迁移或发送 Key。")
        checked_credentials(old, plugin_key)
    keys = [plugin_key] if plugin_key else []
    if not keys:
        raise ValueError("旧 Go 配置缺少可迁移的 Key；未修改原配置。")
    source = _new_source(source_id, keys)
    if old is not None:
        source.update(old)
        source.update(type=NATIVE_GO_TYPE, provider="opencode", key=keys)
        source.pop("oc_provider_owner", None)
        source.pop("oc_provider_plan", None)
    links = [p for p in rows if isinstance(p, dict) and p.get("provider_source_id") == source_id]
    # Attaching an existing orphan would give a different row the new source
    # credentials. Only old linked rows with a live, proved-owned source qualify.
    if links and old is None:
        raise ValueError("Go 供应商 ID 已被无来源的模型引用；未覆盖或接管。")
    counts = Counter(p.get("id") for p in rows if isinstance(p, dict))
    changed = {}
    for p in [*links, *direct]:
        ident = p.get("id")
        if counts[ident] != 1:
            raise ValueError("旧 Go 模型 ID 与其他模型重复；未修改配置。")
        checked_credentials(p, plugin_key)
        changed[ident] = _validate_link(p, source_id, source, direct=old_direct(p))
    added = []
    if old is None and not direct:
        if cached is not None:
            for c in cached:
                if (
                    not isinstance(c, dict)
                    or not isinstance(c.get("model"), str)
                    or not (
                        MODEL_ID.fullmatch(c["model"]) and isinstance(c.get("id"), str) and c["id"]
                    )
                ):
                    raise ValueError("旧 Go 缓存不完整；未修改配置。")
                added.append(
                    native_model(
                        "go", c["model"], provider_id=c["id"], enable=bool(c.get("enable", True))
                    )
                )
        elif seed_models is not None:
            added = [native_model("go", m) for m in seed_models]
    for p in added:
        if counts[p["id"]]:
            raise ValueError("Go 模型 ID 已被占用；未覆盖其他模型。")
        counts[p["id"]] += 1
        p["provider_source_id"] = source_id
        changed[p["id"]] = p
    result_sources = (
        [source if s is old else s for s in sources] if old is not None else [*sources, source]
    )
    result_rows = [
        changed.get(p["id"], p) if isinstance(p, dict) and "id" in p else p for p in rows
    ]
    return Handoff(result_sources, result_rows + added, set(changed))
