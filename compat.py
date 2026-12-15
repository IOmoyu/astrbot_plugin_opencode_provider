"""Compatibility probes for the private AstrBot provider APIs used by this plugin.

AstrBot does not (yet) document a public "provider adapter plugin" API, so this
plugin intentionally builds on the same internal modules the built-in adapters
use.  All of those imports live here: when a future 4.x release moves or renames
something, the plugin reports a clear incompatibility instead of raising a
confusing ``AttributeError``/``ImportError`` halfway through ``initialize``.
"""

from __future__ import annotations

import contextlib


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

try:
    from astrbot.api.web import error_response, json_response, request

    WEB_API_AVAILABLE = True
except Exception:  # pragma: no cover - older 4.x without plugin Web API
    error_response = None
    json_response = None
    request = None
    WEB_API_AVAILABLE = False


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


def unregister_web_apis(context, routes, *, owner=None) -> int:
    """Remove this plugin's routes from the host registry.

    AstrBot replaces same-route entries on re-registration, but does not drop
    routes when a plugin is disabled/uninstalled; removing them here prevents a
    stale bound handler from staying reachable.  When ``owner`` is given, only
    handlers bound to that plugin instance are removed, so a hot-reload
    teardown cannot remove the replacement instance's handlers.  Safe on hosts
    without the registry attribute.
    """
    apis = getattr(context, "registered_web_apis", None)
    if not isinstance(apis, list):
        return 0
    wanted = set(routes)

    def _owned(api) -> bool:
        if not (isinstance(api, tuple) and len(api) >= 1 and api[0] in wanted):
            return False
        if owner is None:
            return True
        handler = api[1] if len(api) > 1 else None
        return getattr(handler, "__self__", None) is owner

    before = len(apis)
    apis[:] = [api for api in apis if not _owned(api)]
    return before - len(apis)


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
