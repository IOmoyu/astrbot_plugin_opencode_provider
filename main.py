"""AstrBot plugin; native provider sources, no core or dashboard modification."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import uuid

import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .compat import (
    NATIVE_GO_TYPE,
    CompatError,
    ProviderOpenAIOfficial,
    adapter_meta,
    go_adapter_mode,
    missing_host_api,
    register_provider_adapter,
    unregister_adapter,
)
from .core import (
    ADAPTER,
    BASES,
    CATALOG,
    MODEL_ID,
    SALT_BYTES,
    SOURCE_IDS,
    STATE_VERSION,
    USAGE,
    USER_AGENT,
    available_models,
    linked_model,
    make_source,
    native_model,
    owned,
    runtime_plan,
    selection_report,
    session_id,
    source_owned,
    usage_text,
)
from .go_handoff import (
    GO_CATALOG,
    has_legacy,
    key_list,
    native_sources,
    prepare,
    source_for_usage,
    upstream_models,
)

#: Budget for the one blocking catalog fetch allowed during first start-up.
STARTUP_SYNC_TIMEOUT = 8.0
#: Timeout for catalog / usage requests.
REQUEST_TIMEOUT = 20.0
#: Refuse to parse absurdly large upstream responses.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class OpenCodeHTTPError(RuntimeError):
    """Upstream returned a non-200 status; carries the status code only."""

    def __init__(self, status: int, *, retry_after: str | None = None):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"OpenCode HTTP {status}")


def _redact(text: str, key: str) -> str:
    """Best-effort redaction so a key can never reach a log line."""
    if key and key in text:
        return text.replace(key, "***")
    return text


def _friendly_error(exc: BaseException) -> str:
    """Translate technical failures into actionable, secret-free messages."""
    if isinstance(exc, OpenCodeHTTPError):
        return {
            401: "API Key 无效或已吊销，请在插件配置中更新",
            403: "当前账户无权使用该计划，请检查订阅或 Key 权限",
            404: "OpenCode 接口不存在，插件可能已过期，请检查更新",
            429: "请求过于频繁，请稍后再试",
        }.get(exc.status, f"OpenCode 返回 HTTP {exc.status}，请稍后重试")
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "请求 opencode.ai 超时，请检查网络或代理设置"
    if isinstance(exc, httpx.TimeoutException):
        return "请求 opencode.ai 超时，请检查网络或代理设置"
    if isinstance(exc, httpx.ConnectError):
        return "无法连接 opencode.ai，请检查网络、DNS 或代理设置"
    if isinstance(exc, httpx.HTTPError):
        return f"网络请求失败（{type(exc).__name__}）"
    if isinstance(exc, ValueError):
        return str(exc) or "OpenCode 返回的数据格式异常"
    return f"操作失败（{type(exc).__name__}）"


async def api_get(url, key, *, proxy: str | None = None):
    """GET JSON from the fixed OpenCode origin, without following redirects.

    An explicit source proxy overrides HTTPX's default environment discovery.
    """
    options = {"proxy": proxy} if proxy else {}
    try:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT,
            follow_redirects=False,
            **options,
        ) as client:
            response = await client.get(
                url,
                headers={
                    "Authorization": "Bearer " + key,
                    "User-Agent": USER_AGENT,
                },
            )
    except (ValueError, httpx.InvalidURL, ImportError):
        if not proxy:
            raise
        # Proxy parsing errors can include the configured URL or credentials.
        raise ValueError("无法使用 Go 供应商的代理，请检查地址和协议。") from None
    if response.status_code != 200:
        raise OpenCodeHTTPError(
            response.status_code,
            retry_after=response.headers.get("Retry-After"),
        )
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ValueError("opencode.ai 响应体过大，已拒绝解析")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError("opencode.ai 返回的不是 JSON，可能被网关或代理拦截") from exc
    if not isinstance(payload, dict):
        raise ValueError("opencode.ai 返回的目录格式异常")
    return payload


class OpenCodeProvider(ProviderOpenAIOfficial):
    """The official SDK adapter, with a scoped OpenCode source and catalog."""

    api_key = ""
    allow_free = False
    allowed_models = {}
    enabled_plans = set()
    runtime_salt = ""

    def __init__(self, provider_config, provider_settings):
        plan = runtime_plan(provider_config)
        if not plan or plan not in self.enabled_plans or not self.api_key:
            raise ValueError("OpenCode Provider provider is not configured")
        if not type(self).runtime_salt:
            # Safety net: never send an unsalted session id.
            type(self).runtime_salt = secrets.token_hex(SALT_BYTES)
        config = dict(provider_config)
        config["key"] = [self.api_key]
        config["custom_headers"] = {"User-Agent": USER_AGENT}
        self.plan = plan
        self.fallback = uuid.uuid4().hex
        super().__init__(config, provider_settings)

    async def get_models(self):
        # Called by the native provider-source Refresh Models action.
        payload = await api_get(CATALOG, self.api_key)
        models = available_models(payload, self.plan, allow_free=self.allow_free)
        type(self).allowed_models[self.plan] = set(models)
        return models

    async def test(self, timeout=45.0):
        # Native "Test model" is an explicit small coding request, not a
        # background request or a guarantee of subscription eligibility.
        await asyncio.wait_for(
            self.text_chat(
                prompt="What does Python len([]) return? Answer only the number.",
                request_max_retries=1,
            ),
            timeout=timeout,
        )

    def _create_http_client(self, provider_config):
        client = super()._create_http_client(provider_config)

        async def guard(request):
            url = request.url
            if url.scheme != "https" or url.host != "opencode.ai" or url.port not in (None, 443):
                raise ValueError("Unexpected OpenCode API origin")
            # Manual model entries must not bypass the documented catalog,
            # the opt-in Zen setting, or the exclusion of client-only free models.
            if str(url).split("?", 1)[0] != BASES[self.plan] + "/chat/completions":
                raise ValueError("Unexpected OpenCode API endpoint")
            try:
                model = json.loads(request.content).get("model")
            except (ValueError, AttributeError):
                model = None
            if (
                self.plan not in self.enabled_plans
                or not isinstance(model, str)
                or model not in self.allowed_models.get(self.plan, set())
            ):
                raise ValueError("Model is not in the enabled OpenCode catalog")
            request.headers["User-Agent"] = USER_AGENT
            raw = request.headers.pop("x-astrbot-conversation-id", None)
            if self.plan == "go":
                request.headers["x-opencode-session"] = session_id(
                    raw,
                    self.fallback,
                    type(self).runtime_salt,
                )

        client.event_hooks["request"].append(guard)
        return client


class OpenCodeProviderPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.manager = context.provider_manager
        self._lock = asyncio.Lock()
        self._registered = False
        self._status = "等待配置 API Key"
        self._state_file = (
            StarTools.get_data_dir("astrbot_plugin_opencode_provider") / "native-models.json"
        )
        self._state: dict = {}
        self._state_dirty = False
        self._refresh_task: asyncio.Task | None = None
        self._compat_missing: list[str] = []
        self._pending_startup_sync = False
        self._go_mode = None
        self._go_error = ""
        self._shim_cls = None
        self._go_pending = set()

    # ------------------------------------------------------------------ config
    @property
    def _api_key(self) -> str:
        return str(self.config.get("api_key") or "").strip()

    @property
    def _allow_free(self) -> bool:
        return bool(self.config.get("allow_free_models", False))

    @property
    def _enabled_plans(self) -> set[str]:
        return {"zen"} if self.config.get("enable_zen", False) else set()

    @property
    def _host_config(self):
        acm = getattr(self.manager, "acm", None)
        conf = getattr(acm, "default_conf", None)
        return conf if conf is not None else {}

    def _providers(self) -> list:
        rows = getattr(self._host_config, "get", lambda *_: None)("provider")
        return rows if isinstance(rows, list) else []

    def _sources(self) -> list:
        rows = getattr(self._host_config, "get", lambda *_: None)("provider_sources")
        return rows if isinstance(rows, list) else []

    def _source(self, plan):
        return next((s for s in self._sources() if s.get("id") == SOURCE_IDS[plan]), None)

    def _models(self, source):
        return [p for p in self._providers() if linked_model(p, source)]

    def _selection(self, plan) -> list[str]:
        return sorted(m for m in self.config.get(plan + "_models", []) if isinstance(m, str))

    async def _get(self, url):
        return await api_get(url, self._api_key)

    # ------------------------------------------------------------------- state
    def _read_state(self) -> dict:
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _ensure_salt(self, state: dict) -> str:
        meta = state.get("_meta")
        if not isinstance(meta, dict):
            meta = {}
            state["_meta"] = meta
        salt = meta.get("salt")
        if not isinstance(salt, str) or len(salt) < SALT_BYTES * 2:
            salt = secrets.token_hex(SALT_BYTES)
            meta["salt"] = salt
            self._state_dirty = True
        meta.setdefault("version", STATE_VERSION)
        return salt

    def _write_state(self, state: dict) -> bool:
        # Store only IDs, enabled flags and selected model names, never keys
        # or model request bodies. Atomic replacement handles hot reload.
        try:
            temp = self._state_file.with_suffix(".tmp")
            temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            temp.replace(self._state_file)
        except OSError:
            logger.warning("OpenCode Provider: could not save native model selections")
            return False
        with contextlib.suppress(OSError):
            self._state_file.chmod(0o600)
        self._state = state
        return True

    def _snapshot(self, state, plan, source, *, preserve_filter=False):
        previous = state.get(plan, {})
        last_filter = previous.get("filter") if isinstance(previous, dict) else None
        state[plan] = {
            "filter": last_filter
            if preserve_filter and isinstance(last_filter, list)
            else self._selection(plan),
            "models": [
                {"id": p["id"], "model": p["model"], "enable": bool(p.get("enable", True))}
                for p in self._models(source)
            ],
        }

    def _publish_runtime(self, *, api_key, enabled, allowed, allow_free, salt):
        """Atomically replace the class-level runtime snapshot used by instances."""
        OpenCodeProvider.api_key = api_key
        OpenCodeProvider.allow_free = allow_free
        OpenCodeProvider.enabled_plans = enabled
        OpenCodeProvider.allowed_models = allowed
        OpenCodeProvider.runtime_salt = salt

    def _hydrate_runtime(self):
        """Restore salt/allowlist from disk so start-up needs no network.

        Returns the parsed state when a complete cache exists, otherwise None.
        """
        state = self._read_state()
        salt = self._ensure_salt(state)
        enabled = self._enabled_plans
        allowed: dict[str, set[str]] = {}
        for plan in enabled:
            entry = state.get(plan)
            models = entry.get("models") if isinstance(entry, dict) else None
            if not isinstance(models, list):
                return None
            names = {
                row["model"]
                for row in models
                if isinstance(row, dict)
                and isinstance(row.get("model"), str)
                and MODEL_ID.fullmatch(row["model"]) is not None
            }
            if not names:
                return None
            allowed[plan] = names
        self._publish_runtime(
            api_key=self._api_key,
            enabled=enabled,
            allowed=allowed,
            allow_free=self._allow_free,
            salt=salt,
        )
        if self._state_dirty:
            self._write_state(state)
            self._state_dirty = False
        self._state = state
        return state

    def _compat_blocked(self) -> str | None:
        if not self._compat_missing:
            return None
        return "AstrBot 版本不兼容：缺少 " + "、".join(self._compat_missing)

    def _mark_loaded(self):
        """Remember on the shared Context that the plugin already ran once."""
        with contextlib.suppress(Exception):
            self.context._opencode_provider_loaded = True

    def _host_already_initialized(self) -> bool:
        """Whether ProviderManager already loaded its providers.

        AstrBot starts plugins *before* ProviderManager, so on a cold start the
        cached config must only be restored (the host loads it right after);
        after a hot reload/install the host will not load newly added rows, so
        instances have to be created here.
        """
        if getattr(self.context, "_opencode_provider_loaded", False):
            return True
        manager = self.manager
        return bool(
            getattr(manager, "inst_map", None)
            or getattr(manager, "provider_insts", None)
            or getattr(manager, "curr_provider_inst", None) is not None
        )

    def _restore_config_from_state(self, state) -> list[dict]:
        """Re-create owned sources/model rows from cache without loading them."""
        host = self._host_config
        sources = host.setdefault("provider_sources", [])
        providers = host.setdefault("provider", [])
        existing_ids = {p.get("id") for p in providers if isinstance(p, dict)}
        restored: list[dict] = []
        changed = False
        for plan in self._enabled_plans:
            source = self._source(plan)
            if source is not None and not source_owned(source):
                # A user-created source reusing our ID must be left untouched
                # (mirrors the collision handling in _sync_plan).
                continue
            if source is None:
                sources.append(make_source(plan))
                changed = True
            allowed = OpenCodeProvider.allowed_models.get(plan, set())
            entry = state.get(plan)
            rows = entry.get("models") if isinstance(entry, dict) else None
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                model, provider_id = row.get("model"), row.get("id")
                if not isinstance(model, str) or not isinstance(provider_id, str):
                    continue
                if model not in allowed or provider_id in existing_ids:
                    continue
                cfg = native_model(
                    plan,
                    model,
                    provider_id=provider_id,
                    enable=bool(row.get("enable", True)),
                )
                providers.append(cfg)
                existing_ids.add(provider_id)
                restored.append(cfg)
                changed = True
        if changed:
            self.manager.provider_sources_config = sources
            self.manager.providers_config = providers
            host.save_config()
        return restored

    # -------------------------------------------------------------- lifecycle
    def _zen_needed(self):
        return bool(
            self._api_key
            and (
                self._enabled_plans
                or source_owned(self._source("zen"))
                or any(owned(p) and p.get("oc_provider_plan") == "zen" for p in self._providers())
            )
        )

    def _probe_go(self):
        if self._go_mode is not None:
            return
        try:
            self._go_mode = go_adapter_mode(self.manager)
        except CompatError as exc:
            self._go_mode = "blocked"
            self._go_error = str(exc)

    def _ensure_shim(self):
        if self._go_mode != "backport":
            return
        from .go_backport import ProviderOpenCodeGo

        meta = adapter_meta(NATIVE_GO_TYPE)
        if meta is None:
            register_provider_adapter(NATIVE_GO_TYPE, "OpenCode Go Provider Adapter")(
                ProviderOpenCodeGo,
            )
        elif getattr(meta, "cls_type", None) is not ProviderOpenCodeGo:
            raise ValueError("Go 适配器已被其他扩展占用；未覆盖。")
        self._shim_cls = ProviderOpenCodeGo

    async def _activate_go(self, ids):
        """Reload only migrated rows or our shim's rows, restoring the active ID."""
        active = getattr(self.manager, "curr_provider_inst", None)
        active_id = next((k for k, v in self.manager.inst_map.items() if v is active), None)
        remembered = getattr(self.manager, "_opencode_previous_go_id", None)
        expected = getattr(adapter_meta(NATIVE_GO_TYPE), "cls_type", None)
        errors = 0
        self._go_pending.update(ids)
        by_id = {p.get("id"): p for p in self._providers() if isinstance(p, dict)}
        try:
            # Match the host's config order for first-time selection rather than
            # letting hash-set iteration pick the default model at random.
            for pid in [*by_id, *(self._go_pending - by_id.keys())]:
                if pid not in self._go_pending:
                    continue
                row = by_id.get(pid)
                if row is None:
                    self._go_pending.discard(pid)
                    continue
                try:
                    if row.get("enable", True) or pid in self.manager.inst_map:
                        await self.manager.reload(row)
                    if row.get("enable", True) and (
                        not expected or not isinstance(self.manager.inst_map.get(pid), expected)
                    ):
                        errors += 1
                    else:
                        self._go_pending.discard(pid)
                except Exception:
                    errors += 1
        finally:
            restore_id = active_id or remembered
            if restore_id in self.manager.inst_map:
                self.manager.curr_provider_inst = self.manager.inst_map[restore_id]
                if restore_id == remembered:
                    self.manager._opencode_previous_go_id = None
        if errors:
            raise ValueError(f"{errors} 个 Go 模型尚未正确加载；配置已保留，可用 /ocsetup 重试。")

    async def _go_sync(self, *, hot, seed=False, force=False):
        self._probe_go()
        if self._go_mode == "blocked":
            return self._go_error
        async with self._lock:
            native = self._go_mode == "native"
            state = self._read_state()
            go_on = bool(self.config.get("enable_go", True))
            old = has_legacy(self._sources(), self._providers(), state)
            existing = native_sources(self._sources())
            needs_migration = go_on and old
            entry = state.get("go") or {}
            handed_off = isinstance(entry, dict) and entry.get("handed_off") is True
            can_seed = (
                not native
                and go_on
                and self._api_key
                and not old
                and not existing
                and (force or not handed_off)
            )
            if not native and (existing or needs_migration or can_seed):
                self._ensure_shim()
            models = None
            if can_seed and seed:
                # Detect an occupied source ID before fetching a directory.
                prepare(self._sources(), self._providers(), state, self._api_key, seed_models=[])
                # Only the fixed official Go endpoint receives the bootstrap key.
                data = await asyncio.wait_for(
                    api_get(GO_CATALOG, self._api_key),
                    timeout=REQUEST_TIMEOUT,
                )
                models = upstream_models(data, self._selection("go"))
            handoff = None
            if needs_migration or models is not None:
                # Re-read live config after the network await, under the same
                # lock that AstrBot's provider dashboard uses for writes.
                async with self.manager.resource_lock:
                    sources, rows = self._sources(), self._providers()
                    handoff = prepare(sources, rows, state, self._api_key, seed_models=models)
                    if handoff is not None:
                        conf = self._host_config
                        conf["provider_sources"] = self.manager.provider_sources_config = (
                            handoff.sources
                        )
                        conf["provider"] = self.manager.providers_config = handoff.rows
                        try:
                            conf.save_config()
                        except Exception:
                            conf["provider_sources"] = self.manager.provider_sources_config = (
                                sources
                            )
                            conf["provider"] = self.manager.providers_config = rows
                            raise
                if handoff is not None:
                    state["go"] = {"handed_off": True}
                    saved = self._write_state(state)
                else:
                    saved = True
            else:
                saved = True
            if hot:
                ids = set(handoff.changed_ids) if handoff else set()
                if not native and self._shim_cls:
                    source_ids = {s["id"] for s in native_sources(self._sources())}
                    for p in self._providers():
                        if (
                            not isinstance(p, dict)
                            or p.get("type", NATIVE_GO_TYPE) != NATIVE_GO_TYPE
                        ):
                            continue
                        if p.get("provider_source_id") in source_ids and p.get("enable", True):
                            pid = p.get("id")
                            if pid and not isinstance(
                                self.manager.inst_map.get(pid), self._shim_cls
                            ):
                                ids.add(pid)
                if ids or self._go_pending:
                    await self._activate_go(ids)
            if not saved:
                return "Go 配置已写入，但本地迁移标记未保存；请检查插件数据目录权限。"
            if handoff:
                n = len(handoff.changed_ids)
                return f"Go 已按官方格式接入 {n} 个模型" + ("。" if hot else "，等待宿主加载。")
            if native:
                return "Go 由 AstrBot 原生管理，请在「模型提供商」添加或管理 OpenCode Go；/ocusage 可查额度。"
            if native_sources(self._sources()):
                return "Go 兼容适配器已就绪，现有模型在「模型提供商」管理。"
            if not go_on:
                return "未启用 Go 接入。"
            if can_seed and not seed:
                return "Go 兼容适配器已就绪，可用 /ocsetup 导入对话模型。"
            return "请先在插件配置填写 OpenCode API Key，再使用 /ocsetup。"

    async def initialize(self):
        self._compat_missing = missing_host_api(self.manager)
        if self._compat_missing:
            self._status = self._compat_blocked()
            logger.warning("OpenCode Provider: %s", self._status)
            return
        cold = not self._host_already_initialized()
        self._mark_loaded()
        try:
            go_status = await self._go_sync(
                hot=not cold,
                seed=not cold and self.config.get("sync_on_startup", True),
            )
        except Exception as exc:
            go_status = "Go 接入未完成：" + _friendly_error(exc)
        if self._zen_needed():
            await self._initialize_zen(cold)
            self._status = go_status + " " + self._status
        else:
            self._status = go_status
        if (
            cold
            and self._go_mode == "backport"
            and self._api_key
            and self.config.get("enable_go", True)
            and self.config.get("sync_on_startup", True)
        ):
            self._pending_startup_sync = True

    async def _initialize_zen(self, cold_start):
        if not self._api_key:
            return
        try:
            self._register()
        except Exception as exc:  # noqa: BLE001 - report, never crash the host
            self._status = "适配器注册失败：" + _friendly_error(exc)
            logger.warning(
                "OpenCode Provider: adapter registration failed (%s)",
                type(exc).__name__,
            )
            return
        state = self._hydrate_runtime()

        if cold_start:
            # AstrBot starts plugins before ProviderManager: restore config only
            # and let the host instantiate the rows; importing/instantiating
            # here would create duplicate provider instances.
            if state is not None:
                restored = self._restore_config_from_state(state)
                self._status = f"已从本地缓存恢复 {len(restored)} 个模型配置，等待宿主加载。"
            else:
                self._status = "首次启动，等待宿主初始化后导入模型目录。"
            self._pending_startup_sync = bool(self.config.get("sync_on_startup", True))
            return

        if state is not None:
            restored = self._restore_config_from_state(state)
            errors: list[str] = []
            for cfg in restored:
                try:
                    await self.manager.reload(cfg)
                except Exception as exc:  # noqa: BLE001 - keep the rest
                    errors.append(f"恢复 {cfg['model']}：" + _friendly_error(exc))
            loaded = sum(1 for cfg in restored if cfg.get("id") in self.manager.inst_map)
            self._status = f"已从本地缓存恢复 {loaded} 个模型。"
            if errors:
                self._status += f" {len(errors)} 项需注意：{errors[0]}"
            if self.config.get("sync_on_startup", True):
                self._spawn_refresh()
            return
        # First run (or an unusable cache): one bounded fetch is unavoidable,
        # because the host instantiates providers right after this returns.
        try:
            catalog = await asyncio.wait_for(
                self._get(CATALOG),
                timeout=STARTUP_SYNC_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001 - degrade to a clear status
            self._status = "首次导入未完成：" + _friendly_error(exc)
            logger.warning(
                "OpenCode Provider: initial catalog fetch failed (%s)",
                type(exc).__name__,
            )
            return
        try:
            await self._sync_zen(catalog)
        except Exception as exc:  # noqa: BLE001
            self._status = "导入未完成：" + _friendly_error(exc)
            logger.warning(
                "OpenCode Provider: initial import failed (%s)",
                type(exc).__name__,
            )

    @filter.on_astrbot_loaded()
    async def _after_host_loaded(self):
        """Cold start: run the deferred sync once ProviderManager is ready."""
        if not self._pending_startup_sync:
            return
        self._pending_startup_sync = False
        if self._api_key and not self._compat_missing:
            self._spawn_refresh()

    def _spawn_refresh(self):
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._refresh_task = asyncio.create_task(self._background_refresh())
        self._refresh_task.add_done_callback(self._refresh_done)

    async def _background_refresh(self):
        try:
            await self._sync()
        except Exception as exc:  # noqa: BLE001 - background tasks must not leak
            self._status = "后台同步失败：" + _friendly_error(exc)
            logger.warning(
                "OpenCode Provider: background sync failed (%s)",
                type(exc).__name__,
            )
            logger.debug(
                "OpenCode Provider: sync detail: %s",
                _redact(str(exc), self._api_key),
            )

    def _refresh_done(self, task: asyncio.Task):
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                "OpenCode Provider: background task error (%s)",
                type(exc).__name__,
            )

    def _register(self):
        existing = adapter_meta(ADAPTER)
        if existing is not None:
            if getattr(existing, "cls_type", None) is OpenCodeProvider:
                self._registered = True
                return
            raise RuntimeError("OpenCode Provider adapter name is already registered")
        register_provider_adapter(
            ADAPTER,
            "OpenCode Provider",
            provider_display_name="OpenCode Provider",
        )(OpenCodeProvider)
        self._registered = True

    def _unregister(self):
        unregister_adapter(ADAPTER, OpenCodeProvider)
        OpenCodeProvider.api_key = ""
        OpenCodeProvider.allow_free = False
        OpenCodeProvider.allowed_models = {}
        OpenCodeProvider.enabled_plans = set()
        OpenCodeProvider.runtime_salt = ""
        self._registered = False

    # ------------------------------------------------------------- config sync
    async def _add_source(self, source):
        async with self.manager.resource_lock:
            rows = self._host_config.setdefault("provider_sources", [])
            if any(isinstance(row, dict) and row.get("id") == source["id"] for row in rows):
                raise ValueError("Provider source ID already exists")
            rows.append(source)
            self.manager.provider_sources_config = rows
            self._host_config.save_config()

    async def _delete_provider(self, provider_id, errors: list[str], label: str):
        try:
            await self.manager.delete_provider(provider_id=provider_id)
        except Exception as exc:  # noqa: BLE001 - keep syncing the rest
            errors.append(f"删除 {label}：" + _friendly_error(exc))

    async def _remove_source(self, source) -> list[str]:
        """Delete the models and source row this plugin created.

        Never call this while holding ``manager.resource_lock``: the host's
        ``delete_provider`` acquires the same (non-reentrant) lock.
        """
        if not source_owned(source):
            return []
        errors: list[str] = []
        for p in self._models(source):
            await self._delete_provider(p["id"], errors, str(p.get("model")))
        async with self.manager.resource_lock:
            rows = self._host_config.setdefault("provider_sources", [])
            rows[:] = [
                s
                for s in rows
                if not (isinstance(s, dict) and source_owned(s) and s.get("id") == source["id"])
            ]
            self.manager.provider_sources_config = rows
            self._host_config.save_config()
        return errors

    async def _sync(self, catalog=None, *, manual=False):
        blocked = self._compat_blocked()
        if blocked:
            raise RuntimeError(blocked)
        try:
            go_status = await self._go_sync(hot=True, seed=True, force=manual)
        except Exception as exc:
            if not self._zen_needed():
                raise
            go_status = "Go 接入未完成：" + _friendly_error(exc)
        if self._zen_needed():
            await self._sync_zen(catalog)
            self._status = go_status + " " + self._status
        else:
            self._status = go_status

    async def _sync_zen(self, catalog=None):
        blocked = self._compat_blocked()
        if blocked:
            raise RuntimeError(blocked)
        async with self._lock:
            if not self._registered:
                self._register()
            if catalog is None:
                catalog = await self._get(CATALOG)
            api_key = self._api_key
            allow_free = self._allow_free
            enabled = self._enabled_plans
            key_changed = (
                OpenCodeProvider.api_key != api_key or OpenCodeProvider.allow_free != allow_free
            )
            selections = {"zen": self._selection("zen")}
            reports = {}
            problems: list[str] = []
            for plan in ("zen",):
                selected = selections[plan]
                # Disabled plans are not imported, so their stale whitelist must
                # not raise or warn.
                if plan not in enabled or not selected:
                    reports[plan] = None
                    continue
                report = selection_report(catalog, plan, selected, allow_free=allow_free)
                if not report["valid"]:
                    details = []
                    if report["unknown"]:
                        details.append("目录中不存在：" + "、".join(report["unknown"]))
                    if report["filtered"]:
                        details.append(
                            "被过滤（免费或未明示价格）：" + "、".join(report["filtered"])
                        )
                    raise ValueError(
                        f"「{plan}」白名单不可用（" + "；".join(details) + "），已保留原有配置。"
                    )
                if report["unknown"] or report["filtered"]:
                    problems.append(
                        f"{plan} 白名单已忽略部分模型："
                        + "、".join(report["unknown"] + report["filtered"])
                    )
                reports[plan] = report

            allowed = {p: set(available_models(catalog, p, allow_free=allow_free)) for p in enabled}
            state = self._read_state()
            salt = self._ensure_salt(state)
            self._publish_runtime(
                api_key=api_key,
                enabled=enabled,
                allowed=allowed,
                allow_free=allow_free,
                salt=salt,
            )
            loaded = 0
            collision = False
            errors = list(problems)
            for plan in ("zen",):
                try:
                    plan_loaded, plan_collision, plan_errors = await self._sync_plan(
                        plan,
                        catalog,
                        reports[plan],
                        state,
                        enabled,
                        key_changed,
                    )
                except Exception as exc:  # noqa: BLE001 - one plan must not block all
                    errors.append(f"{plan}：" + _friendly_error(exc))
                    continue
                loaded += plan_loaded
                collision = collision or plan_collision
                errors.extend(plan_errors)
            if not self._write_state(state):
                errors.append("状态文件保存失败，重启后原生模型选择可能丢失")
            else:
                self._state_dirty = False
            self._state = state
            self._status = f"已启用 {loaded} 个模型。可在「模型提供商」直接刷新、启用、删除和测试。"
            if collision:
                self._status += " 部分供应商名称已被占用，未覆盖。"
            if errors:
                self._status += f" {len(errors)} 项需注意：{errors[0]}"

    async def _sync_plan(self, plan, catalog, report, state, enabled, key_changed):
        """Synchronize one plan; returns ``(loaded, collision, errors)``."""
        errors: list[str] = []
        source = self._source(plan)
        if source is not None and not source_owned(source):
            return 0, plan in enabled, []
        if plan not in enabled:
            if source is not None:
                self._snapshot(state, plan, source)
                errors.extend(await self._remove_source(source))
            # Retire only previously generated rows that belong to this plan.
            for row in list(self._providers()):
                if owned(row) and row.get("oc_provider_plan") == plan:
                    await self._delete_provider(row["id"], errors, str(row.get("model")))
            return 0, False, errors

        prior = state.get(plan, {})
        if not isinstance(prior, dict):
            prior = {}
        seed = source is None
        if seed:
            source = make_source(plan)
            try:
                await self._add_source(source)
            except Exception as exc:  # noqa: BLE001
                return 0, False, ["创建供应商源：" + _friendly_error(exc)]

        allowed = OpenCodeProvider.allowed_models.get(plan, set())
        selected = self._selection(plan)
        # Migrate previously generated direct providers in place; the IDs used
        # by existing profiles keep working.
        for row in list(self._providers()):
            if owned(row) and row.get("oc_provider_plan") == plan:
                if row["model"] in allowed:
                    try:
                        await self.manager.update_provider(
                            row["id"],
                            native_model(
                                plan,
                                row["model"],
                                provider_id=row["id"],
                                enable=row.get("enable", True),
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"迁移 {row['model']}：" + _friendly_error(exc))
                else:
                    await self._delete_provider(row["id"], errors, str(row.get("model")))

        # Plugin filter determines initial import. A changed explicit filter
        # intentionally replaces the model set. Otherwise the native source
        # controls additions, removals and enabled flags.
        changed_filter = "filter" in prior and prior["filter"] != selected
        available = (
            list(report["valid"])
            if report is not None
            else available_models(catalog, plan, allow_free=self._allow_free)
        )
        if changed_filter:
            target = set(available)
            for row in self._models(source):
                if row["model"] not in target:
                    await self._delete_provider(row["id"], errors, str(row.get("model")))
            seed_rows = [native_model(plan, model) for model in sorted(target)]
        elif seed and prior.get("filter") == selected and isinstance(prior.get("models"), list):
            seed_rows = [
                native_model(
                    plan,
                    row["model"],
                    provider_id=row["id"],
                    enable=bool(row.get("enable", True)),
                )
                for row in prior["models"]
                if isinstance(row, dict)
                and isinstance(row.get("model"), str)
                and row["model"] in allowed
                and isinstance(row.get("id"), str)
                and row["id"]
            ]
        elif seed and not self._models(source):
            seed_rows = [native_model(plan, model) for model in available]
        else:
            seed_rows = []

        known_models = {p["model"] for p in self._models(source)}
        known_ids = {p.get("id") for p in self._providers()}
        for row in seed_rows:
            if row["model"] in known_models or row["id"] in known_ids:
                continue
            try:
                await self.manager.create_provider(row)
            except Exception as exc:  # noqa: BLE001 - continue with the rest
                errors.append(f"创建 {row['model']}：" + _friendly_error(exc))
                continue
            known_models.add(row["model"])
            known_ids.add(row["id"])

        # On restart plugin registration may happen after host model loading;
        # recover existing enabled rows without re-enabling native disabled
        # rows or re-adding native deleted models.
        loaded = 0
        for row in self._models(source):
            pid = row["id"]
            if row["model"] not in allowed:
                continue
            if row.get("enable", True) and (pid not in self.manager.inst_map or key_changed):
                try:
                    await self.manager.reload(row)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"加载 {row['model']}：" + _friendly_error(exc))
                    continue
            if pid in self.manager.inst_map:
                loaded += 1
        self._snapshot(state, plan, source)
        return loaded, False, errors

    # ---------------------------------------------------------------- commands
    @staticmethod
    def _in_group(event: AstrMessageEvent) -> bool:
        getter = getattr(event, "get_group_id", None)
        return bool(getter()) if callable(getter) else False

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("ocsetup")
    async def setup(self, event: AstrMessageEvent):
        if self._in_group(event):
            yield event.plain_result("为保护账户信息，请在私聊中使用 /ocsetup。")
            return
        blocked = self._compat_blocked()
        if blocked:
            yield event.plain_result(blocked)
            return
        try:
            await self._sync(manual=True)
        except Exception as exc:  # noqa: BLE001
            self._status = "导入未完成：" + _friendly_error(exc)
        yield event.plain_result(self._status)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("ocusage")
    async def usage(self, event: AstrMessageEvent):
        if self._in_group(event):
            yield event.plain_result("为保护账户信息，请在私聊中使用 /ocusage。")
            return
        try:
            if self._compat_blocked():
                raise ValueError(self._compat_blocked())
            self._probe_go()
            if self._go_mode == "blocked":
                raise ValueError(self._go_error)
            source = source_for_usage(self._sources())
            # Use the host's env-key expansion, on a copy, never mutating the
            # source or persisting the expanded secret. Never pick an arbitrary
            # working key among several accounts or send a proxy gateway's key.
            keys = key_list(source.get("key"))
            if any(key.startswith("$") for key in keys):
                resolve = getattr(self.manager, "_resolve_env_key_list", None)
                if not callable(resolve):
                    raise ValueError("此版本无法解析供应商的环境变量 Key。")
                keys = key_list(resolve({"id": source.get("id"), "key": keys}).get("key"))
            unique = set(keys)
            if len(unique) != 1 or any(key.startswith("$") for key in unique):
                raise ValueError("Go 供应商须有一个可确定的账户 Key；未发送请求。")
            proxy = source.get("proxy")
            if proxy is not None and not isinstance(proxy, str):
                raise ValueError("Go 供应商的代理地址格式无效。")
            options = {"proxy": proxy} if proxy and proxy.strip() else {}
            output = usage_text(await api_get(USAGE, next(iter(unique)), **options))
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, OpenCodeHTTPError) and exc.status == 401:
                output = (
                    "用量查询失败：API Key 无效或已吊销，请在「模型提供商」更新 Go 来源的 Key。"
                )
            else:
                output = "用量查询失败：" + _friendly_error(exc)
        yield event.plain_result(output)

    # -------------------------------------------------------------- teardown
    async def terminate(self):
        self._mark_loaded()
        task = self._refresh_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        async with self._lock:
            try:
                if self._registered:
                    state = self._read_state()
                    self._ensure_salt(state)
                    errors: list[str] = []
                    for plan in ("zen",):
                        source = self._source(plan)
                        if source_owned(source):
                            self._snapshot(state, plan, source, preserve_filter=True)
                            errors.extend(await self._remove_source(source))
                    self._write_state(state)
                    for cfg in list(self._providers()):
                        if owned(cfg) and cfg.get("oc_provider_plan") == "zen":
                            await self._delete_provider(
                                cfg.get("id"), errors, str(cfg.get("model"))
                            )
                    if errors:
                        logger.warning(
                            "OpenCode Provider: cleanup incomplete (%d issue(s): %s)",
                            len(errors),
                            errors[0],
                        )
            except Exception as exc:  # noqa: BLE001 - always unregister below
                logger.warning(
                    "OpenCode Provider: cleanup failed (%s)",
                    type(exc).__name__,
                )
            finally:
                if self._registered:
                    self._unregister()
                if self._shim_cls is not None:
                    # Retain source and model rows for the next hot load or
                    # a .5 start without this plugin. Never terminate native.
                    try:
                        active = getattr(self.manager, "curr_provider_inst", None)
                        if isinstance(active, self._shim_cls):
                            self.manager._opencode_previous_go_id = next(
                                (
                                    pid
                                    for pid, obj in self.manager.inst_map.items()
                                    if obj is active
                                ),
                                None,
                            )
                        for pid, instance in list(self.manager.inst_map.items()):
                            if isinstance(instance, self._shim_cls):
                                await self.manager.terminate_provider(pid)
                    finally:
                        unregister_adapter(NATIVE_GO_TYPE, self._shim_cls)
                        self._shim_cls = None
