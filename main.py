"""AstrBot plugin; native provider sources, no core or dashboard modification."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .compat import (
    WEB_API_AVAILABLE,
    ProviderOpenAIOfficial,
    adapter_meta,
    error_response,
    json_response,
    missing_host_api,
    register_provider_adapter,
    request,
    unregister_adapter,
    unregister_web_apis,
)
from .core import (
    ADAPTER,
    BASES,
    CATALOG,
    CONSOLE_BUDGET_POLICIES,
    CONSOLE_ME,
    CONSOLE_MEMBERS,
    CONSOLE_USAGE_EXPORT,
    GO_MODELS,
    MODEL_ID,
    PLUGIN_NAME,
    SALT_BYTES,
    SOURCE_IDS,
    STATE_VERSION,
    USAGE,
    USAGE_RANGE_DAYS,
    USER_AGENT,
    account_can,
    account_payload,
    available_models,
    budget_next_boundary,
    budgets_payload,
    go_models_payload,
    linked_model,
    make_source,
    members_payload,
    native_model,
    owned,
    parse_usage_csv,
    runtime_plan,
    selection_report,
    session_id,
    source_owned,
    summarize_usage,
    usage_payload,
    usage_text,
)

#: Budget for the one blocking catalog fetch allowed during first start-up.
STARTUP_SYNC_TIMEOUT = 8.0
#: Timeout for catalog / usage requests.
REQUEST_TIMEOUT = 20.0
#: Refuse to parse absurdly large upstream responses.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
#: Cache lifetime for the WebUI usage dashboard endpoint (seconds).
USAGE_CACHE_SECONDS = 30.0
#: Cache lifetimes for the other dashboard sections.
ACCOUNT_CACHE_SECONDS = 300.0
MODELS_CACHE_SECONDS = 3600.0
EXPORT_CACHE_SECONDS = 300.0
BUDGET_CACHE_SECONDS = 300.0
MEMBERS_CACHE_SECONDS = 600.0
#: Derived aggregates (usage summary / budget spend) are cached briefly, capped
#: by the next UTC midnight or ``endsAt`` transition.
BUDGET_RESULT_CACHE_SECONDS = 120.0
SUMMARY_CACHE_MAX = 8
#: Refuse absurdly large usage-export CSV files.
MAX_CSV_BYTES = 16 * 1024 * 1024
#: Plugin Web API routes registered by this plugin.
WEB_ROUTES = (
    f"/{PLUGIN_NAME}/usage",
    f"/{PLUGIN_NAME}/dashboard",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


async def api_get_csv(url, key):
    """Stream a CSV document (Console usage export) with a hard size limit.

    The body is read incrementally so an oversized or malicious response is
    rejected before it can exhaust AstrBot's memory.
    """
    async with (
        httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT,
            follow_redirects=False,
        ) as client,
        client.stream(
            "GET",
            url,
            headers={
                "Authorization": "Bearer " + key,
                "User-Agent": USER_AGENT,
                "Accept": "text/csv",
            },
        ) as response,
    ):
        if response.status_code != 200:
            raise OpenCodeHTTPError(
                response.status_code,
                retry_after=response.headers.get("Retry-After"),
            )
        declared = response.headers.get("Content-Length")
        if declared and declared.strip().isdigit() and int(declared) > MAX_CSV_BYTES:
            raise ValueError("用量导出文件过大，已拒绝解析")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > MAX_CSV_BYTES:
                raise ValueError("用量导出文件过大，已拒绝解析")
            chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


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
        if exc.status == 429 and exc.retry_after:
            return f"请求过于频繁，请 {exc.retry_after} 秒后重试"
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


def _export_error(exc: BaseException) -> str:
    if isinstance(exc, OpenCodeHTTPError):
        mapping = {
            400: "导出参数无效",
            401: "API Key 无效或已吊销，请在插件配置中更新",
            403: "当前 Key 没有用量导出权限（需 Usage › Read，且为所有者/管理员或服务账号）",
            429: "Console API 请求过于频繁，请稍后重试",
            503: "Console 日汇总尚未就绪，请稍后重试",
        }
        if exc.status in mapping:
            return mapping[exc.status]
    return _friendly_error(exc)


def _budgets_error(exc: BaseException) -> str:
    if isinstance(exc, OpenCodeHTTPError) and exc.status == 403:
        return "当前 Key 没有预算读取权限（需 Budgets › Read，且为所有者/管理员或服务账号）"
    return _friendly_error(exc)


async def api_get(url, key=None):
    """GET a JSON document/value from the fixed OpenCode origin.

    Proxy behaviour is inherited from AstrBot (process environment variables and
    provider/model-level overrides); the auxiliary request only pins the origin,
    refuses redirects and caps the response size, so the API key cannot be
    redirected to an unexpected host.  ``key`` may be omitted for public
    catalog endpoints.
    """
    headers = {"User-Agent": USER_AGENT}
    if key:
        headers["Authorization"] = "Bearer " + key
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        follow_redirects=False,
    ) as client:
        response = await client.get(url, headers=headers)
    if response.status_code != 200:
        raise OpenCodeHTTPError(
            response.status_code,
            retry_after=response.headers.get("Retry-After"),
        )
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ValueError("opencode.ai 响应体过大，已拒绝解析")
    try:
        return response.json()
    except ValueError as exc:
        raise ValueError("opencode.ai 返回的不是 JSON，可能被网关或代理拦截") from exc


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
        self._state_file = StarTools.get_data_dir(PLUGIN_NAME) / "native-models.json"
        self._state: dict = {}
        self._state_dirty = False
        self._refresh_task: asyncio.Task | None = None
        self._compat_missing: list[str] = []
        self._pending_startup_sync = False
        self._usage_cache: tuple[float, str, dict] | None = None
        self._account_cache: tuple[float, str, dict] | None = None
        self._models_cache: tuple[float, dict] | None = None
        self._export_cache: tuple[float, str, list, str, str] | None = None
        self._budgets_cache: tuple[float, str, list, str] | None = None
        self._members_cache: tuple[float, str, dict, str] | None = None
        # Derived aggregates are keyed by upstream snapshot metadata so polling
        # does not repeat CPU-heavy work on the event loop.
        self._summary_cache: dict[tuple[str, str, str], dict] = {}
        self._budget_result_cache: tuple[float, tuple, dict] | None = None
        # Per-cache fetch generations: overlapping/key-changed fetches may only
        # publish results that are still current.
        self._usage_gen = 0
        self._account_gen = 0
        self._models_gen = 0
        self._export_gen = 0
        self._budgets_gen = 0
        self._members_gen = 0
        self._register_usage_page(context)

    # ------------------------------------------------------------------ config
    @property
    def _api_key(self) -> str:
        return str(self.config.get("api_key") or "").strip()

    @property
    def _allow_free(self) -> bool:
        return bool(self.config.get("allow_free_models", False))

    @property
    def _enabled_plans(self) -> set[str]:
        return {p for p in SOURCE_IDS if self.config.get("enable_" + p, p == "go")}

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
    async def initialize(self):
        self._compat_missing = missing_host_api(self.manager)
        if self._compat_missing:
            self._status = "AstrBot 版本不兼容：缺少 " + "、".join(self._compat_missing)
            logger.warning("OpenCode Provider: %s", self._status)
            return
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
        cold_start = not self._host_already_initialized()
        self._mark_loaded()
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
            await self._sync(catalog)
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

    async def _sync(self, catalog=None):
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
            selections = {plan: self._selection(plan) for plan in SOURCE_IDS}
            reports = {}
            problems: list[str] = []
            for plan in SOURCE_IDS:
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
            self._usage_cache = None
            self._account_cache = None
            self._models_cache = None
            self._export_cache = None
            self._budgets_cache = None
            self._members_cache = None
            self._summary_cache = {}
            self._budget_result_cache = None
            for attr in (
                "_usage_gen",
                "_account_gen",
                "_models_gen",
                "_export_gen",
                "_budgets_gen",
                "_members_gen",
            ):
                setattr(self, attr, getattr(self, attr, 0) + 1)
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
            for plan in SOURCE_IDS:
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

    # ------------------------------------------------------------ WebUI page
    def _register_usage_page(self, context) -> None:
        """Expose the quota dashboard through AstrBot's plugin Web API."""
        register = getattr(context, "register_web_api", None)
        if not WEB_API_AVAILABLE or not callable(register):
            return
        apis = getattr(context, "registered_web_apis", None)
        previous = (
            [api for api in apis if isinstance(api, tuple) and api and api[0] in WEB_ROUTES]
            if isinstance(apis, list)
            else []
        )
        try:
            register(WEB_ROUTES[0], self.page_usage, ["GET"], "OpenCode Go usage windows")
            register(
                WEB_ROUTES[1],
                self.page_dashboard,
                ["GET"],
                "OpenCode Go dashboard data",
            )
        except Exception as exc:  # noqa: BLE001 - the page is optional
            logger.warning(
                "OpenCode Provider: could not register usage page API (%s)",
                type(exc).__name__,
            )
            # Roll back this attempt and restore handlers replaced on hot reload.
            unregister_web_apis(context, WEB_ROUTES, owner=self)
            if isinstance(apis, list) and previous:
                existing = {api[0] for api in apis if isinstance(api, tuple) and api}
                apis.extend(api for api in previous if api[0] not in existing)

    def _query(self, name: str, default: str = "") -> str:
        try:
            value = request.query.get(name, default)
        except Exception:  # noqa: BLE001 - outside a request context
            return default
        return value if isinstance(value, str) else default

    def _bump_generation(self, attr: str) -> int:
        value = getattr(self, attr, 0) + 1
        setattr(self, attr, value)
        return value

    def _caller(self) -> str:
        """Authenticated AstrBot caller (dashboard user or ``api_key:<id>``).

        AstrBot's plugin extension router already requires a dashboard session
        or a ``plugin``-scoped API key; keeping a non-empty caller check here
        ensures workspace data is never served if the handler is mounted without
        that guard.
        """
        try:
            username = request.username
        except Exception:  # noqa: BLE001 - outside a request context
            return ""
        return username.strip() if isinstance(username, str) else ""

    def _require_caller(self):
        if not self._caller():
            return error_response(
                "未授权：仅 AstrBot Dashboard 登录用户或具备 plugin 权限的 API Key 可访问",
                status_code=403,
            )
        return None

    async def _usage_windows_cached(self, *, force: bool = False, key: str | None = None) -> dict:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._usage_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < USAGE_CACHE_SECONDS
        ):
            payload = dict(cache[2])
            payload["cached"] = True
            return payload
        gen = self._bump_generation("_usage_gen")
        if pinned == self._api_key:
            raw = await self._get(USAGE)
        else:
            raw = await api_get(USAGE, pinned)
        windows = usage_payload(raw)
        payload = {
            **windows,
            "fetched_at": _utc_now_iso(),
            "cache_seconds": int(USAGE_CACHE_SECONDS),
            "cached": False,
        }
        if gen == self._usage_gen and pinned == self._api_key:
            self._usage_cache = (time.monotonic(), pinned, payload)
        return payload

    async def _account_cached(self, *, force: bool = False, key: str | None = None) -> dict:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._account_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < ACCOUNT_CACHE_SECONDS
        ):
            return cache[2]
        gen = self._bump_generation("_account_gen")
        data = account_payload(await api_get(CONSOLE_ME, pinned))
        if gen == self._account_gen and pinned == self._api_key:
            self._account_cache = (time.monotonic(), pinned, data)
        return data

    def _configured_go_rows(self) -> list[dict]:
        source = self._source("go")
        if not source_owned(source):
            return []
        return [
            {"model": p.get("model"), "enable": bool(p.get("enable", True))}
            for p in self._models(source)
            if isinstance(p, Mapping)
        ]

    async def _go_models_cached(self, *, force: bool = False) -> dict:
        """Return catalog metadata joined with the *current* configured rows.

        Only the public catalog is cached; local model additions/removals/enable
        toggles are reflected immediately without waiting for the cache TTL.
        """
        now = time.monotonic()
        cache = self._models_cache
        if not force and cache is not None and now - cache[0] < MODELS_CACHE_SECONDS:
            raw = cache[1]
        else:
            gen = self._bump_generation("_models_gen")
            raw = await api_get(GO_MODELS)
            if not isinstance(raw, Mapping) or not isinstance(raw.get("data"), list):
                raise ValueError("unexpected model catalog")
            if gen == self._models_gen:
                self._models_cache = (time.monotonic(), raw)
        return go_models_payload(raw, self._configured_go_rows())

    async def _export_rows_cached(
        self, *, force: bool = False, key: str | None = None
    ) -> tuple[list, str, str]:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._export_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < EXPORT_CACHE_SECONDS
        ):
            return cache[2], cache[3], cache[4]
        gen = self._bump_generation("_export_gen")
        text = await api_get_csv(f"{CONSOLE_USAGE_EXPORT}?range=90d", pinned)
        rows = await asyncio.to_thread(parse_usage_csv, text)
        fetched_at = _utc_now_iso()
        snapshot = secrets.token_hex(8)
        if gen == self._export_gen and pinned == self._api_key:
            self._export_cache = (time.monotonic(), pinned, rows, fetched_at, snapshot)
            self._summary_cache = {}
            self._budget_result_cache = None
        return rows, fetched_at, snapshot

    async def _budget_policies_cached(
        self, *, force: bool = False, key: str | None = None
    ) -> tuple[list, str]:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._budgets_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < BUDGET_CACHE_SECONDS
        ):
            return cache[2], cache[3]
        gen = self._bump_generation("_budgets_gen")
        raw = await api_get(CONSOLE_BUDGET_POLICIES, pinned)
        if isinstance(raw, list):
            policies = raw
        elif isinstance(raw, Mapping) and isinstance(raw.get("items"), list):
            policies = raw["items"]
        else:
            raise ValueError("预算接口返回的数据格式异常")
        snapshot = secrets.token_hex(8)
        if gen == self._budgets_gen and pinned == self._api_key:
            self._budgets_cache = (time.monotonic(), pinned, policies, snapshot)
            self._budget_result_cache = None
        return policies, snapshot

    async def _members_cached(
        self, *, force: bool = False, key: str | None = None
    ) -> tuple[dict, str]:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._members_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < MEMBERS_CACHE_SECONDS
        ):
            return cache[2], cache[3]
        gen = self._bump_generation("_members_gen")
        members: dict = {}
        cursor = None
        for _ in range(10):
            url = f"{CONSOLE_MEMBERS}?limit=100"
            if cursor:
                url += f"&cursor={quote(cursor, safe='')}"
            page = await api_get(url, pinned)
            members.update(members_payload(page))
            cursor = page.get("next_cursor") if isinstance(page, Mapping) else None
            if not isinstance(cursor, str) or not cursor:
                break
        else:
            if isinstance(cursor, str) and cursor:
                raise ValueError("成员数量超过分页上限（1000），无法完整计算标签分组预算")
        snapshot = secrets.token_hex(8)
        if gen == self._members_gen and pinned == self._api_key:
            self._members_cache = (time.monotonic(), pinned, members, snapshot)
            self._budget_result_cache = None
        return members, snapshot

    async def _usage_summary_cached(
        self,
        rows: list,
        range_key: str,
        fetched_at: str,
        *,
        key: str,
        snapshot: str,
        force: bool = False,
    ) -> dict:
        """Aggregate export rows off the event loop and reuse the result.

        Cache entries are bound to the pinned credential and the unique export
        snapshot (not the second-resolution ``fetched_at``), so same-second
        fetches from different workspaces can never share an aggregate.  A
        superseded worker returns its own result but never repopulates the
        cache.
        """
        today = datetime.now(timezone.utc).date().isoformat()
        cache_key = (key, snapshot, range_key, today)
        if not force:
            cached = self._summary_cache.get(cache_key)
            if cached is not None:
                return cached
        summary = await asyncio.to_thread(summarize_usage, rows, range_key)
        export_cache = self._export_cache
        still_current = (
            key == self._api_key
            and export_cache is not None
            and export_cache[1] == key
            and export_cache[4] == snapshot
        )
        if still_current:
            if len(self._summary_cache) >= SUMMARY_CACHE_MAX:
                self._summary_cache.clear()
            self._summary_cache[cache_key] = summary
        return summary

    def _budget_inputs_current(
        self,
        *,
        key: str,
        rows,
        export_snapshot: str | None,
        policies_snapshot: str,
        members,
        members_snapshot: str | None,
        members_required: bool,
    ) -> bool:
        """True when every input snapshot behind a derived budget result is current."""
        if key != self._api_key:
            return False
        if rows is not None:
            export_cache = self._export_cache
            if export_cache is None or export_cache[1] != key or export_cache[4] != export_snapshot:
                return False
        budgets_cache = self._budgets_cache
        if (
            budgets_cache is None
            or budgets_cache[1] != key
            or budgets_cache[3] != policies_snapshot
        ):
            return False
        if members_required:
            if members is None:
                return False
            members_cache = self._members_cache
            if (
                members_cache is None
                or members_cache[1] != key
                or members_cache[3] != members_snapshot
            ):
                return False
        return True

    async def _budget_result_cached(
        self,
        policies: list,
        rows,
        members,
        *,
        key: str,
        export_snapshot: str | None,
        policies_snapshot: str,
        members_snapshot: str | None,
        members_required: bool,
        force: bool = False,
    ) -> dict:
        """Run the CPU-heavy budget aggregation in a worker and cache it.

        The cache key carries the pinned credential and the *actual* snapshot
        IDs of every input (export, policies, members) rather than the current
        generation counters.  A worker whose inputs were superseded still
        returns its own result to its caller but never publishes it.
        """
        today = datetime.now(timezone.utc).date().isoformat()
        cache_key = (
            key,
            export_snapshot,
            policies_snapshot,
            members_snapshot,
            members_required,
            today,
        )
        now = time.monotonic()
        cache = self._budget_result_cache
        if not force and cache is not None and cache[0] > now and cache[1] == cache_key:
            return cache[2]
        data = await asyncio.to_thread(budgets_payload, policies, rows, members=members)
        if self._budget_inputs_current(
            key=key,
            rows=rows,
            export_snapshot=export_snapshot,
            policies_snapshot=policies_snapshot,
            members=members,
            members_snapshot=members_snapshot,
            members_required=members_required,
        ):
            try:
                boundary = budget_next_boundary(policies)
            except Exception:  # noqa: BLE001 - caching must never break the response
                boundary = 0.0
            ttl = min(BUDGET_RESULT_CACHE_SECONDS, boundary)
            if ttl > 0.5:
                self._budget_result_cache = (time.monotonic() + ttl, cache_key, data)
            else:
                self._budget_result_cache = None
        return data

    async def page_usage(self):
        """Return normalized quota windows for the WebUI dashboard.

        Only percentages, status and reset timestamps leave this endpoint; the
        API key and raw upstream body are never returned.
        """
        if not WEB_API_AVAILABLE:
            return None
        denied = self._require_caller()
        if denied is not None:
            return denied
        key = self._api_key
        if not key:
            return error_response("请先在插件配置填写 OpenCode API Key")
        for _ in range(2):
            try:
                payload = await self._usage_windows_cached(key=key)
            except Exception as exc:  # noqa: BLE001 - surface a friendly error
                if self._api_key != key:
                    key = self._api_key
                    if not key:
                        return error_response(
                            "API Key 在请求期间被修改或清除，请刷新后重试", status_code=409
                        )
                    continue
                logger.debug(
                    "OpenCode Provider: usage query failed: %s",
                    _redact(str(exc), key),
                )
                return error_response("用量查询失败：" + _friendly_error(exc), status_code=502)
            if self._api_key == key:
                return json_response(payload)
            key = self._api_key
            if not key:
                return error_response(
                    "API Key 在请求期间被修改或清除，请刷新后重试", status_code=409
                )
        return error_response("API Key 在请求期间发生变化，请刷新后重试", status_code=409)

    async def _build_dashboard(self, range_key: str, force: bool, key: str) -> dict:
        """Build one dashboard snapshot using only the pinned credential."""
        warnings: list[str] = []

        # 1) Go quota windows (required for the primary cards).
        try:
            usage = await self._usage_windows_cached(force=force, key=key)
        except Exception as exc:  # noqa: BLE001
            logger.debug("OpenCode Provider: usage query failed: %s", _redact(str(exc), key))
            usage = {"windows": [], "usable": False, "reason": _friendly_error(exc)}
            warnings.append("额度窗口：" + usage["reason"])

        # 2) Workspace / credential (optional header + permission hints).
        try:
            account = {
                **await self._account_cached(force=force, key=key),
                "available": True,
                "reason": None,
            }
        except Exception as exc:  # noqa: BLE001
            account = {"available": False, "reason": _friendly_error(exc)}
            warnings.append("工作区信息：" + account["reason"])

        # 3) Go model metadata (public catalog, no key needed).
        try:
            meta = await self._go_models_cached(force=force)
            if self.config.get("enable_go", True) or meta["items"]:
                models = {**meta, "available": True, "reason": None}
            else:
                models = {**meta, "available": False, "reason": "未启用 Go 计划"}
        except Exception as exc:  # noqa: BLE001
            models = {
                "available": False,
                "items": [],
                "enabled": 0,
                "catalog_total": 0,
                "free_total": 0,
                "reason": _friendly_error(exc),
            }
            warnings.append("Go 模型元数据：" + models["reason"])

        # 4) Workspace usage export (admin / service-account keys only).
        rows = None
        export_snapshot = None
        export = {
            "available": False,
            "range": range_key,
            "from": None,
            "to": None,
            "days": [],
            "totals": None,
            "top_models": [],
            "other": {"count": 0, "requests": 0, "cost_usd": 0.0},
            "fetched_at": None,
            "reason": None,
        }
        can_export = account_can(account, "usage:read") if account.get("available") else None
        if can_export is False:
            export["reason"] = (
                "当前 Key 没有 usage:read 权限（需 Read only / Full access，或 Custom 勾选 Usage: Read）"
            )
            warnings.append("用量导出：" + export["reason"])
        else:
            try:
                rows, exported_at, export_snapshot = await self._export_rows_cached(
                    force=force, key=key
                )
                summary = await self._usage_summary_cached(
                    rows,
                    range_key,
                    exported_at,
                    key=key,
                    snapshot=export_snapshot,
                    force=force,
                )
                export = {**summary, "available": True, "fetched_at": exported_at, "reason": None}
            except Exception as exc:  # noqa: BLE001
                export["reason"] = _export_error(exc)
                warnings.append("用量导出：" + export["reason"])

        # 5) Budget policies; spend is aggregated from the export rows when
        # available, otherwise the authorized rules are still shown with a
        # reason instead of hiding the whole section.
        budgets = {
            "available": False,
            "month": None,
            "month_spend": None,
            "spend_available": False,
            "policies": [],
            "count": 0,
            "reason": None,
        }
        can_budgets = account_can(account, "budgets:read") if account.get("available") else None
        if can_budgets is False:
            budgets["reason"] = (
                "当前 Key 没有 budgets:read 权限（需 Read only / Full access，或 Custom 勾选 Budgets: Read）"
            )
            warnings.append("预算：" + budgets["reason"])
        else:
            try:
                policies, policies_snapshot = await self._budget_policies_cached(
                    force=force, key=key
                )
                members = None
                members_snapshot = None
                need_members = any(
                    isinstance(p, Mapping)
                    and isinstance(p.get("audience"), Mapping)
                    and p["audience"].get("mode") in ("only", "except")
                    for p in policies
                )
                if need_members:
                    can_members = (
                        account_can(account, "members:read") if account.get("available") else None
                    )
                    if can_members is not False:
                        try:
                            members, members_snapshot = await self._members_cached(
                                force=force, key=key
                            )
                        except Exception as exc:  # noqa: BLE001
                            warnings.append("成员标签：" + _friendly_error(exc))
                data = await self._budget_result_cached(
                    policies,
                    rows,
                    members,
                    key=key,
                    export_snapshot=export_snapshot,
                    policies_snapshot=policies_snapshot,
                    members_snapshot=members_snapshot,
                    members_required=need_members,
                    force=force,
                )
                budgets = {"available": True, **data, "reason": None}
                if rows is None:
                    warnings.append("预算：已显示规则，但缺少可用的用量导出数据，未计算已用金额")
            except Exception as exc:  # noqa: BLE001
                budgets["reason"] = _budgets_error(exc)
                warnings.append("预算：" + budgets["reason"])

        return {
            "generated_at": _utc_now_iso(),
            "range": range_key,
            "usage": usage,
            "account": account,
            "models": models,
            "usage_export": export,
            "budgets": budgets,
            "warnings": warnings,
        }

    async def page_dashboard(self):
        """Aggregate OpenCode Go quota, workspace, models, usage and budgets."""
        if not WEB_API_AVAILABLE:
            return None
        denied = self._require_caller()
        if denied is not None:
            return denied
        key = self._api_key
        if not key:
            return error_response("请先在插件配置填写 OpenCode API Key")
        range_key = self._query("range", "7d")
        if range_key not in USAGE_RANGE_DAYS:
            range_key = "7d"
        force = self._query("refresh", "0").lower() in ("1", "true", "yes")
        # Pin one credential for the entire aggregation: if the key changes
        # while fetching, discard that snapshot and retry once with the new key
        # (never combine two workspaces in one response).
        for _ in range(2):
            payload = await self._build_dashboard(range_key, force, key)
            if self._api_key == key:
                return json_response(payload)
            key = self._api_key
            if not key:
                return error_response(
                    "API Key 在请求期间被修改或清除，请刷新后重试", status_code=409
                )
        return error_response("API Key 在请求期间发生变化，请刷新后重试", status_code=409)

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
        if not self._api_key:
            yield event.plain_result("请先在插件配置填写 OpenCode API Key。")
            return
        blocked = self._compat_blocked()
        if blocked:
            yield event.plain_result(blocked)
            return
        try:
            await self._sync()
        except Exception as exc:  # noqa: BLE001
            self._status = "导入未完成：" + _friendly_error(exc)
        yield event.plain_result(self._status)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("ocusage")
    async def usage(self, event: AstrMessageEvent):
        if self._in_group(event):
            yield event.plain_result("为保护账户信息，请在私聊中使用 /ocusage。")
            return
        if not self._api_key:
            yield event.plain_result("尚未配置 OpenCode API Key。")
            return
        if not self.config.get("enable_go", True):
            yield event.plain_result("未启用 Go 计划；OpenCode 未提供 Zen 的额度接口。")
            return
        try:
            output = usage_text(await self._get(USAGE))
        except Exception as exc:  # noqa: BLE001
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
                    for plan in SOURCE_IDS:
                        source = self._source(plan)
                        if source_owned(source):
                            self._snapshot(state, plan, source, preserve_filter=True)
                            errors.extend(await self._remove_source(source))
                    self._write_state(state)
                    for cfg in list(self._providers()):
                        if owned(cfg):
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
                self._unregister()
                unregister_web_apis(self.context, WEB_ROUTES, owner=self)
