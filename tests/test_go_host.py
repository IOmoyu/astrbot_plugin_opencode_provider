"""Real AstrBot manager tests for the backport-to-native Go handoff (no network)."""

import copy
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from astrbot.core import astrbot_config
from astrbot.core.provider.register import provider_cls_map
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot_plugin_opencode_provider.compat import GO_HOST_MODULE, NATIVE_GO_TYPE
from astrbot_plugin_opencode_provider.core import BASES, USAGE, make_source, native_model
from astrbot_plugin_opencode_provider.go_handoff import GO_CATALOG, GO_SOURCE_ID, LEGACY_SOURCE_ID
from astrbot_plugin_opencode_provider.tests.test_host import (
    BASE_CONF,
    _FakeEvent,
    _make_manager,
    _make_plugin,
    _mock_transport_client,
)

HAS_HOST_GO = importlib.util.find_spec(GO_HOST_MODULE) is not None
PLUGIN_API = "astrbot_plugin_opencode_provider.main.api_get"


class GoHostTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        original = {k: astrbot_config[k] for k in ("provider_sources", "provider")}
        self.addCleanup(astrbot_config.update, original)
        astrbot_config["provider_sources"] = []
        astrbot_config["provider"] = []
        self.manager = _make_manager()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.requests = []
        patcher = patch.object(
            ProviderOpenAIOfficial, "_create_http_client", _mock_transport_client(self.requests)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def plugin(self, **conf):
        obj, _ = _make_plugin(self.manager, {**BASE_CONF, **conf})
        obj._state_file = Path(self.temp.name) / "native-models.json"
        self.addAsyncCleanup(obj.terminate)
        return obj

    async def test_fresh_setup_respects_host_ownership_and_does_not_reseed(self):
        plugin = self.plugin(sync_on_startup=False)
        upstream = AsyncMock(
            return_value={
                "data": [{"id": "go-demo", "type": "chat"}, {"id": "skip", "type": "embedding"}]
            }
        )
        with patch(PLUGIN_API, upstream):
            await plugin.initialize()
            upstream.assert_not_awaited()
            self.assertEqual(astrbot_config["provider"], [])
            await anext(plugin.setup(_FakeEvent()))
            if HAS_HOST_GO:
                upstream.assert_not_awaited()
                self.assertEqual(astrbot_config["provider_sources"], [])
                self.assertEqual(astrbot_config["provider"], [])
                self.assertEqual(
                    provider_cls_map[NATIVE_GO_TYPE].cls_type.__module__, GO_HOST_MODULE
                )
            else:
                upstream.assert_awaited_once_with(GO_CATALOG, BASE_CONF["api_key"])
                [source] = astrbot_config["provider_sources"]
                [row] = astrbot_config["provider"]
                self.assertEqual((source["id"], source["type"]), (GO_SOURCE_ID, NATIVE_GO_TYPE))
                self.assertEqual(
                    (row["model"], row["provider_source_id"]), ("go-demo", GO_SOURCE_ID)
                )
                self.assertIn(row["id"], self.manager.inst_map)
            before = copy.deepcopy((astrbot_config["provider_sources"], astrbot_config["provider"]))
            calls = upstream.await_count
            await anext(plugin.setup(_FakeEvent()))
            await plugin.terminate()
            self.assertEqual(upstream.await_count, calls)
            self.assertEqual(
                (astrbot_config["provider_sources"], astrbot_config["provider"]), before
            )

    async def test_migration_then_key_rotation_reaches_real_chat_and_preserves_ids(self):
        old = make_source("go")
        astrbot_config["provider_sources"].append(old)
        active = native_model("go", "go-chat", provider_id="user-selected")
        active["key"] = [BASE_CONF["api_key"]]
        disabled = native_model("go", "go-off", provider_id="user-disabled", enable=False)
        astrbot_config["provider"].extend((active, disabled))
        plugin = self.plugin()
        with patch(PLUGIN_API, new_callable=AsyncMock) as get:
            await plugin.initialize()
            get.assert_not_awaited()
        [source] = astrbot_config["provider_sources"]
        self.assertEqual((source["id"], source["type"]), (LEGACY_SOURCE_ID, NATIVE_GO_TYPE))
        self.assertEqual(
            [p["id"] for p in astrbot_config["provider"]], ["user-selected", "user-disabled"]
        )
        row, off = astrbot_config["provider"]
        self.assertNotIn("key", row)
        self.assertFalse(off["enable"])
        self.assertNotIn(off["id"], self.manager.inst_map)
        source["key"] = ["rotated-fake-key"]
        await self.manager.reload(row)
        self.assertEqual(self.manager.get_merged_provider_config(row)["key"], source["key"])
        instance = self.manager.inst_map[row["id"]]
        owner = GO_HOST_MODULE if HAS_HOST_GO else "astrbot_plugin_opencode_provider.go_backport"
        self.assertEqual(type(instance).__module__, owner)
        reply = await instance.text_chat(prompt="fixture", conversation_id="chat-A")
        self.assertEqual(reply.completion_text, "mock coding response")
        [req] = self.requests
        self.assertEqual(str(req.url), BASES["go"] + "/chat/completions")
        self.assertEqual(req.headers["authorization"], "Bearer rotated-fake-key")
        self.assertEqual(req.headers["x-opencode-session"], "chat-A")

        await plugin.terminate()
        self.assertEqual(astrbot_config["provider_sources"][0]["key"], ["rotated-fake-key"])
        self.assertEqual(astrbot_config["provider"], [row, off])
        if HAS_HOST_GO:
            self.assertIs(self.manager.inst_map[row["id"]], instance)
            self.assertEqual(provider_cls_map[NATIVE_GO_TYPE].cls_type.__module__, GO_HOST_MODULE)
        else:
            self.assertNotIn(row["id"], self.manager.inst_map)
            reloaded = self.plugin(api_key="", sync_on_startup=False)
            with patch(PLUGIN_API, new_callable=AsyncMock) as get:
                await reloaded.initialize()
                get.assert_not_awaited()
            self.assertEqual(self.manager.inst_map[row["id"]].api_keys, ["rotated-fake-key"])

    async def test_conflicting_legacy_credentials_leave_config_unchanged(self):
        astrbot_config["provider_sources"].append(make_source("go"))
        row = native_model("go", "go-chat")
        row["key"] = ["unrelated-fake-account"]
        astrbot_config["provider"].append(row)
        before = copy.deepcopy((astrbot_config["provider_sources"], astrbot_config["provider"]))
        plugin = self.plugin()
        with patch(PLUGIN_API, new_callable=AsyncMock) as get:
            await plugin.initialize()
            result = await anext(plugin.setup(_FakeEvent()))
            get.assert_not_awaited()
        self.assertIn("不同的凭据", result)
        self.assertEqual((astrbot_config["provider_sources"], astrbot_config["provider"]), before)
        self.assertEqual(self.manager.inst_map, {})

    async def test_quota_uses_only_native_source_key_and_proxy_with_empty_plugin_key(self):
        source = {
            "id": "configured-by-user",
            "provider": "opencode",
            "type": NATIVE_GO_TYPE,
            "enable": True,
            "api_base": BASES["go"],
            "key": ["fake-account"],
            "proxy": "http://proxy.example:3128",
        }
        astrbot_config["provider_sources"].append(source)
        plugin = self.plugin(api_key="")
        upstream = AsyncMock(return_value={"usage": {"rolling": {"percent": 17}}})
        with patch(PLUGIN_API, upstream):
            await plugin.initialize()
            upstream.assert_not_awaited()
            replies = [s async for s in plugin.usage(_FakeEvent())]
            self.assertIn("17%", replies[0])
            upstream.assert_awaited_once_with(USAGE, "fake-account", proxy=source["proxy"])
            source["proxy"] = ""
            await anext(plugin.usage(_FakeEvent()))
            upstream.assert_awaited_with(USAGE, "fake-account")
            source["api_base"] = "https://example.invalid/v1"
            result = await anext(plugin.usage(_FakeEvent()))
            self.assertIn("自定义网关", result)
            self.assertEqual(upstream.await_count, 2)

    async def test_snapshot_recovers_ids_and_enabled_flags_without_network(self):
        plugin = self.plugin(sync_on_startup=False)
        self.assertTrue(
            plugin._write_state(
                {
                    "go": {
                        "models": [
                            {"id": "profile-reference", "model": "go-one", "enable": True},
                            {"id": "turned-off", "model": "go-two", "enable": False},
                        ]
                    }
                }
            )
        )
        with patch(PLUGIN_API, new_callable=AsyncMock) as get:
            await plugin.initialize()
            get.assert_not_awaited()
        rows = astrbot_config["provider"]
        self.assertEqual(
            [(r["id"], r["enable"]) for r in rows],
            [("profile-reference", True), ("turned-off", False)],
        )
        self.assertEqual(set(self.manager.inst_map), {"profile-reference"})
        self.assertEqual([r["provider_source_id"] for r in rows], [LEGACY_SOURCE_ID] * 2)
