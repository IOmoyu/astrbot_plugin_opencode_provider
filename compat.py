"""Compatibility probes for the private AstrBot provider APIs used by this plugin.

AstrBot does not (yet) document a public "provider adapter plugin" API, so this
plugin intentionally builds on the same internal modules the built-in adapters
use.  All of those imports live here: when a future 4.x release moves or renames
something, the plugin reports a clear incompatibility instead of raising a
confusing ``AttributeError``/``ImportError`` halfway through ``initialize``.
"""

from __future__ import annotations

import contextlib
import importlib.util


class CompatError(RuntimeError):
    """Raised when the running AstrBot lacks an API this plugin depends on."""


try:
    from astrbot.core.provider.register import (  # noqa: F401  (re-exported)
        provider_cls_map,
        provider_registry,
        register_provider_adapter,
    )
    from astrbot.core.provider.sources.openai_source import (  # noqa: F401
        ProviderOpenAIOfficial,
    )
except Exception as exc:  # pragma: no cover - depends on the host installation
    raise CompatError(
        "当前 AstrBot 版本缺少 provider 适配器内部 API（provider.register/openai_source），"
        "请升级 AstrBot 4.x 或更新本插件",
    ) from exc

#: ProviderManager members the plugin drives.  Probed at plugin start-up.
REQUIRED_MANAGER_ATTRS = (
    "acm",
    "resource_lock",
    "inst_map",
    "providers_config",
    "provider_sources_config",
    "delete_provider",
    "create_provider",
    "update_provider",
    "reload",
)


def missing_host_api(manager: object) -> list[str]:
    """Return human-readable names of missing ProviderManager members."""
    missing = [
        f"ProviderManager.{name}" for name in REQUIRED_MANAGER_ATTRS if not hasattr(manager, name)
    ]
    acm = getattr(manager, "acm", None)
    conf = getattr(acm, "default_conf", None)
    if conf is None:
        missing.append("ProviderManager.acm.default_conf")
    elif not callable(getattr(conf, "save_config", None)):
        missing.append("ProviderManager.acm.default_conf.save_config")
    return missing


def adapter_meta(adapter: str):
    """Return the registered metadata for ``adapter`` if it is ours, else None."""
    meta = provider_cls_map.get(adapter)
    if meta is None:
        return None
    return meta


def unregister_adapter(adapter: str, cls: type) -> bool:
    """Remove ``adapter`` from the host registry when (and only when) it is ours.

    Returns True when a registry entry was removed.  Safe to call repeatedly and
    safe when the host changed the metadata shape: the ``cls_type`` check is
    done through ``getattr`` so a missing attribute cannot mask a stale entry.
    """
    meta = provider_cls_map.get(adapter)
    if meta is None:
        return False
    if getattr(meta, "cls_type", None) is not cls:
        return False
    provider_cls_map.pop(adapter, None)
    with contextlib.suppress(ValueError):
        provider_registry.remove(meta)
    return True


NATIVE_GO_TYPE = "opencode_go_chat_completion"
GO_HOST_MODULE = "astrbot.core.provider.sources.opencode_go_source"


def go_adapter_mode(manager) -> str:
    """Probe the host importer, including its native failure mode, before registering anything."""
    importer = getattr(manager, "dynamic_import_provider", None)
    if not callable(importer):
        raise CompatError("宿主缺少供应商加载接口，未接管 Go。")
    try:
        available = importlib.util.find_spec(GO_HOST_MODULE) is not None
        # Old AstrBot silently returns for unknown types. An exception on a host
        # which knows Go is NOT permission to mask a broken upstream adapter.
        importer(NATIVE_GO_TYPE)
    except Exception as exc:
        raise CompatError("宿主 Go 适配器加载失败，未注册兼容版。") from exc
    meta = adapter_meta(NATIVE_GO_TYPE)
    cls = getattr(meta, "cls_type", None)
    if cls is not None and getattr(cls, "__module__", None) == GO_HOST_MODULE:
        return "native"
    if available:
        raise CompatError("宿主含 Go 适配器，但注册未完成；未覆盖宿主。")
    # Keep the backport itself lazy, so a future native-only host need not
    # provide an old shim's dependencies and no native class is shadowed.
    from .go_backport import ProviderOpenCodeGo

    if meta is not None and cls is not ProviderOpenCodeGo:
        raise CompatError("Go 适配器名称已被其他扩展占用；未覆盖。")
    return "backport"
