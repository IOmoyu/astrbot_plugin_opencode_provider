import pathlib
import re
import unittest

from astrbot_plugin_opencode_provider.core import (
    PLUGIN_VERSION,
    STATE_VERSION,
    USER_AGENT,
    available_models,
    make_config,
    owned,
    selection_report,
    session_id,
    usage_text,
)

CATALOG = {
    "opencode-go": {
        "models": {
            "kimi-k3": {"type": "chat"},
            "gpt-6-luna": {"type": "chat"},
            "gemini-4-argon": {"type": "chat"},
            "text-embedding-3-small": {"type": "embedding"},
            "jev-1.14": {"type": "decision"},
        }
    },
    "opencode": {
        "models": {
            "glm-5.3": {
                "type": "chat",
                "cost": {
                    "text": {
                        "input": {"price": 0.2},
                        "output": {"price": 0.4},
                    }
                },
            },
            "demo-free": {"type": "chat"},
            "bad": {"type": "embedding"},
        }
    },
    "console-other": {"models": {"private": {"type": "chat"}}},
}

GO_FREE_CATALOG = {
    "opencode-go": {
        "models": {
            "kimi-k3": {
                "type": "chat",
                "cost": {"text": {"input": {"price": 1}, "output": {"price": 2}}},
            },
            "subq-savant-1.4-free": {"type": "chat"},
            "beam-contributor": {"type": "chat"},
            "iceman-contributor-free": {"type": "chat"},
        }
    }
}

SALT_A = "a" * 64
SALT_B = "b" * 64


class CoreTest(unittest.TestCase):
    def test_go_catalog(self):
        self.assertEqual(
            available_models(CATALOG, "go"),
            ["gemini-4-argon", "gpt-6-luna", "kimi-k3"],
        )

    def test_filter(self):
        self.assertEqual(available_models(CATALOG, "go", ["kimi-k3"]), ["kimi-k3"])

    def test_go_keeps_free_models(self):
        # Go free/contributor models are callable from API clients (governed by
        # workspace privacy/region settings), so they must not be filtered.
        self.assertEqual(
            available_models(GO_FREE_CATALOG, "go"),
            ["beam-contributor", "iceman-contributor-free", "kimi-k3", "subq-savant-1.4-free"],
        )
        self.assertEqual(
            available_models(GO_FREE_CATALOG, "go", allow_free=True),
            ["beam-contributor", "iceman-contributor-free", "kimi-k3", "subq-savant-1.4-free"],
        )

    def test_zen_filters_free(self):
        self.assertEqual(available_models(CATALOG, "zen"), ["glm-5.3"])
        self.assertEqual(
            available_models(CATALOG, "zen", ["glm-5.3", "demo-free"]),
            ["glm-5.3"],
        )

    def test_zen_allow_free_opt_in(self):
        self.assertEqual(
            available_models(CATALOG, "zen", allow_free=True),
            ["demo-free", "glm-5.3"],
        )

    def test_selection_report(self):
        report = selection_report(CATALOG, "go", ["kimi-k3", "nope"])
        self.assertEqual(report["valid"], ["kimi-k3"])
        self.assertEqual(report["unknown"], ["nope"])
        self.assertEqual(report["filtered"], [])

    def test_selection_report_flags_filtered_zen(self):
        report = selection_report(CATALOG, "zen", ["glm-5.3", "demo-free"])
        self.assertEqual(report["valid"], ["glm-5.3"])
        self.assertEqual(report["filtered"], ["demo-free"])
        report = selection_report(CATALOG, "zen", ["glm-5.3", "demo-free"], allow_free=True)
        self.assertEqual(report["valid"], ["demo-free", "glm-5.3"])
        self.assertEqual(report["filtered"], [])

    def test_selection_report_all_invalid(self):
        report = selection_report(CATALOG, "go", ["nope", "also-nope"])
        self.assertEqual(report["valid"], [])
        self.assertEqual(report["unknown"], ["also-nope", "nope"])

    def test_owned_ids(self):
        go, zen = make_config("go", "kimi-k3"), make_config("zen", "kimi-k3")
        self.assertNotEqual(go["id"], zen["id"])
        self.assertEqual(go["key"], [])
        self.assertTrue(owned(go))
        self.assertFalse(owned({**go, "id": "some-user-model"}))
        self.assertFalse(owned({**go, "api_base": "https://unrelated.invalid"}))
        self.assertFalse(owned({**go, "type": "openai_chat_completion"}))

    def test_session_id_is_salted_and_stable(self):
        first = session_id("conversation-A", "other", SALT_A)
        self.assertEqual(first, session_id("conversation-A", "different", SALT_A))
        self.assertNotEqual(first, session_id("conversation-B", "other", SALT_A))
        # A different installation salt must produce an unrelated identifier.
        self.assertNotEqual(first, session_id("conversation-A", "other", SALT_B))
        self.assertNotIn("conversation-A", first)
        self.assertEqual(session_id(None, "fallback", SALT_A), session_id(None, "fallback", SALT_A))

    def test_session_id_requires_salt(self):
        with self.assertRaises(ValueError):
            session_id("conversation-A", "other", "")
        with self.assertRaises(ValueError):
            session_id("conversation-A", "other", b"")

    def test_usage(self):
        text = usage_text({"usage": {"rolling": {"percent": 13}}})
        self.assertIn("5小时：已用 13%", text)
        self.assertIn("未返回", usage_text({}))

    def test_usage_reports_rate_limit_status(self):
        text = usage_text(
            {
                "usage": {
                    "weekly": {
                        "status": "rate-limited",
                        "percent": 100,
                        "resetsAt": "2026-12-01T00:00:00.000Z",
                    }
                }
            }
        )
        self.assertIn("本周：已用 100%（已限流）", text)
        self.assertIn("重置 2026-12-01T00:00:00.000Z", text)

    def test_usage_ignores_malformed_windows(self):
        text = usage_text(
            {
                "usage": {
                    "rolling": {"percent": 130},
                    "weekly": {"status": "ok"},
                    "monthly": "nope",
                }
            }
        )
        self.assertIn("未返回有效用量窗口", text)

    def test_metadata_and_user_agent_version_agree(self):
        metadata = pathlib.Path(__file__).resolve().parents[1] / "metadata.yaml"
        match = re.search(
            r'^version:\s*"?([^"\n]+)"?\s*$', metadata.read_text(encoding="utf-8"), re.M
        )
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).strip(), PLUGIN_VERSION)
        self.assertTrue(USER_AGENT.endswith("/" + PLUGIN_VERSION))

    def test_state_schema_version(self):
        self.assertEqual(STATE_VERSION, 2)


if __name__ == "__main__":
    unittest.main()
