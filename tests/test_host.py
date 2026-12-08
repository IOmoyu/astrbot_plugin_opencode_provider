"""Actual AstrBot 4.30.x host adapter integration, upstream HTTP mocked."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from astrbot.core import astrbot_config
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.register import provider_cls_map
from astrbot_plugin_opencode_provider.main import OpenCodeProviderPlugin
from astrbot_plugin_opencode_provider.core import ADAPTER, make_config, USER_AGENT, SOURCE_IDS
from astrbot.dashboard.services.config_service import ProviderConfigService
from astrbot_plugin_opencode_provider.tests.test_core import CATALOG

class HostTest(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle_and_real_provider(self):
        requests = []
        def response(req):
            requests.append(req)
            data=json.loads(req.content)
            return httpx.Response(200,json={"id":"mock","object":"chat.completion","created":1,
                "model":data["model"],"choices":[{"index":0,"message":{"role":"assistant","content":"mock coding response"},"finish_reason":"stop"}],
                "usage":{"prompt_tokens":3,"completion_tokens":4,"total_tokens":7}})
        def http_client(_self, _config):
            return httpx.AsyncClient(transport=httpx.MockTransport(response))
        manager = ProviderManager(SimpleNamespace(confs={"default":astrbot_config},default_conf=astrbot_config),
                                  None, SimpleNamespace(default_persona="default"))
        untouched={"id":"untouched","type":"openai_chat_completion","enable":False}
        astrbot_config["provider"][:] = [untouched]
        astrbot_config["provider_sources"][:] = []
        manager.providers_config=astrbot_config["provider"]
        conf={"api_key":"mock-not-a-real-token","enable_go":True,"enable_zen":True,"zen_models":["glm-5.3"]}
        plugin=OpenCodeProviderPlugin(SimpleNamespace(provider_manager=manager),conf)
        async def get(url):
            return CATALOG
        plugin._get=get
        plugin._state_file.unlink(missing_ok=True)
        with patch.object(ProviderOpenAIOfficial,"_create_http_client",http_client):
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map),4,plugin._status)
            self.assertIn(ADAPTER,provider_cls_map)
            self.assertTrue(all(not c.get("key") for c in astrbot_config["provider"] if c.get("type")==ADAPTER))
            await plugin._sync()
            self.assertEqual(len(manager.inst_map),4)
            go=manager.inst_map[make_config("go","kimi-k3")["id"]]
            zen=manager.inst_map[make_config("zen","glm-5.3")["id"]]
            for cid in ("conversation-A","conversation-B","conversation-A"):
                result=await go.text_chat(prompt="Explain a Python loop",conversation_id=cid)
                self.assertEqual(result.completion_text,"mock coding response")
            await zen.text_chat(prompt="Explain a Python loop",conversation_id="conversation-A")
            self.assertEqual(requests[0].headers["x-opencode-session"],requests[2].headers["x-opencode-session"])
            self.assertNotEqual(requests[0].headers["x-opencode-session"],requests[1].headers["x-opencode-session"])
            self.assertNotIn("x-astrbot-conversation-id",requests[0].headers)
            self.assertEqual(requests[0].headers["user-agent"],USER_AGENT)
            self.assertEqual(str(requests[0].url),"https://opencode.ai/inference/go/openai/v1/chat/completions")
            self.assertNotIn("x-opencode-session",requests[3].headers)
            self.assertEqual(str(requests[3].url),"https://opencode.ai/inference/openai/v1/chat/completions")
            await plugin.terminate()
            self.assertFalse(manager.inst_map)
            self.assertEqual(astrbot_config["provider"],[untouched])
            self.assertNotIn(ADAPTER,provider_cls_map)
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map),4)
            await plugin.terminate()


    async def test_native_provider_source_management(self):
        requests = []
        def response(req):
            requests.append(req)
            data = json.loads(req.content)
            return httpx.Response(200, json={
                "id": "mock", "object": "chat.completion", "created": 1,
                "model": data["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "0"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
            })

        def http_client(_self, _config):
            return httpx.AsyncClient(transport=httpx.MockTransport(response))

        async def get(url, _key):
            return CATALOG

        astrbot_config["provider"][:] = []
        astrbot_config["provider_sources"][:] = []
        manager = ProviderManager(SimpleNamespace(confs={"default": astrbot_config},
                                  default_conf=astrbot_config), None,
                                  SimpleNamespace(default_persona="default"))
        service = ProviderConfigService(SimpleNamespace(
            astrbot_config=astrbot_config, provider_manager=manager))
        conf = {"api_key": "mock-not-a-real-token", "enable_go": True, "enable_zen": False}
        plugin = OpenCodeProviderPlugin(SimpleNamespace(provider_manager=manager), conf)
        plugin._state_file.unlink(missing_ok=True)
        # Test migration of a v0.1.0 row and same-ID preservation.
        old = make_config("go", "kimi-k3")
        old["provider"] = "openai"
        astrbot_config["provider"].append(old)
        with patch.object(ProviderOpenAIOfficial, "_create_http_client", http_client), patch(
                "astrbot_plugin_opencode_provider.main.api_get", get):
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
            added = {"id": go_id + "/gpt-6-luna", "model": "gpt-6-luna",
                     "enable": True, "modalities": ["text"], "custom_extra_body": {}}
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
            await plugin.initialize()
            self.assertEqual(len(manager.inst_map), 0)
            self.assertEqual(service.get_provider_schema()["providers"][0]["id"], old["id"])
            self.assertFalse(service.get_provider_schema()["providers"][0]["enable"])
            await plugin.terminate()

if __name__=="__main__": unittest.main()
