"""Actual AstrBot 4.30.x host adapter integration, upstream HTTP mocked.

These tests exercise the real ``ProviderManager``/dashboard service code paths
and therefore require a full AstrBot installation (see .github/workflows/ci.yml).
Host-independent policy tests live in ``test_core.py``.
"""

import asyncio
import copy
import json
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import astrbot_plugin_opencode_provider.main as plugin_main
import httpx
from astrbot.core import astrbot_config
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.register import provider_cls_map
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.dashboard.services.config_service import ProviderConfigService
from astrbot_plugin_opencode_provider.core import (
    ADAPTER,
    BASES,
    CONSOLE_BUDGET_POLICIES,
    CONSOLE_ME,
    CONSOLE_MEMBERS,
    GO_MODELS,
    PLUGIN_NAME,
    SOURCE_IDS,
    USAGE,
    USER_AGENT,
    make_config,
    make_source,
    native_model,
)
from astrbot_plugin_opencode_provider.main import (
    OpenCodeHTTPError,
    OpenCodeProvider,
    OpenCodeProviderPlugin,
)
from astrbot_plugin_opencode_provider.tests.test_core import (
    ACCOUNT_FIXTURE,
    BUDGETS_FIXTURE,
    CATALOG,
    GO_MODELS_FIXTURE,
    MEMBERS_FIXTURE,
    USAGE_FIXTURE,
)


