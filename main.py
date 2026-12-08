"""AstrBot plugin; native provider sources, no core or dashboard modification."""
from __future__ import annotations

import asyncio
import json
import uuid

import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.provider.register import (
    provider_cls_map,
    provider_registry,
    register_provider_adapter,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial

from .core import (
    ADAPTER, BASES, CATALOG, USAGE, USER_AGENT, SOURCE_IDS, available_models,
    linked_model, make_source, native_model, owned, runtime_plan,
    session_id, source_owned, usage_text,
)


async def api_get(url, key):
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        response = await client.get(url, headers={
            "Authorization": "Bearer " + key,
            "User-Agent": USER_AGENT,
        })
        if response.status_code != 200:
            raise ValueError(f"OpenCode HTTP {response.status_code}")
        return response.json()


class OpenCodeProvider(ProviderOpenAIOfficial):
    """The official SDK adapter, with a scoped OpenCode source and catalog."""
    api_key = ""
    allowed_models = {}
    enabled_plans = set()

    def __init__(self, provider_config, provider_settings):
        plan = runtime_plan(provider_config)
        if not plan or plan not in self.enabled_plans or not self.api_key:
            raise ValueError("OpenCode Provider provider is not configured")
        config = dict(provider_config)
        config["key"] = [self.api_key]
        config["custom_headers"] = {"User-Agent": USER_AGENT}
        self.plan = plan
        self.fallback = uuid.uuid4().hex
        super().__init__(config, provider_settings)

    async def get_models(self):
        # Called by the native provider-source Refresh Models action.
        payload = await api_get(CATALOG, self.api_key)
        models = available_models(payload, self.plan)
        type(self).allowed_models[self.plan] = set(models)
        return models

    async def test(self, timeout=45.0):
        # Native "Test model" is an explicit small coding request, not a
        # background request or a guarantee of subscription eligibility.
        await asyncio.wait_for(
            self.text_chat(prompt="What does Python len([]) return? Answer only the number.",
                           request_max_retries=1),
            timeout=timeout,
        )

    def _create_http_client(self, provider_config):
        client = super()._create_http_client(provider_config)

        async def tag(request):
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
                request.headers["x-opencode-session"] = session_id(raw, self.fallback)

        client.event_hooks["request"].append(tag)
        return client


class OpenCodeProviderPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.manager = context.provider_manager
        self._lock = asyncio.Lock()
        self._registered = False
        self._status = "等待配置 API Key"
        self._state_file = StarTools.get_data_dir("astrbot_plugin_opencode_provider") / "native-models.json"

    async def _get(self, url):
        return await api_get(url, self.config["api_key"].strip())

    @property
    def _host_config(self):
        return self.manager.acm.default_conf

    def _source(self, plan):
        return next((s for s in self._host_config.get("provider_sources", [])
                     if s.get("id") == SOURCE_IDS[plan]), None)

    def _models(self, source):
        return [p for p in self._host_config["provider"] if linked_model(p, source)]

    def _selection(self, plan):
        return sorted(m for m in self.config.get(plan + "_models", []) if isinstance(m, str))

    def _read_state(self):
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_state(self, state):
        # Store only IDs, enabled flags and selected model names, never keys
        # or model request bodies. Atomic replacement handles hot reload.
        try:
            temp = self._state_file.with_suffix(".tmp")
            temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            temp.replace(self._state_file)
        except OSError:
            logger.warning("OpenCode Provider: could not save native model selections")

    def _snapshot(self, state, plan, source, *, preserve_filter=False):
        previous = state.get(plan, {})
        last_filter = previous.get("filter") if isinstance(previous, dict) else None
        state[plan] = {
            "filter": last_filter if preserve_filter and isinstance(last_filter, list) else self._selection(plan),
            "models": [
                {"id": p["id"], "model": p["model"], "enable": bool(p.get("enable", True))}
                for p in self._models(source)
            ],
        }

    def _register(self):
        if ADAPTER in provider_cls_map:
            raise RuntimeError("OpenCode Provider adapter already registered")
        OpenCodeProvider.api_key = self.config["api_key"].strip()
        register_provider_adapter(ADAPTER, "OpenCode Provider", provider_display_name="OpenCode Provider")(OpenCodeProvider)
        self._registered = True

    async def initialize(self):
        if not self.config.get("api_key", "").strip():
            return
        try:
            self._register()
            await self._sync()
        except Exception as exc:
            self._status = "导入未完成：" + type(exc).__name__
            logger.warning("OpenCode Provider: setup incomplete (%s)", type(exc).__name__)

    async def _add_source(self, source):
        async with self.manager.resource_lock:
            rows = self._host_config.setdefault("provider_sources", [])
            if any(row.get("id") == source["id"] for row in rows):
                raise ValueError("Provider source ID already exists")
            rows.append(source)
            self.manager.provider_sources_config = rows
            self._host_config.save_config()

    async def _remove_source(self, source):
        if not source_owned(source):
            return
        # Use the host's normal model-delete operation and remove only the
        # source we created. Never delete an unrelated provider by name.
        for p in self._models(source):
            await self.manager.delete_provider(provider_id=p["id"])
        async with self.manager.resource_lock:
            rows = self._host_config.get("provider_sources", [])
            rows[:] = [s for s in rows if not (source_owned(s) and s["id"] == source["id"])]
            self.manager.provider_sources_config = rows
            self._host_config.save_config()

    async def _sync(self):
        async with self._lock:
            if not self._registered:
                self._register()
            catalog = await self._get(CATALOG)
            new_key = self.config["api_key"].strip()
            key_changed = OpenCodeProvider.api_key != new_key
            OpenCodeProvider.api_key = new_key
            enabled = {p for p in SOURCE_IDS if self.config.get("enable_" + p, p == "go")}
            OpenCodeProvider.allowed_models = {p: set(available_models(catalog, p)) for p in enabled}
            OpenCodeProvider.enabled_plans = enabled
            state = self._read_state()
            loaded = 0
            collision = False

            for plan in SOURCE_IDS:
                source = self._source(plan)
                if source is not None and not source_owned(source):
                    if plan in enabled:
                        collision = True
                    continue
                if plan not in enabled:
                    if source is not None:
                        self._snapshot(state, plan, source)
                        await self._remove_source(source)
                    # Retire only v0.1.0 rows that were generated by us.
                    for row in list(self._host_config["provider"]):
                        if owned(row) and row["oc_provider_plan"] == plan:
                            await self.manager.delete_provider(provider_id=row["id"])
                    continue

                prior = state.get(plan, {})
                if not isinstance(prior, dict):
                    prior = {}
                seed = source is None
                if seed:
                    source = make_source(plan)
                    await self._add_source(source)

                allowed = OpenCodeProvider.allowed_models[plan]
                selected = self._selection(plan)
                # Migrate previously generated direct providers in place; the
                # IDs used by existing profiles keep working.
                for row in list(self._host_config["provider"]):
                    if owned(row) and row["oc_provider_plan"] == plan:
                        if row["model"] in allowed:
                            cfg = native_model(plan, row["model"], provider_id=row["id"],
                                               enable=row.get("enable", True))
                            await self.manager.update_provider(row["id"], cfg)
                        else:
                            await self.manager.delete_provider(provider_id=row["id"])

                # Plugin filter determines initial import. A changed explicit
                # filter intentionally replaces the model set. Otherwise the
                # native source controls additions, removals and enabled flags.
                changed_filter = "filter" in prior and prior["filter"] != selected
                if changed_filter:
                    target = set(available_models(catalog, plan, selected))
                    for row in self._models(source):
                        if row["model"] not in target:
                            await self.manager.delete_provider(provider_id=row["id"])
                    seed_rows = [native_model(plan, model) for model in sorted(target)]
                elif seed and prior.get("filter") == selected and isinstance(prior.get("models"), list):
                    seed_rows = [
                        native_model(plan, row["model"], provider_id=row["id"],
                                     enable=bool(row.get("enable", True)))
                        for row in prior["models"]
                        if isinstance(row, dict) and isinstance(row.get("model"), str)
                        and row["model"] in allowed
                        and isinstance(row.get("id"), str) and row["id"]
                    ]
                elif seed and not self._models(source):
                    seed_rows = [native_model(plan, model)
                                 for model in available_models(catalog, plan, selected)]
                else:
                    seed_rows = []

                known_models = {p["model"] for p in self._models(source)}
                known_ids = {p.get("id") for p in self._host_config["provider"]}
                for row in seed_rows:
                    if row["model"] not in known_models and row["id"] not in known_ids:
                        await self.manager.create_provider(row)
                        known_models.add(row["model"])
                        known_ids.add(row["id"])

                # On restart plugin registration may happen after host model
                # loading; recover existing enabled rows without re-enabling
                # native disabled rows or re-adding native deleted models.
                for row in self._models(source):
                    pid = row["id"]
                    if row["model"] not in allowed:
                        continue
                    if row.get("enable", True) and (pid not in self.manager.inst_map or key_changed):
                        await self.manager.reload(row)
                    if pid in self.manager.inst_map:
                        loaded += 1
                self._snapshot(state, plan, source)
            self._write_state(state)
            self._status = f"已启用 {loaded} 个模型。可在「模型提供商」直接刷新、启用、删除和测试。"
            if collision:
                self._status += " 部分供应商名称已被占用，未覆盖。"

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("ocsetup")
    async def setup(self, event: AstrMessageEvent):
        if not self.config.get("api_key", "").strip():
            yield event.plain_result("请先在插件配置填写 OpenCode API Key。")
            return
        try:
            await self._sync()
        except Exception as exc:
            self._status = "导入未完成：" + type(exc).__name__
        yield event.plain_result(self._status)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("ocusage")
    async def usage(self, event: AstrMessageEvent):
        if not self.config.get("api_key", "").strip():
            yield event.plain_result("尚未配置 OpenCode API Key。")
            return
        try:
            output = usage_text(await self._get(USAGE))
        except Exception as exc:
            output = "用量查询失败：" + type(exc).__name__
        yield event.plain_result(output)

    async def terminate(self):
        async with self._lock:
            if not self._registered:
                return
            state = self._read_state()
            for plan in SOURCE_IDS:
                source = self._source(plan)
                if source_owned(source):
                    self._snapshot(state, plan, source, preserve_filter=True)
                    await self._remove_source(source)
            self._write_state(state)
            for cfg in list(self._host_config["provider"]):
                if owned(cfg):
                    await self.manager.delete_provider(provider_id=cfg["id"])
            meta = provider_cls_map.get(ADAPTER)
            if meta is not None and meta.cls_type is OpenCodeProvider:
                del provider_cls_map[ADAPTER]
                if meta in provider_registry:
                    provider_registry.remove(meta)
            OpenCodeProvider.api_key = ""
            OpenCodeProvider.allowed_models = {}
            OpenCodeProvider.enabled_plans = set()
            self._registered = False
