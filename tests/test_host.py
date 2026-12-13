"""Actual AstrBot 4.30.x host adapter integration, upstream HTTP mocked.

These tests exercise the real ``ProviderManager``/dashboard service code paths
and therefore require a full AstrBot installation (see .github/workflows/ci.yml).
Host-independent policy tests live in ``test_core.py``.
"""

import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from astrbot.core import astrbot_config
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.register import provider_cls_map
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.dashboard.services.config_service import ProviderConfigService
from astrbot_plugin_opencode_provider.core import (
    ADAPTER,
    BASES,
    SOURCE_IDS,
    USER_AGENT,
    make_config,
)
from astrbot_plugin_opencode_provider.main import OpenCodeProvider, OpenCodeProviderPlugin
from astrbot_plugin_opencode_provider.tests.test_core import CATALOG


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
    return OpenCodeProviderPlugin(context, conf), context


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
        plugin, context = _make_plugin(manager, conf)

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
        plugin, context = _make_plugin(manager, conf)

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
        plugin, context = _make_plugin(manager, conf)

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
        plugin, _ = _make_plugin(manager, conf)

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
        plugin, context = _make_plugin(manager, conf)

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
        plugin, context = _make_plugin(manager, conf)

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
        plugin, context = _make_plugin(manager, conf)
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
        plugin, _ = _make_plugin(manager, conf)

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
        plugin, context = _make_plugin(manager, conf)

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
        plugin, _ = _make_plugin(manager, conf)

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

    async def test_group_chat_commands_hide_account_details(self):
        manager = _make_manager()
        self._reset()
        plugin, _ = _make_plugin(manager, dict(BASE_CONF, enable_zen=False))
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