def _completion_response(request: httpx.Request) -> httpx.Response:
    data = json.loads(request.content)
    return httpx.Response(
        200,
        json={
            "id": "mock",
            "object": "chat.completion",
            "created": 1,
            "model": data["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "mock coding response"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        },
    )


def _mock_transport_client(requests):
    def response(request):
        requests.append(request)
        return _completion_response(request)

    def http_client(_self, _config):
        return httpx.AsyncClient(transport=httpx.MockTransport(response))

    return http_client


def _make_manager():
    return ProviderManager(
        SimpleNamespace(confs={"default": astrbot_config}, default_conf=astrbot_config),
        None,
        SimpleNamespace(default_persona="default"),
    )


def _make_context(manager, *, hot=True):
    context = SimpleNamespace(provider_manager=manager)
    if hot:
        # Simulate a running AstrBot (plugin installed/reloaded at runtime).
        context._opencode_provider_loaded = True
    return context


def _make_plugin(manager, conf, *, hot=True):
    context = _make_context(manager, hot=hot)
    context.registered_web_apis = []

    def register(route, handler, methods, desc):
        for idx, api in enumerate(context.registered_web_apis):
            if api[0] == route and api[2] == methods:
                context.registered_web_apis[idx] = (route, handler, methods, desc)
                return
        context.registered_web_apis.append((route, handler, methods, desc))

    context.register_web_api = register
    stats = {"routes": context.registered_web_apis}
    return OpenCodeProviderPlugin(context, conf), context, stats


BASE_CONF = {
    "api_key": "mock-not-a-real-token",
    "enable_go": True,
    "enable_zen": False,
    "allow_free_models": False,
    "sync_on_startup": True,
}


class _FakeEvent:
    def __init__(self, group_id=""):
        self._group_id = group_id

    def get_group_id(self):
        return self._group_id

    def plain_result(self, text):
        return text


class HostTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._providers_backup = list(astrbot_config["provider"])
        self._sources_backup = list(astrbot_config["provider_sources"])

    def tearDown(self):
        astrbot_config["provider"][:] = self._providers_backup
        astrbot_config["provider_sources"][:] = self._sources_backup

    async def _settle(self, plugin):
        task = getattr(plugin, "_refresh_task", None)
        if task is not None and not task.done():
            await task

    def _reset(self):
        astrbot_config["provider"][:] = []
        astrbot_config["provider_sources"][:] = []

    async def test_lifecycle_and_real_provider(self):
        requests = []
        manager = _make_manager()
        untouched = {"id": "untouched", "type": "openai_chat_completion", "enable": False}
        astrbot_config["provider"][:] = [untouched]
        astrbot_config["provider_sources"][:] = []
        manager.providers_config = astrbot_config["provider"]
        conf = dict(BASE_CONF, enable_zen=True, zen_models=["glm-5.3"])
        plugin, context, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client(requests)
        ):
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map), 4, plugin._status)
            self.assertIn(ADAPTER, provider_cls_map)
            self.assertTrue(
                all(
                    not c.get("key") for c in astrbot_config["provider"] if c.get("type") == ADAPTER
                )
            )
            await plugin._sync()
            self.assertEqual(len(manager.inst_map), 4)

            go = manager.inst_map[make_config("go", "kimi-k3")["id"]]
            zen = manager.inst_map[make_config("zen", "glm-5.3")["id"]]
            for cid in ("conversation-A", "conversation-B", "conversation-A"):
                result = await go.text_chat(prompt="Explain a Python loop", conversation_id=cid)
                self.assertEqual(result.completion_text, "mock coding response")
            await zen.text_chat(prompt="Explain a Python loop", conversation_id="conversation-A")
            self.assertEqual(
                requests[0].headers["x-opencode-session"],
                requests[2].headers["x-opencode-session"],
            )
            self.assertNotEqual(
                requests[0].headers["x-opencode-session"],
                requests[1].headers["x-opencode-session"],
            )
            self.assertNotIn("x-astrbot-conversation-id", requests[0].headers)
            self.assertEqual(requests[0].headers["user-agent"], USER_AGENT)
            self.assertEqual(
                str(requests[0].url),
                "https://opencode.ai/inference/go/openai/v1/chat/completions",
            )
            self.assertNotIn("x-opencode-session", requests[3].headers)
            self.assertEqual(
                str(requests[3].url),
                "https://opencode.ai/inference/openai/v1/chat/completions",
            )

            await plugin.terminate()
            self.assertFalse(manager.inst_map)
            self.assertEqual(astrbot_config["provider"], [untouched])
            self.assertNotIn(ADAPTER, provider_cls_map)

            # Hot reload with saved cache must restore rows and instances.
            reloaded = OpenCodeProviderPlugin(context, conf)
            reloaded._get = get
            await reloaded.initialize()
            self.assertEqual(len(manager.inst_map), 4, reloaded._status)
            await self._settle(reloaded)
            await reloaded.terminate()

    async def test_session_salt_survives_restart(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=True, zen_models=["glm-5.3"])
        plugin, context, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            first = OpenCodeProvider.runtime_salt
            self.assertEqual(len(first), 64)
            state = json.loads(plugin._state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["_meta"]["version"], 2)
            self.assertEqual(state["_meta"]["salt"], first)
            await plugin.terminate()
            self.assertEqual(OpenCodeProvider.runtime_salt, "")

            restarted = OpenCodeProviderPlugin(context, conf)
            restarted._get = get
            await restarted.initialize()
            await self._settle(restarted)
            self.assertEqual(OpenCodeProvider.runtime_salt, first)
            await restarted.terminate()

    async def test_sync_on_startup_false_restores_models(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, context, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map), 3, plugin._status)
            await plugin.terminate()

            no_sync = dict(conf, sync_on_startup=False)
            restarted = OpenCodeProviderPlugin(context, no_sync)
            restarted._get = get
            await restarted.initialize()
            self.assertIsNone(restarted._refresh_task)
            self.assertEqual(len(manager.inst_map), 3, restarted._status)
            await restarted.terminate()

    async def test_cold_start_restores_config_without_instances(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map), 3, plugin._status)
            await plugin.terminate()

            # Cold start: plugin init runs before ProviderManager.initialize().
            cold_context = _make_context(manager, hot=False)
            cold = OpenCodeProviderPlugin(cold_context, conf)
            cold._get = get
            # Clean up even if an assertion below fails, so the adapter does
            # not leak into the next test.
            self.addAsyncCleanup(cold.terminate)
            await cold.initialize()
            self.assertEqual(manager.inst_map, {}, cold._status)
            rows = [
                p
                for p in astrbot_config["provider"]
                if p.get("provider_source_id") == SOURCE_IDS["go"]
            ]
            self.assertEqual(len(rows), 3, cold._status)
            self.assertIn("等待宿主加载", cold._status)

            # The host then loads every configured row exactly once.
            for row in rows:
                await manager.reload(row)
            self.assertEqual(len(manager.inst_map), 3)
            await cold.terminate()

    async def test_restore_skips_foreign_source_with_same_id(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, context, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map), 3, plugin._status)
            await plugin.terminate()

            # A user re-created a source with the same ID; it is not ours and
            # must neither receive restored models nor be modified.
            astrbot_config["provider_sources"].append(
                {
                    "id": SOURCE_IDS["go"],
                    "provider": "openai",
                    "type": "openai_chat_completion",
                    "provider_type": "chat_completion",
                    "key": [],
                    "api_base": "https://foreign.invalid/v1",
                }
            )
            before_sources = copy.deepcopy(astrbot_config["provider_sources"])

            restarted = OpenCodeProviderPlugin(context, conf)
            restarted._get = get
            self.addAsyncCleanup(restarted.terminate)
            await restarted.initialize()
            await self._settle(restarted)

            self.assertEqual(
                [
                    p
                    for p in astrbot_config["provider"]
                    if p.get("provider_source_id") == SOURCE_IDS["go"]
                ],
                [],
            )
            self.assertEqual(astrbot_config["provider_sources"], before_sources)
            await restarted.terminate()

    async def test_background_sync_failure_keeps_restored_models(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, context, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map), 3, plugin._status)
            await plugin.terminate()

            async def boom(url):
                raise RuntimeError("simulated catalog failure")

            restarted = OpenCodeProviderPlugin(context, conf)
            restarted._get = boom
            await restarted.initialize()
            self.assertEqual(len(manager.inst_map), 3, restarted._status)
            await self._settle(restarted)
            self.assertEqual(len(manager.inst_map), 3)
            self.assertIn("后台同步失败", restarted._status)
            await restarted.terminate()

    async def test_compat_gate_blocks_setup(self):
        conf = dict(BASE_CONF, enable_zen=False)
        broken_conf = dict(conf)
        broken_conf["provider"] = []
        broken_conf["provider_sources"] = []

        class _BrokenManager:
            def __init__(self):
                self.acm = SimpleNamespace(default_conf=dict(broken_conf))
                self.resource_lock = asyncio.Lock()
                self.inst_map = {}
                self.providers_config = []
                self.provider_sources_config = []

        plugin = OpenCodeProviderPlugin(
            SimpleNamespace(provider_manager=_BrokenManager()), broken_conf
        )
        await plugin.initialize()
        self.assertIn("版本不兼容", plugin._status)
        replies = [reply async for reply in plugin.setup(_FakeEvent(""))]
        self.assertIn("版本不兼容", replies[0])
        self.assertNotIn(ADAPTER, provider_cls_map)
        with self.assertRaises(RuntimeError):
            await plugin._sync()

    async def test_native_provider_source_management(self):
        requests = []
        manager = _make_manager()
        self._reset()
        service = ProviderConfigService(
            SimpleNamespace(astrbot_config=astrbot_config, provider_manager=manager)
        )
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, context, _ = _make_plugin(manager, conf)
        plugin._state_file.unlink(missing_ok=True)

        async def get(url, _key):
            return CATALOG

        # Test migration of a v0.1.0 row and same-ID preservation.
        old = make_config("go", "kimi-k3")
        old["provider"] = "openai"
        astrbot_config["provider"].append(old)
        with (
            patch.object(
                ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client(requests)
            ),
            patch("astrbot_plugin_opencode_provider.main.api_get", get),
        ):
            await plugin.initialize()
            go_id = SOURCE_IDS["go"]
            schema = service.get_provider_schema()
            self.assertEqual([row["id"] for row in schema["provider_sources"]], [go_id])
            self.assertTrue(all(not row.get("key") for row in schema["provider_sources"]))
            self.assertNotIn("mock-not-a-real-token", json.dumps(schema))
            self.assertEqual(len(schema["providers"]), 1)
            self.assertEqual(schema["providers"][0]["provider_source_id"], go_id)
            self.assertEqual(schema["providers"][0]["id"], old["id"])

            # Exactly the dashboard's source refresh, native add model,
            # enable/disable, delete and connection test service entry points.
            catalog = await service.list_provider_source_models(go_id)
            self.assertEqual(catalog["models"], ["gemini-4-argon", "gpt-6-luna", "kimi-k3"])
            added = {
                "id": go_id + "/gpt-6-luna",
                "model": "gpt-6-luna",
                "enable": True,
                "modalities": ["text"],
                "custom_extra_body": {},
            }
            await service.create_provider(added, go_id)
            self.assertIn(added["id"], manager.inst_map)
            result = await service.test_provider(added["id"])
            self.assertEqual(result["status"], "available", result)
            self.assertEqual(len(requests), 1)
            self.assertIn("Python", json.loads(requests[0].content)["messages"][-1]["content"])
            await service.set_provider_enabled(old["id"], False)
            self.assertNotIn(old["id"], manager.inst_map)
            await service.delete_provider(added["id"])
            await plugin._sync()
            self.assertEqual(len(manager.inst_map), 0)
            self.assertEqual(len(service.get_provider_schema()["providers"]), 1)

            # Hot reload restores native selections, not initial import defaults.
            await plugin.terminate()
            self.assertFalse(astrbot_config["provider_sources"])
            restarted = OpenCodeProviderPlugin(context, conf)
            restarted._get = get
            await restarted.initialize()
            await self._settle(restarted)
            self.assertEqual(len(manager.inst_map), 0)
            self.assertEqual(service.get_provider_schema()["providers"][0]["id"], old["id"])
            self.assertFalse(service.get_provider_schema()["providers"][0]["enable"])
            await restarted.terminate()

    async def test_invalid_whitelist_keeps_existing_configuration(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            before = [p["id"] for p in astrbot_config["provider"]]
            self.assertEqual(len(before), 3)

            plugin.config["go_models"] = ["definitely-not-a-model"]
            with self.assertRaises(ValueError):
                await plugin._sync()
            self.assertEqual([p["id"] for p in astrbot_config["provider"]], before)

            # A partially valid whitelist keeps the valid models only.
            plugin.config["go_models"] = ["kimi-k3", "definitely-not-a-model"]
            await plugin._sync()
            models = sorted(p["model"] for p in astrbot_config["provider"])
            self.assertEqual(models, ["kimi-k3"])
            await plugin.terminate()

    async def test_terminate_recovers_from_cleanup_failure(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, context, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            self.assertIn(ADAPTER, provider_cls_map)

            real_delete = manager.delete_provider

            async def boom(*args, **kwargs):
                raise RuntimeError("simulated host failure")

            manager.delete_provider = boom
            await plugin.terminate()
            manager.delete_provider = real_delete
            # The adapter must be unregistered even when cleanup failed...
            self.assertNotIn(ADAPTER, provider_cls_map)
            # ...and the next load must be able to register it again.
            reloaded = OpenCodeProviderPlugin(context, conf)
            reloaded._get = get
            await reloaded.initialize()
            await self._settle(reloaded)
            self.assertIn(ADAPTER, provider_cls_map)
            await reloaded.terminate()

    async def test_http_guard_rejects_unexpected_requests(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, _ = _make_plugin(manager, conf)

        async def get(url):
            return CATALOG

        plugin._get = get
        plugin._state_file.unlink(missing_ok=True)

        with patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client([])
        ):
            await plugin.initialize()
            provider = manager.inst_map[make_config("go", "kimi-k3")["id"]]
            client = provider._create_http_client({"proxy": ""})
            hook = client.event_hooks["request"][-1]
            await client.aclose()

            unknown_origin = httpx.Request(
                "POST",
                "https://evil.example/chat/completions",
                content=json.dumps({"model": "kimi-k3"}),
            )
            with self.assertRaises(ValueError):
                await hook(unknown_origin)

            unknown_model = httpx.Request(
                "POST",
                BASES["go"] + "/chat/completions",
                content=json.dumps({"model": "not-in-catalog"}),
            )
            with self.assertRaises(ValueError):
                await hook(unknown_model)

            valid = httpx.Request(
                "POST",
                BASES["go"] + "/chat/completions",
                content=json.dumps({"model": "kimi-k3"}),
                headers={"x-astrbot-conversation-id": "conversation-A"},
            )
            await hook(valid)
            self.assertTrue(valid.headers["x-opencode-session"].startswith("astrbot-"))
            self.assertNotIn("x-astrbot-conversation-id", valid.headers)
            self.assertEqual(valid.headers["user-agent"], USER_AGENT)
            await plugin.terminate()

    async def test_usage_page_api(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, stats = _make_plugin(manager, conf)

        self.assertEqual(len(stats["routes"]), 2)
        route, handler, methods, _desc = stats["routes"][0]
        self.assertEqual(route, f"/{PLUGIN_NAME}/usage")
        self.assertEqual(methods, ["GET"])
        self.assertEqual(handler.__self__, plugin)
        dash_route, dash_handler, dash_methods, _dash_desc = stats["routes"][1]
        self.assertEqual(dash_route, f"/{PLUGIN_NAME}/dashboard")
        self.assertEqual(dash_methods, ["GET"])
        self.assertEqual(dash_handler.__self__, plugin)

        calls = []

        async def usage_get(url):
            calls.append(url)
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        request = SimpleNamespace(query={}, username="admin")
        with patch.object(plugin_main, "request", request):
            response = await plugin.page_usage()
            self.assertEqual(response.status_code, 200)
            body = json.loads(response.body)
            self.assertTrue(body["usable"])
            self.assertEqual([w["key"] for w in body["windows"]], ["rolling", "weekly", "monthly"])
            self.assertEqual(body["windows"][0]["label"], "5 小时")
            self.assertEqual(body["windows"][0]["percent"], 37)
            self.assertTrue(body["windows"][2]["rate_limited"])
            self.assertFalse(body["cached"])
            self.assertTrue(body["fetched_at"].endswith("Z"))
            self.assertEqual(calls, [USAGE])
            self.assertNotIn("mock-not-a-real-token", response.body.decode("utf-8"))

            # Second call within the TTL is served from cache.
            cached = await plugin.page_usage()
            cached_body = json.loads(cached.body)
            self.assertTrue(cached_body["cached"])
            self.assertEqual(len(calls), 1)

            # Missing key and upstream errors produce friendly JSON errors.
            no_key = OpenCodeProviderPlugin(
                SimpleNamespace(provider_manager=manager), dict(conf, api_key="")
            )
            missing = await no_key.page_usage()
            self.assertEqual(missing.status_code, 400)
            self.assertIn("API Key", json.loads(missing.body)["message"])

            async def upstream_down(url):
                raise OpenCodeHTTPError(429)

            plugin._get = upstream_down
            plugin._usage_cache = None
            failed = await plugin.page_usage()
            self.assertEqual(failed.status_code, 502)
            self.assertIn("请求过于频繁", json.loads(failed.body)["message"])

            # An unauthenticated caller is rejected before any upstream call.
            anonymous = SimpleNamespace(query={}, username="")
            with patch.object(plugin_main, "request", anonymous):
                denied = await plugin.page_usage()
            self.assertEqual(denied.status_code, 403)
            self.assertIn("未授权", json.loads(denied.body)["message"])
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    @staticmethod
    def _usage_csv_for_today() -> str:
        today = datetime.now(timezone.utc).date()
        # Keep both fixture days inside the current UTC month so month-to-date
        # budget assertions hold on the first day of any month.
        yday = max(today - timedelta(days=1), today.replace(day=1)).isoformat()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )
        rows = [
            f"{yday},member,user_a,Ada,opencode-go,deepseek-v4.1-flash,10,1000,200,500,0,0,150000000,1.50",
            f"{tday},member,user_a,Ada,opencode,claude-haiku-5-5,5,400,100,0,0,0,100000000,1.00",
            f"{tday},service_account,svc1,CI,opencode-go,gpt-6-luna,2,200,50,0,0,0,50000000,0.50",
        ]
        return "\r\n".join([header, *rows]) + "\r\n"

    async def test_dashboard_api(self):
        manager = _make_manager()
        self._reset()
        # Seed the Go source/model rows the dashboard reads its configured models
        # from (the plugin does not need to be initialized just to render them).
        astrbot_config["provider_sources"][:] = [make_source("go")]
        astrbot_config["provider"][:] = [
            native_model("go", "deepseek-v4.1-flash"),
            native_model("go", "beam-contributor", enable=False),
        ]
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, stats = _make_plugin(manager, conf)
        self.assertEqual(
            [r[0] for r in stats["routes"]],
            [
                f"/{PLUGIN_NAME}/usage",
                f"/{PLUGIN_NAME}/dashboard",
            ],
        )

        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = ["usage:read", "budgets:read", "members:read", "models:read"]
        api_calls: list[str] = []
        csv_calls: list[str] = []
        usage_calls: list[str] = []
        go_model_calls = 0

        async def fake_api_get(url, key=None):
            nonlocal go_model_calls
            api_calls.append(url)
            if url == CONSOLE_ME:
                return account
            if url == GO_MODELS:
                go_model_calls += 1
                return GO_MODELS_FIXTURE
            if url == CONSOLE_BUDGET_POLICIES:
                return BUDGETS_FIXTURE
            if url.startswith(CONSOLE_MEMBERS):
                return MEMBERS_FIXTURE
            raise AssertionError(f"unexpected api_get url: {url}")

        async def fake_csv(url, key):
            csv_calls.append(url)
            return self._usage_csv_for_today()

        async def usage_get(url):
            usage_calls.append(url)
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        query: dict = {}
        request = SimpleNamespace(query=query, username="admin")
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "request", request),
        ):
            response = await plugin.page_dashboard()
            self.assertEqual(response.status_code, 200)
            body = json.loads(response.body)

            self.assertEqual(body["range"], "7d")
            self.assertEqual(
                [w["key"] for w in body["usage"]["windows"]], ["rolling", "weekly", "monthly"]
            )
            self.assertEqual(body["account"]["workspace"]["name"], "Acme Inc.")
            self.assertTrue(body["account"]["available"])
            self.assertNotIn("ada@example.com", response.body.decode("utf-8"))
            self.assertNotIn("oc_sk_1a2b", response.body.decode("utf-8"))
            self.assertTrue(body["models"]["available"])
            self.assertEqual(
                [m["id"] for m in body["models"]["items"]],
                ["deepseek-v4.1-flash", "beam-contributor"],
            )
            self.assertEqual(body["models"]["items"][0]["monthly_usage"]["go"], 100.0)
            self.assertTrue(body["models"]["items"][1]["free"])

            export = body["usage_export"]
            self.assertTrue(export["available"])
            self.assertEqual(export["totals"]["requests"], 17)
            self.assertAlmostEqual(export["totals"]["cost_usd"], 3.0)
            self.assertEqual(export["totals"]["cache_read_tokens"], 500)
            self.assertEqual(export["totals"]["cache_write_tokens"], 0)
            self.assertEqual(len(export["days"]), 7)
            self.assertEqual(export["top_models"][0]["model"], "deepseek-v4.1-flash")
            self.assertAlmostEqual(export["top_models"][0]["share"], 0.5)
            self.assertIn("range=90d", csv_calls[0])

            budgets = body["budgets"]
            self.assertTrue(budgets["available"])
            self.assertTrue(budgets["spend_available"])
            self.assertEqual(budgets["count"], 5)
            self.assertAlmostEqual(budgets["month_spend"], 3.0)
            workspace_rule = budgets["policies"][0]["rules"][0]
            self.assertAlmostEqual(workspace_rule["spent"], 3.0)
            tags_rule = budgets["policies"][1]["rules"][0]
            self.assertEqual(budgets["policies"][1]["audience"]["label"], "标签：platform")
            self.assertAlmostEqual(tags_rule["spent"], 2.5)
            self.assertEqual(tags_rule["worst"]["name"], "Ada")
            sa_rule = budgets["policies"][2]["rules"][0]
            self.assertAlmostEqual(sa_rule["spent"], 0.5)
            vendor_rule = budgets["policies"][3]["rules"][0]
            self.assertIsNone(vendor_rule["spent"])
            self.assertIn("供应商/价格", vendor_rule["reason"])
            expired_rule = budgets["policies"][4]["rules"][0]
            self.assertTrue(expired_rule["expired"])
            self.assertIsNone(expired_rule["spent"])
            self.assertIsNone(expired_rule["within"])
            self.assertIn("已过期", expired_rule["reason"])
            self.assertEqual(body["warnings"], [])

            # Second call: everything served from caches.
            before = (len(api_calls), len(csv_calls), len(usage_calls))
            go_before = go_model_calls
            again = json.loads((await plugin.page_dashboard()).body)
            self.assertEqual((len(api_calls), len(csv_calls), len(usage_calls)), before)
            self.assertTrue(again["usage"]["cached"])

            # Local model toggles show up immediately even while the catalog
            # metadata cache is warm (no extra GO_MODELS request).
            astrbot_config["provider"][1]["enable"] = True
            toggled = json.loads((await plugin.page_dashboard()).body)
            self.assertTrue(toggled["models"]["items"][1]["enabled"])
            self.assertEqual(go_model_calls, go_before)
            self.assertEqual(len(api_calls), before[0])

            # Range switch reuses the cached 90d export; refresh=1 bypasses caches.
            query["range"] = "30d"
            thirty = json.loads((await plugin.page_dashboard()).body)
            self.assertEqual(thirty["usage_export"]["range"], "30d")
            self.assertEqual(len(thirty["usage_export"]["days"]), 30)
            self.assertEqual(len(csv_calls), before[1])

            query["refresh"] = "1"
            await plugin.page_dashboard()
            self.assertGreater(len(api_calls), before[0])
            self.assertGreater(len(csv_calls), before[1])
            self.assertGreater(len(usage_calls), before[2])
            self.assertGreater(go_model_calls, go_before)
            await plugin.terminate()
            self.assertEqual(stats["routes"], [])

    async def test_dashboard_degrades_without_read_scopes(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, stats = _make_plugin(manager, conf)

        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = []
        account["permissions"] = "restricted"
        api_calls: list[str] = []

        async def fake_api_get(url, key=None):
            api_calls.append(url)
            if url == CONSOLE_ME:
                return account
            if url == GO_MODELS:
                return GO_MODELS_FIXTURE
            raise AssertionError(f"should not request {url}")

        async def usage_get(url):
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", side_effect=AssertionError("no export")),
            patch.object(plugin_main, "request", SimpleNamespace(query={}, username="admin")),
        ):
            body = json.loads((await plugin.page_dashboard()).body)
        self.assertTrue(body["usage"]["usable"])
        self.assertFalse(body["usage_export"]["available"])
        self.assertIn("usage:read", body["usage_export"]["reason"])
        self.assertFalse(body["budgets"]["available"])
        self.assertIn("budgets:read", body["budgets"]["reason"])
        self.assertEqual(api_calls, [CONSOLE_ME, GO_MODELS])
        self.assertTrue(any("usage:read" in w for w in body["warnings"]))
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_budgets_without_usage_scope(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, stats = _make_plugin(manager, conf)

        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = ["budgets:read", "members:read"]
        account["permissions"] = "restricted"
        api_calls: list[str] = []

        async def fake_api_get(url, key=None):
            api_calls.append(url)
            if url == CONSOLE_ME:
                return account
            if url == GO_MODELS:
                return GO_MODELS_FIXTURE
            if url == CONSOLE_BUDGET_POLICIES:
                return BUDGETS_FIXTURE
            if url.startswith(CONSOLE_MEMBERS):
                return MEMBERS_FIXTURE
            raise AssertionError(f"unexpected request {url}")

        async def usage_get(url):
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", side_effect=AssertionError("no export")),
            patch.object(plugin_main, "request", SimpleNamespace(query={}, username="admin")),
        ):
            body = json.loads((await plugin.page_dashboard()).body)

        self.assertFalse(body["usage_export"]["available"])
        self.assertIn("usage:read", body["usage_export"]["reason"])
        budgets = body["budgets"]
        self.assertTrue(budgets["available"])
        self.assertFalse(budgets["spend_available"])
        self.assertIsNone(budgets["month_spend"])
        self.assertEqual(budgets["count"], 5)
        workspace_rule = budgets["policies"][0]["rules"][0]
        self.assertIsNone(workspace_rule["spent"])
        self.assertIn("用量导出", workspace_rule["reason"])
        expired_rule = budgets["policies"][4]["rules"][0]
        self.assertTrue(expired_rule["expired"])
        self.assertIn("已过期", expired_rule["reason"])
        self.assertEqual(
            [u for u in api_calls if u == CONSOLE_BUDGET_POLICIES], [CONSOLE_BUDGET_POLICIES]
        )
        self.assertTrue(any(u.startswith(CONSOLE_MEMBERS) for u in api_calls))
        self.assertTrue(any("预算" in w and "用量导出" in w for w in body["warnings"]))
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_requires_api_key(self):
        manager = _make_manager()
        self._reset()
        plugin, _, stats = _make_plugin(manager, dict(BASE_CONF, api_key="", enable_zen=False))
        self.assertEqual(
            [r[0] for r in stats["routes"]], [f"/{PLUGIN_NAME}/usage", f"/{PLUGIN_NAME}/dashboard"]
        )
        with patch.object(plugin_main, "request", SimpleNamespace(query={}, username="admin")):
            response = await plugin.page_dashboard()
            self.assertEqual(response.status_code, 400)
            self.assertIn("API Key", json.loads(response.body)["message"])
            usage_response = await plugin.page_usage()
            self.assertEqual(usage_response.status_code, 400)
        with patch.object(plugin_main, "request", SimpleNamespace(query={}, username="")):
            denied = await plugin.page_dashboard()
            self.assertEqual(denied.status_code, 403)
            self.assertIn("未授权", json.loads(denied.body)["message"])
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_route_ownership_on_hot_reload(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin_a, context, stats = _make_plugin(manager, conf)
        # Simulate hot reload: the replacement instance registers first.
        plugin_b = OpenCodeProviderPlugin(context, conf)
        self.assertEqual(len(stats["routes"]), 2)
        self.assertTrue(all(api[1].__self__ is plugin_b for api in stats["routes"]))

        # Terminating the old instance must not remove the replacement's routes.
        await plugin_a.terminate()
        self.assertEqual(len(stats["routes"]), 2)
        self.assertTrue(all(api[1].__self__ is plugin_b for api in stats["routes"]))
        await plugin_b.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_register_usage_page_rolls_back_partial_failure(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)

        context = _make_context(manager)
        context.registered_web_apis = []
        calls: list[str] = []

        def register(route, handler, methods, desc):
            calls.append(route)
            if len(calls) == 1:
                context.registered_web_apis.append((route, handler, methods, desc))
            else:
                raise RuntimeError("boom")

        context.register_web_api = register
        OpenCodeProviderPlugin(context, conf)
        self.assertEqual(calls, [f"/{PLUGIN_NAME}/usage", f"/{PLUGIN_NAME}/dashboard"])
        self.assertEqual(context.registered_web_apis, [])

        # When a hot reload fails halfway, handlers replaced by this attempt are
        # rolled back and the previous instance's handlers are restored.
        old_handler = lambda: None  # noqa: E731
        old_entry = (f"/{PLUGIN_NAME}/usage", old_handler, ["GET"], "old")
        context = _make_context(manager)
        context.registered_web_apis = [old_entry]
        calls = []

        def register_restore(route, handler, methods, desc):
            calls.append(route)
            if len(calls) == 2:
                raise RuntimeError("boom")
            for idx, api in enumerate(context.registered_web_apis):
                if api[0] == route and api[2] == methods:
                    context.registered_web_apis[idx] = (route, handler, methods, desc)
                    return
            context.registered_web_apis.append((route, handler, methods, desc))

        context.register_web_api = register_restore
        OpenCodeProviderPlugin(context, conf)
        self.assertEqual(context.registered_web_apis, [old_entry])

    async def test_dashboard_cache_races(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF, enable_zen=False))
        plugin._account_cache = None
        plugin._account_gen = 0

        # A key rotated mid-fetch must not publish the old workspace under the
        # new key.
        gate = asyncio.Event()

        async def slow_get(url, key=None):
            await gate.wait()
            return copy.deepcopy(ACCOUNT_FIXTURE)

        with patch.object(plugin_main, "api_get", slow_get):
            task = asyncio.create_task(plugin._account_cached(force=True))
            await asyncio.sleep(0.01)
            plugin.config["api_key"] = "rotated-token"
            gate.set()
            await task
        self.assertIsNone(plugin._account_cache)

        # Overlapping requests: an older response completing last must not
        # overwrite the newer snapshot.
        plugin.config["api_key"] = BASE_CONF["api_key"]
        plugin._account_cache = None
        plugin._account_gen = 0
        gate2 = asyncio.Event()
        started = 0
        newer = copy.deepcopy(ACCOUNT_FIXTURE)
        newer["workspace"]["name"] = "New Workspace"
        older = copy.deepcopy(ACCOUNT_FIXTURE)
        older["workspace"]["name"] = "Old Workspace"

        async def racing_get(url, key=None):
            nonlocal started
            started += 1
            if started == 1:
                await gate2.wait()
                return older
            return newer

        with patch.object(plugin_main, "api_get", racing_get):
            first = asyncio.create_task(plugin._account_cached(force=True))
            await asyncio.sleep(0.01)
            second = asyncio.create_task(plugin._account_cached(force=True))
            for _ in range(50):
                if plugin._account_cache is not None:
                    break
                await asyncio.sleep(0.01)
            gate2.set()
            await asyncio.gather(first, second)
        self.assertIsNotNone(plugin._account_cache)
        self.assertEqual(plugin._account_cache[2]["workspace"]["name"], "New Workspace")
        await plugin.terminate()

    async def test_api_get_csv_streams_and_limits(self):
        class FakeStreamResponse:
            def __init__(self, status=200, chunks=(), headers=None):
                self.status_code = status
                self.headers = headers or {}
                self._chunks = chunks

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def aiter_bytes(self):
                for chunk in self._chunks:
                    yield chunk

        class FakeAsyncClient:
            def __init__(self, response):
                self._response = response

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def stream(self, method, url, headers=None):
                return self._response

        def client_for(response):
            return lambda **kwargs: FakeAsyncClient(response)

        with patch.object(
            plugin_main.httpx,
            "AsyncClient",
            client_for(FakeStreamResponse(chunks=[b"day,user_type\r\n", b"2026-12-15,member\r\n"])),
        ):
            text = await plugin_main.api_get_csv("https://opencode.ai/export", "k")
        self.assertEqual(text, "day,user_type\r\n2026-12-15,member\r\n")

        with (
            patch.object(plugin_main, "MAX_CSV_BYTES", 10),
            patch.object(
                plugin_main.httpx,
                "AsyncClient",
                client_for(FakeStreamResponse(chunks=[b"123456", b"789012"])),
            ),
            self.assertRaises(ValueError) as raised,
        ):
            await plugin_main.api_get_csv("https://opencode.ai/export", "k")
        self.assertIn("过大", str(raised.exception))

        with (
            patch.object(plugin_main, "MAX_CSV_BYTES", 10),
            patch.object(
                plugin_main.httpx,
                "AsyncClient",
                client_for(FakeStreamResponse(chunks=[], headers={"Content-Length": "11"})),
            ),
            self.assertRaises(ValueError),
        ):
            await plugin_main.api_get_csv("https://opencode.ai/export", "k")

        with (
            patch.object(
                plugin_main.httpx,
                "AsyncClient",
                client_for(FakeStreamResponse(status=429, headers={"Retry-After": "7"})),
            ),
            self.assertRaises(OpenCodeHTTPError) as failed,
        ):
            await plugin_main.api_get_csv("https://opencode.ai/export", "k")
        self.assertEqual(failed.exception.status, 429)
        self.assertEqual(failed.exception.retry_after, "7")

    async def test_dashboard_pins_credential_across_key_rotation(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, stats = _make_plugin(manager, conf)

        account_a = copy.deepcopy(ACCOUNT_FIXTURE)
        account_a["scopes"] = ["usage:read", "budgets:read", "members:read"]
        account_b = copy.deepcopy(account_a)
        account_b["workspace"]["name"] = "Workspace B"
        budgets_a = [
            {
                "id": "pa",
                "audience": {"mode": "workspace"},
                "rules": [
                    {
                        "kind": "budget",
                        "limitDollars": 100,
                        "period": "month",
                        "scope": "combined",
                        "per": "set",
                        "selector": {},
                    }
                ],
            }
        ]
        budgets_b = [
            {
                "id": "pb",
                "audience": {"mode": "workspace"},
                "rules": [
                    {
                        "kind": "budget",
                        "limitDollars": 10,
                        "period": "month",
                        "scope": "combined",
                        "per": "set",
                        "selector": {},
                    }
                ],
            }
        ]
        members = {"items": [{"id": "user_a", "name": "Ada", "tags": ["platform"]}], "total": 1}
        today = datetime.now(timezone.utc).date()
        yday = max(today - timedelta(days=1), today.replace(day=1)).isoformat()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )

        def csv_for(key):
            if key == "key-b":
                rows = [f"{tday},member,user_b,Bee,opencode,model-b,3,300,60,0,0,0,750000000,7.50"]
            else:
                rows = [
                    f"{yday},member,user_a,Ada,opencode-go,model-a,10,1000,200,0,0,0,150000000,1.50"
                ]
            return "\r\n".join([header, *rows]) + "\r\n"

        gate = asyncio.Event()
        export_started = asyncio.Event()
        keys_seen: list[str] = []

        async def fake_api_get(url, key=None):
            keys_seen.append(key)
            if url == CONSOLE_ME:
                return account_b if key == "key-b" else account_a
            if url == GO_MODELS:
                return GO_MODELS_FIXTURE
            if url == CONSOLE_BUDGET_POLICIES:
                return budgets_b if key == "key-b" else budgets_a
            if url.startswith(CONSOLE_MEMBERS):
                return members
            raise AssertionError(f"unexpected api_get {url}")

        async def fake_csv(url, key):
            if key == "key-a":
                export_started.set()
                await gate.wait()
            return csv_for(key)

        async def usage_get(url):
            return USAGE_FIXTURE

        plugin.config["api_key"] = "key-a"
        plugin._get = usage_get
        plugin._usage_cache = None
        request = SimpleNamespace(query={}, username="admin")
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "request", request),
            patch.object(plugin_main, "budget_next_boundary", lambda *a, **k: 300.0),
        ):
            task = asyncio.create_task(plugin.page_dashboard())
            await asyncio.wait_for(export_started.wait(), timeout=2)
            # Rotate the credential while the first workspace export is in flight.
            plugin.config["api_key"] = "key-b"
            gate.set()
            response = await asyncio.wait_for(task, timeout=3)

        self.assertEqual(response.status_code, 200)
        body = json.loads(response.body)
        decoded = response.body.decode("utf-8")
        # The response must describe workspace B only, never a mix of A's rows
        # with B's policies.
        self.assertEqual(body["account"]["workspace"]["name"], "Workspace B")
        self.assertAlmostEqual(body["usage_export"]["totals"]["cost_usd"], 7.5)
        self.assertEqual(body["usage_export"]["totals"]["requests"], 3)
        rule = body["budgets"]["policies"][0]["rules"][0]
        self.assertEqual(rule["limit"], 10.0)
        self.assertAlmostEqual(rule["spent"], 7.5)
        self.assertNotIn("Acme Inc.", decoded)
        self.assertNotIn("model-a", decoded)
        self.assertIn("key-a", keys_seen)
        self.assertIn("key-b", keys_seen)
        # Only the new credential's snapshot remains cached.
        self.assertEqual(plugin._account_cache[1], "key-b")
        self.assertEqual(plugin._export_cache[1], "key-b")
        self.assertEqual(plugin._budgets_cache[1], "key-b")
        self.assertEqual(plugin._budget_result_cache[1][0], "key-b")
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_offloads_and_caches_aggregation(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF, enable_zen=False)
        plugin, _, stats = _make_plugin(manager, conf)
        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = ["usage:read", "budgets:read", "members:read"]

        async def fake_api_get(url, key=None):
            if url == CONSOLE_ME:
                return account
            if url == GO_MODELS:
                return GO_MODELS_FIXTURE
            if url == CONSOLE_BUDGET_POLICIES:
                return BUDGETS_FIXTURE
            if url.startswith(CONSOLE_MEMBERS):
                return MEMBERS_FIXTURE
            raise AssertionError(f"unexpected api_get {url}")

        async def fake_csv(url, key):
            return self._usage_csv_for_today()

        async def usage_get(url):
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        original_budgets = plugin_main.budgets_payload
        original_summary = plugin_main.summarize_usage
        calls = {"budgets": 0, "summary": 0}

        def slow_budgets(*args, **kwargs):
            calls["budgets"] += 1
            time.sleep(0.15)
            return original_budgets(*args, **kwargs)

        def counting_summary(*args, **kwargs):
            calls["summary"] += 1
            return original_summary(*args, **kwargs)

        ticks = 0
        stop = False

        async def ticker():
            nonlocal ticks
            while not stop:
                ticks += 1
                await asyncio.sleep(0.01)

        query: dict = {}
        request = SimpleNamespace(query=query, username="admin")
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "request", request),
            patch.object(plugin_main, "budgets_payload", slow_budgets),
            patch.object(plugin_main, "summarize_usage", counting_summary),
            patch.object(plugin_main, "budget_next_boundary", lambda *a, **k: 300.0),
        ):
            ticker_task = asyncio.create_task(ticker())
            first = json.loads((await plugin.page_dashboard()).body)
            stop = True
            await ticker_task
            self.assertTrue(first["budgets"]["available"])
            self.assertTrue(first["usage_export"]["available"])
            self.assertEqual(calls["budgets"], 1)
            self.assertEqual(calls["summary"], 1)
            # The sleep inside the aggregation ran in a worker thread: the event
            # loop kept servicing this ticker instead of blocking.
            self.assertGreater(ticks, 3)

            # Cached upstream snapshots + derived aggregates: no recomputation.
            second = json.loads((await plugin.page_dashboard()).body)
            self.assertEqual(calls["budgets"], 1)
            self.assertEqual(calls["summary"], 1)
            self.assertTrue(second["usage"]["cached"])

            # Manual refresh bypasses the derived caches too.
            query["refresh"] = "1"
            await plugin.page_dashboard()
            self.assertEqual(calls["budgets"], 2)
            self.assertEqual(calls["summary"], 2)
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_summary_cache_bound_to_credential_and_snapshot(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF, enable_zen=False))
        today = datetime.now(timezone.utc).date()
        yday = max(today - timedelta(days=1), today.replace(day=1)).isoformat()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )

        def csv_for(key):
            if key == "key-b":
                rows = [f"{tday},member,user_b,Bee,opencode,model-b,3,300,60,0,0,0,750000000,7.50"]
            else:
                rows = [
                    f"{yday},member,user_a,Ada,opencode-go,model-a,10,1000,200,0,0,0,2500000000,25.00"
                ]
            return "\r\n".join([header, *rows]) + "\r\n"

        async def fake_csv(url, key):
            return csv_for(key)

        original_summary = plugin_main.summarize_usage
        gate = threading.Event()
        calls = {"n": 0}

        def gated_summary(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                gate.wait(timeout=3)
            return original_summary(*args, **kwargs)

        plugin._export_cache = None
        plugin._summary_cache = {}
        plugin.config["api_key"] = "key-a"
        request = SimpleNamespace(query={}, username="admin")
        with (
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "summarize_usage", gated_summary),
            patch.object(plugin_main, "request", request),
            patch.object(plugin_main, "budget_next_boundary", lambda *a, **k: 300.0),
            patch.object(plugin_main, "_utc_now_iso", lambda: "2026-12-15T10:00:00Z"),
        ):
            rows_a, fetched_a, snap_a = await plugin._export_rows_cached(force=True, key="key-a")
            # Workspace A's summary worker starts (blocked) while A is current.
            stale_task = asyncio.create_task(
                plugin._usage_summary_cached(rows_a, "7d", fetched_a, key="key-a", snapshot=snap_a)
            )
            for _ in range(100):
                if calls["n"] == 1:
                    break
                await asyncio.sleep(0.01)
            # Rotate to B and fetch a new export in the same wall-clock second.
            plugin.config["api_key"] = "key-b"
            rows_b, fetched_b, snap_b = await plugin._export_rows_cached(force=True, key="key-b")
            self.assertEqual(fetched_a, fetched_b)
            self.assertNotEqual(snap_a, snap_b)
            # Let A's superseded worker finish; it must not repopulate the cache.
            gate.set()
            stale = await asyncio.wait_for(stale_task, timeout=3)
            self.assertAlmostEqual(stale["totals"]["cost_usd"], 25.0)
            self.assertEqual(plugin._summary_cache, {})
            # B's aggregate is bound to B's key + snapshot, never A's.
            sum_b = await plugin._usage_summary_cached(
                rows_b, "7d", fetched_b, key="key-b", snapshot=snap_b
            )
            self.assertAlmostEqual(sum_b["totals"]["cost_usd"], 7.5)
            self.assertEqual(sum_b["totals"]["requests"], 3)
            self.assertEqual(sum_b["top_models"][0]["model"], "model-b")
            # Cached reuse for the current key+snapshot.
            sum_b_again = await plugin._usage_summary_cached(
                rows_b, "7d", fetched_b, key="key-b", snapshot=snap_b
            )
            self.assertIs(sum_b_again, sum_b)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(
                list(plugin._summary_cache), [("key-b", snap_b, "7d", today.isoformat())]
            )
        await plugin.terminate()

    async def test_dashboard_budget_cache_uses_input_snapshots_and_rejects_stale(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF, enable_zen=False))
        key = BASE_CONF["api_key"]
        today = datetime.now(timezone.utc).date()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )
        rows_csv = (
            header
            + "\r\n"
            + f"{tday},member,user_a,Ada,opencode-go,model-a,10,1000,200,0,0,0,2500000000,25.00"
            + "\r\n"
        )

        def policy(limit):
            return [
                {
                    "id": f"p_{limit}",
                    "audience": {"mode": "workspace"},
                    "rules": [
                        {
                            "kind": "budget",
                            "limitDollars": limit,
                            "period": "month",
                            "scope": "combined",
                            "per": "set",
                            "selector": {},
                        }
                    ],
                }
            ]

        gate = asyncio.Event()
        started = asyncio.Event()
        policy_calls = 0

        async def fake_api_get(url, key_arg=None):
            nonlocal policy_calls
            if url == CONSOLE_BUDGET_POLICIES:
                policy_calls += 1
                if policy_calls == 1:
                    started.set()
                    await gate.wait()
                    return policy(100)
                return policy(10)
            raise AssertionError(f"unexpected api_get {url}")

        async def fake_csv(url, key_arg):
            return rows_csv

        plugin.config["api_key"] = key
        plugin._export_cache = None
        plugin._budgets_cache = None
        plugin._budget_result_cache = None
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "budget_next_boundary", lambda *a, **k: 300.0),
        ):
            rows, _fetched, export_snap = await plugin._export_rows_cached(force=True, key=key)
            first = asyncio.create_task(plugin._budget_policies_cached(force=True, key=key))
            await asyncio.wait_for(started.wait(), timeout=2)
            second = asyncio.create_task(plugin._budget_policies_cached(force=True, key=key))
            policies_new, token_new = await asyncio.wait_for(second, timeout=2)
            gate.set()
            policies_old, token_old = await asyncio.wait_for(first, timeout=2)
            # The raw policy cache keeps the newer response; tokens are distinct.
            self.assertIs(plugin._budgets_cache[2], policies_new)
            self.assertEqual(plugin._budgets_cache[3], token_new)
            self.assertNotEqual(token_old, token_new)

            # A superseded caller (old token) returns its own view but must not
            # publish it: its inputs are no longer current.
            stale = await plugin._budget_result_cached(
                policies_old,
                rows,
                None,
                key=key,
                export_snapshot=export_snap,
                policies_snapshot=token_old,
                members_snapshot=None,
                members_required=False,
            )
            self.assertIsNone(plugin._budget_result_cache)
            self.assertEqual(stale["policies"][0]["rules"][0]["limit"], 100.0)
            self.assertTrue(stale["policies"][0]["rules"][0]["within"])

            # The current caller caches under the actual input snapshot IDs.
            fresh = await plugin._budget_result_cached(
                policies_new,
                rows,
                None,
                key=key,
                export_snapshot=export_snap,
                policies_snapshot=token_new,
                members_snapshot=None,
                members_required=False,
            )
            self.assertIsNotNone(plugin._budget_result_cache)
            cache_key = plugin._budget_result_cache[1]
            self.assertEqual(cache_key[0], key)
            self.assertEqual(cache_key[1], export_snap)
            self.assertEqual(cache_key[2], token_new)
            self.assertAlmostEqual(fresh["policies"][0]["rules"][0]["spent"], 25.0)
            self.assertEqual(fresh["policies"][0]["rules"][0]["limit"], 10.0)
            self.assertFalse(fresh["policies"][0]["rules"][0]["within"])

            # Same snapshots reuse the cached result; a changed policy token misses.
            again = await plugin._budget_result_cached(
                policies_new,
                rows,
                None,
                key=key,
                export_snapshot=export_snap,
                policies_snapshot=token_new,
                members_snapshot=None,
                members_required=False,
            )
            self.assertIs(plugin._budget_result_cache[2], again)
        await plugin.terminate()

    async def test_api_get_accepts_json_arrays(self):
        class FakeResponse:
            def __init__(self, payload):
                self.status_code = 200
                self.headers = {}
                self._payload = payload
                self.content = json.dumps(payload).encode()

            def json(self):
                return self._payload

        class FakeClient:
            payload = [{"id": "policy_1", "rules": []}]

            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, headers=None):
                return FakeResponse(self.payload)

        with patch.object(plugin_main.httpx, "AsyncClient", FakeClient):
            payload = await plugin_main.api_get(
                "https://opencode.ai/console/api/v2/budget-policies", "k"
            )
        self.assertEqual(payload, [{"id": "policy_1", "rules": []}])

        FakeClient.payload = {"ok": True}
        with patch.object(plugin_main.httpx, "AsyncClient", FakeClient):
            payload = await plugin_main.api_get("https://opencode.ai/console/api/v2/me", "k")
        self.assertEqual(payload, {"ok": True})

    async def test_group_chat_commands_hide_account_details(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF, enable_zen=False))
        group_event = _FakeEvent("123456")
        replies = [reply async for reply in plugin.setup(group_event)]
        self.assertEqual(len(replies), 1)
        self.assertIn("私聊", replies[0])
        replies = [reply async for reply in plugin.usage(group_event)]
        self.assertIn("私聊", replies[0])

        private_event = _FakeEvent("")
        self.assertFalse(OpenCodeProviderPlugin._in_group(private_event))
        self.assertTrue(OpenCodeProviderPlugin._in_group(group_event))


if __name__ == "__main__":
    unittest.main()
