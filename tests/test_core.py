import unittest
from astrbot_plugin_opencode_provider.core import available_models, make_config, owned, session_id, usage_text

CATALOG = {
    "opencode-go": {"models": {"kimi-k3": {"type":"chat"}, "gpt-6-luna": {"type":"chat"}, "gemini-4-argon": {"type":"chat"}, "text-embedding-3-small":{"type":"embedding"}, "jev-1.14":{"type":"decision"}}},
    "opencode": {"models": {"glm-5.3": {"type":"chat","cost":{"text":{"input":{"price":0.2},"output":{"price":0.4}}}}, "demo-free":{"type":"chat"}, "bad":{"type":"embedding"}}},
    "console-other":{"models":{"private":{"type":"chat"}}},
}

class CoreTest(unittest.TestCase):
    def test_go_catalog(self):
        self.assertEqual(available_models(CATALOG,"go"), ["gemini-4-argon","gpt-6-luna","kimi-k3"])
    def test_filter(self):
        self.assertEqual(available_models(CATALOG,"go",["kimi-k3"]), ["kimi-k3"])
    def test_zen_filters_free(self):
        self.assertEqual(available_models(CATALOG,"zen"), ["glm-5.3"])
        self.assertEqual(available_models(CATALOG,"zen",["glm-5.3","demo-free"]), ["glm-5.3"])
    def test_owned_ids(self):
        go, zen = make_config("go","kimi-k3"),make_config("zen","kimi-k3")
        self.assertNotEqual(go["id"],zen["id"])
        self.assertEqual(go["key"],[])
        self.assertTrue(owned(go))
        self.assertFalse(owned({**go,"id":"some-user-model"}))
        self.assertFalse(owned({**go,"api_base":"https://unrelated.invalid"}))
        self.assertFalse(owned({**go,"type":"openai_chat_completion"}))
    def test_session_id(self):
        self.assertEqual(session_id("conversation-A","other"),session_id("conversation-A","different"))
        self.assertNotEqual(session_id("conversation-A","other"),session_id("conversation-B","other"))
        self.assertNotIn("conversation-A",session_id("conversation-A","other"))
        self.assertEqual(session_id(None,"fallback"),session_id(None,"fallback"))
    def test_usage(self):
        self.assertIn("5小时：已用 13%",usage_text({"usage":{"rolling":{"percent":13}}}))
        self.assertIn("未返回",usage_text({}))

if __name__=="__main__": unittest.main()
