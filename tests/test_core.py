import json
import pathlib
import re
import unittest
from datetime import datetime, timezone

from astrbot_plugin_opencode_provider.core import (
    PLUGIN_NAME,
    PLUGIN_VERSION,
    STATE_VERSION,
    USER_AGENT,
    account_can,
    account_payload,
    available_models,
    budget_next_boundary,
    budgets_payload,
    go_models_payload,
    make_config,
    members_payload,
    owned,
    parse_usage_csv,
    selection_report,
    session_id,
    summarize_usage,
    usage_payload,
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

USAGE_FIXTURE = {
    "usage": {
        "rolling": {
            "status": "ok",
            "percent": 37,
            "resetsAt": "2026-12-15T10:00:00.000Z",
        },
        "weekly": {
            "status": "ok",
            "percent": 19,
            "resetsAt": "2026-12-21T00:00:00.000Z",
        },
        "monthly": {
            "status": "rate-limited",
            "percent": 100,
            "resetsAt": "2026-12-23T00:00:00.000Z",
        },
    }
}

USAGE_CSV = (
    "day,user_type,user_id,user_name,provider,model,requests,input_tokens,output_tokens,"
    "cache_read_tokens,cache_write_5m_tokens,cache_write_1h_tokens,cost_micro_cents,cost_usd\r\n"
    "2026-12-14,member,user_a,ada@example.com,opencode-go,deepseek-v4.1-flash,10,1000,200,500,0,0,150000000,1.50\r\n"
    "2026-12-14,member,user_a,ada@example.com,opencode,claude-haiku-5-5,5,400,100,0,0,0,100000000,1.00\r\n"
    "2026-12-15,service_account,svcacct_1,CI Pipeline,opencode-go,gpt-6-luna,2,200,50,0,100,50,50000000,0.50\r\n"
)

GO_MODELS_FIXTURE = {
    "object": "list",
    "data": [
        {
            "id": "deepseek-v4.1-flash",
            "name": "DeepSeek V4.1 Flash",
            "type": "chat",
            "limit": {"context": 1000000},
            "capabilities": {"tools": {"supported": True}},
            "cost": {"text": {"input": {"price": 0.15}, "output": {"price": 0.6}}},
            "go": {
                "monthly_usage": {"go": 100, "go-plus": 200, "go-teams": 105},
                "training": False,
                "zdr": True,
                "limited_regions": False,
            },
        },
        {
            "id": "beam-contributor",
            "name": "Beam Contributor",
            "type": "chat",
            "limit": {"context": 1048576},
            "capabilities": {"tools": {"supported": True}},
            "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
            "go": {
                "monthly_usage": None,
                "training": True,
                "zdr": False,
                "limited_regions": True,
            },
        },
        {
            "id": "no-go-info",
            "name": "No Go Info",
            "type": "chat",
            "limit": {"context": 32000},
        },
        {"id": "text-embedding-3-small", "type": "embedding"},
    ],
}

ACCOUNT_FIXTURE = {
    "workspace": {"id": "org_1", "name": "Acme Inc."},
    "credential": {
        "kind": "personal_key",
        "member": {"id": "user_a", "email": "ada@example.com"},
        "key_prefix": "oc_sk_1a2b",
    },
    "effective_role": "admin",
    "permissions": "restricted",
    "scopes": ["usage:read", "budgets:read", "models:read"],
}

MEMBERS_FIXTURE = {
    "items": [
        {"id": "user_a", "email": "ada@example.com", "name": "Ada", "tags": ["platform"]},
        {"id": "user_b", "email": "bob@example.com", "name": "Bob", "tags": ["design"]},
    ],
    "total": 2,
    "next_cursor": None,
}

BUDGETS_FIXTURE = [
    {
        "id": "policy_workspace",
        "audience": {"mode": "workspace"},
        "rules": [
            {
                "kind": "budget",
                "limitDollars": 250,
                "period": "month",
                "scope": "combined",
                "per": "set",
                "selector": {},
            },
            {"kind": "model", "models": ["x"]},
        ],
    },
    {
        "id": "policy_tags",
        "audience": {"mode": "only", "tags": ["platform"]},
        "rules": [
            {
                "id": "r1",
                "kind": "budget",
                "limitDollars": 100,
                "period": "month",
                "scope": "each",
                "per": "set",
                "selector": {},
            },
        ],
    },
    {
        "id": "policy_sa",
        "audience": {"mode": "all-service-accounts"},
        "rules": [
            {
                "kind": "budget",
                "limitDollars": 50,
                "period": "day",
                "scope": "combined",
                "per": "set",
                "selector": {"models": [{"connectionID": "c", "modelID": "gpt-6-luna"}]},
            },
        ],
    },
    {
        "id": "policy_vendor",
        "audience": {"mode": "everyone"},
        "rules": [
            {
                "kind": "budget",
                "limitDollars": 20,
                "period": "month",
                "scope": "combined",
                "per": "set",
                "selector": {"vendors": ["anthropic"], "includeUnknownPrice": False},
            },
        ],
    },
    {
        "id": "policy_expired",
        "audience": {"mode": "everyone"},
        "rules": [
            {
                "id": "r_expired",
                "kind": "budget",
                "limitDollars": 1,
                "period": "month",
                "scope": "combined",
                "per": "set",
                "selector": {},
                "endsAt": "2026-12-01",
            },
        ],
    },
]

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

    def test_usage_payload(self):
        payload = usage_payload(USAGE_FIXTURE)
        self.assertTrue(payload["usable"])
        self.assertEqual([w["key"] for w in payload["windows"]], ["rolling", "weekly", "monthly"])
        self.assertEqual([w["label"] for w in payload["windows"]], ["5 小时", "每周", "每月"])
        self.assertEqual(payload["windows"][0]["percent"], 37)
        self.assertEqual(payload["windows"][0]["resets_at"], "2026-12-15T10:00:00.000Z")
        self.assertFalse(payload["windows"][0]["rate_limited"])
        self.assertTrue(payload["windows"][2]["rate_limited"])
        self.assertEqual(payload["windows"][2]["status"], "rate-limited")

    def test_usage_payload_filters_invalid_windows(self):
        self.assertEqual(usage_payload({}), {"windows": [], "usable": False})
        self.assertEqual(
            usage_payload({"usage": {"rolling": {"percent": 150}, "weekly": "bad"}}),
            {"windows": [], "usable": False},
        )
        payload = usage_payload({"usage": {"rolling": {"percent": 12.345}}})
        self.assertEqual(payload["windows"][0]["percent"], 12.3)
        self.assertEqual(payload["windows"][0]["status"], "unknown")
        with self.assertRaises(ValueError):
            usage_payload([])

    def test_parse_usage_csv(self):
        rows = parse_usage_csv(USAGE_CSV)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["day"], "2026-12-14")
        self.assertEqual(rows[0]["user_type"], "member")
        self.assertEqual(rows[0]["provider"], "opencode-go")
        self.assertEqual(rows[0]["model"], "deepseek-v4.1-flash")
        self.assertEqual(rows[0]["requests"], 10)
        self.assertEqual(rows[0]["cache_read_tokens"], 500)
        self.assertEqual(rows[0]["cache_write_tokens"], 0)
        self.assertAlmostEqual(rows[0]["cost_usd"], 1.5)
        self.assertEqual(rows[2]["user_type"], "service_account")
        self.assertEqual(rows[2]["cache_read_tokens"], 0)
        self.assertEqual(rows[2]["cache_write_tokens"], 150)
        self.assertEqual(rows[2]["cache_tokens"], 150)
        self.assertAlmostEqual(rows[2]["cost_usd"], 0.5)

        # A header-only CSV is a valid empty export.
        header = USAGE_CSV.splitlines()[0] + "\r\n"
        self.assertEqual(parse_usage_csv(header), [])

        # cost_micro_cents is used when cost_usd is empty.
        micro_only = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,output_tokens,"
            "cache_read_tokens,cache_write_5m_tokens,cache_write_1h_tokens,cost_micro_cents,cost_usd\r\n"
            "2026-12-15,member,u_a,Ada,opencode,m,1,2,3,0,0,0,150000000,\r\n"
        )
        self.assertAlmostEqual(parse_usage_csv(micro_only)[0]["cost_usd"], 1.5)

        # Invalid bodies/rows raise instead of pretending zero usage.
        for bad in (
            "",
            "   ",
            "<html><body>gateway error</body></html>",
            "not,a,csv\n1,2,3\r\n",
            '{"error":"x"}',
        ):
            with self.assertRaises(ValueError, msg=bad[:30]):
                parse_usage_csv(bad)
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV.replace("cost_usd", "cost"))
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV + "2026-13-40,member,u,a,opencode,m,1,1,1,0,0,0,1,0.01\r\n")
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV + "2026-12-15,member,u,a,opencode,m,abc,1,1,0,0,0,0,0.01\r\n")
        with self.assertRaises(ValueError):
            parse_usage_csv(None)

    def test_summarize_usage(self):
        rows = parse_usage_csv(USAGE_CSV)
        seven = summarize_usage(rows, "7d", today="2026-12-15")
        self.assertEqual(seven["from"], "2026-12-09")
        self.assertEqual(seven["to"], "2026-12-15")
        self.assertEqual(len(seven["days"]), 7)
        self.assertEqual(seven["days"][-1]["day"], "2026-12-15")
        self.assertEqual(seven["totals"]["requests"], 17)
        self.assertEqual(seven["totals"]["input_tokens"], 1600)
        self.assertEqual(seven["totals"]["output_tokens"], 350)
        self.assertEqual(seven["totals"]["cache_read_tokens"], 500)
        self.assertEqual(seven["totals"]["cache_write_tokens"], 150)
        self.assertEqual(seven["totals"]["cache_tokens"], 650)
        self.assertAlmostEqual(seven["totals"]["cost_usd"], 3.0)
        self.assertEqual(seven["days"][-2]["requests"], 15)
        self.assertEqual(seven["days"][0]["requests"], 0)
        self.assertEqual(seven["days"][-1]["cache_read_tokens"], 0)
        self.assertEqual(seven["days"][-1]["cache_write_tokens"], 150)
        top = seven["top_models"]
        self.assertEqual(
            [m["model"] for m in top], ["deepseek-v4.1-flash", "claude-haiku-5-5", "gpt-6-luna"]
        )
        self.assertEqual(top[0]["cache_read_tokens"], 500)
        self.assertAlmostEqual(top[0]["share"], 0.5)
        self.assertEqual(top[0]["share_basis"], "cost")
        self.assertEqual(seven["other"]["count"], 0)
        month = summarize_usage(rows, "30d", today="2026-12-15")
        self.assertEqual(len(month["days"]), 30)
        with self.assertRaises(ValueError):
            summarize_usage(rows, "90d")

    def test_go_models_payload(self):
        configured = [
            {"model": "deepseek-v4.1-flash", "enable": True},
            {"model": "beam-contributor", "enable": False},
            {"model": "unknown-model", "enable": True},
            {"model": "no-go-info", "enable": True},
        ]
        payload = go_models_payload(GO_MODELS_FIXTURE, configured)
        self.assertEqual(payload["catalog_total"], 3)
        self.assertEqual(payload["free_total"], 1)
        self.assertEqual(payload["enabled"], 3)
        deepseek, beam, unknown, no_go = payload["items"]
        self.assertEqual(
            deepseek["monthly_usage"], {"go": 100.0, "go-plus": 200.0, "go-teams": 105.0}
        )
        self.assertFalse(deepseek["free"])
        self.assertTrue(deepseek["zdr"])
        self.assertEqual(deepseek["context"], 1000000)
        self.assertTrue(deepseek["tools"])
        self.assertEqual(deepseek["input_price"], 0.15)
        self.assertTrue(beam["free"])
        self.assertTrue(beam["training"])
        self.assertTrue(beam["limited_regions"])
        self.assertFalse(beam["enabled"])
        self.assertEqual(beam["input_price"], 0.0)
        # Catalog miss: unknown, never reported as free or unsupported.
        self.assertFalse(unknown["known"])
        self.assertIsNone(unknown["free"])
        self.assertIsNone(unknown["training"])
        self.assertIsNone(unknown["zdr"])
        self.assertIsNone(unknown["limited_regions"])
        self.assertIsNone(unknown["tools"])
        self.assertIsNone(unknown["input_price"])
        # Present in catalog but missing Go metadata: quota/privacy unknown too.
        self.assertTrue(no_go["known"])
        self.assertIsNone(no_go["free"])
        self.assertIsNone(no_go["monthly_usage"])
        self.assertIsNone(no_go["training"])
        self.assertIsNone(no_go["tools"])
        self.assertEqual(no_go["context"], 32000)

    def test_account_payload(self):
        acc = account_payload(ACCOUNT_FIXTURE)
        self.assertEqual(acc["workspace"], {"name": "Acme Inc."})
        self.assertEqual(acc["credential"], {"kind": "personal_key", "label": "个人 Key"})
        dumped = json.dumps(acc, ensure_ascii=False)
        self.assertNotIn("ada@example.com", dumped)
        self.assertNotIn("oc_sk_1a2b", dumped)
        self.assertNotIn("org_1", dumped)
        self.assertEqual(acc["effective_role"], "admin")
        self.assertTrue(account_can(acc, "usage:read"))
        self.assertTrue(account_can(acc, "budgets:read"))
        self.assertFalse(account_can(acc, "budgets:write"))
        self.assertTrue(account_can({"permissions": "read", "scopes": []}, "usage:read"))
        self.assertFalse(account_can({"permissions": "restricted", "scopes": []}, "usage:read"))
        self.assertIsNone(account_can(None, "usage:read"))
        svc = account_payload(
            {
                "workspace": {"name": "Acme"},
                "credential": {"kind": "service_key", "service_account": {"name": "CI"}},
            }
        )
        self.assertEqual(svc["credential"]["label"], "服务账号 · CI")

    def test_members_payload(self):
        members = members_payload(MEMBERS_FIXTURE)
        self.assertEqual(members["user_a"]["name"], "Ada")
        self.assertEqual(members["user_a"]["tags"], ["platform"])

    @staticmethod
    def _budget_rows():
        return [
            {
                "day": "2026-12-10",
                "user_type": "member",
                "user_id": "user_a",
                "user_name": "Ada",
                "provider": "opencode",
                "model": "m1",
                "cost_usd": 10.0,
            },
            {
                "day": "2026-12-15",
                "user_type": "member",
                "user_id": "user_a",
                "user_name": "Ada",
                "provider": "opencode",
                "model": "m2",
                "cost_usd": 5.0,
            },
            {
                "day": "2026-12-15",
                "user_type": "member",
                "user_id": "user_b",
                "user_name": "Bob",
                "provider": "opencode",
                "model": "m1",
                "cost_usd": 30.0,
            },
            {
                "day": "2026-12-15",
                "user_type": "service_account",
                "user_id": "svc1",
                "user_name": "CI",
                "provider": "opencode-go",
                "model": "gpt-6-luna",
                "cost_usd": 2.0,
            },
            {
                "day": "2026-12-15",
                "user_type": "service_account",
                "user_id": "svc1",
                "user_name": "CI",
                "provider": "opencode-go",
                "model": "other-model",
                "cost_usd": 4.0,
            },
            {
                "day": "2026-11-30",
                "user_type": "member",
                "user_id": "user_a",
                "user_name": "Ada",
                "provider": "opencode",
                "model": "m1",
                "cost_usd": 99.0,
            },
        ]

    def test_budgets_payload(self):
        rows = self._budget_rows()
        members = members_payload(MEMBERS_FIXTURE)
        noon = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        payload = budgets_payload(
            BUDGETS_FIXTURE, rows, members=members, today="2026-12-15", now=noon
        )
        self.assertEqual(payload["month"], "2026-12")
        self.assertEqual(payload["count"], 5)
        self.assertTrue(payload["spend_available"])
        self.assertAlmostEqual(payload["month_spend"], 51.0)
        workspace = payload["policies"][0]
        self.assertEqual(workspace["audience"]["label"], "整个工作区")
        self.assertEqual(len(workspace["rules"]), 1)
        rule = workspace["rules"][0]
        self.assertAlmostEqual(rule["spent"], 51.0)
        self.assertEqual(rule["entities"], 1)
        self.assertAlmostEqual(rule["ratio"], 51.0 / 250)
        self.assertTrue(rule["within"])
        self.assertFalse(rule["expired"])
        self.assertFalse(rule["selector"]["approx"])
        tags = payload["policies"][1]
        self.assertEqual(tags["audience"]["label"], "标签：platform")
        tag_rule = tags["rules"][0]
        self.assertEqual(tag_rule["entities"], 1)
        self.assertAlmostEqual(tag_rule["spent"], 15.0)
        self.assertEqual(tag_rule["worst"]["name"], "Ada")
        self.assertAlmostEqual(tag_rule["ratio"], 0.15)
        sa = payload["policies"][2]
        sa_rule = sa["rules"][0]
        self.assertTrue(sa_rule["approx"])
        self.assertEqual(sa_rule["selector"]["text"], "指定模型（按 ID）：gpt-6-luna")
        self.assertTrue(sa_rule["selector"]["approx"])
        self.assertFalse(sa_rule["expired"])
        self.assertAlmostEqual(sa_rule["spent"], 2.0)
        vendor = payload["policies"][3]
        self.assertIsNone(vendor["rules"][0]["spent"])
        self.assertIn("供应商/价格", vendor["rules"][0]["reason"])
        self.assertFalse(vendor["rules"][0]["expired"])
        self.assertFalse(vendor["rules"][0]["selector"]["supported"])
        expired = payload["policies"][4]
        self.assertFalse(expired["audience"]["label"] == "")
        exp_rule = expired["rules"][0]
        self.assertTrue(exp_rule["expired"])
        self.assertIsNone(exp_rule["spent"])
        self.assertIsNone(exp_rule["ratio"])
        self.assertIsNone(exp_rule["within"])
        self.assertIn("已过期", exp_rule["reason"])

        # Tag budgets without a member listing need members:read.
        no_members = budgets_payload(
            BUDGETS_FIXTURE, rows, members=None, today="2026-12-15", now=noon
        )
        self.assertIsNone(no_members["policies"][1]["rules"][0]["spent"])
        self.assertIn("members:read", no_members["policies"][1]["rules"][0]["reason"])

        # A usage row whose member is missing from the listing is unresolved,
        # not silently treated as having no tags.
        partial = dict(members)
        partial.pop("user_a")
        missing = budgets_payload(
            BUDGETS_FIXTURE, rows, members=partial, today="2026-12-15", now=noon
        )
        missing_rule = missing["policies"][1]["rules"][0]
        self.assertIsNone(missing_rule["spent"])
        self.assertIn("成员列表缺少", missing_rule["reason"])
        self.assertNotIn("members:read", missing_rule["reason"])
        # Non-tag budgets still compute with a partial member listing.
        self.assertAlmostEqual(missing["policies"][0]["rules"][0]["spent"], 51.0)

        # Unsupported audience modes must not be blamed on members:read.
        unsupported = budgets_payload(
            [
                {
                    "id": "p_unknown",
                    "audience": {"mode": "space"},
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
            ],
            rows,
            today="2026-12-15",
            now=noon,
        )
        unknown_rule = unsupported["policies"][0]["rules"][0]
        self.assertIsNone(unknown_rule["spent"])
        self.assertIn("不支持的受众类型", unknown_rule["reason"])
        self.assertNotIn("members:read", unknown_rule["reason"])

        # Config-only view when no usage export is available.
        config_only = budgets_payload(BUDGETS_FIXTURE, None, today="2026-12-15", now=noon)
        self.assertFalse(config_only["spend_available"])
        self.assertIsNone(config_only["month_spend"])
        self.assertEqual(config_only["count"], 5)
        self.assertIsNone(config_only["policies"][0]["rules"][0]["spent"])
        self.assertIn("用量导出", config_only["policies"][0]["rules"][0]["reason"])
        self.assertIn("已过期", config_only["policies"][4]["rules"][0]["reason"])

        # Expiry: timestamps apply at the instant, bare dates through the UTC day.
        def expiry_rule(ends_at):
            return [
                {
                    "audience": {"mode": "workspace"},
                    "rules": [
                        {
                            "kind": "budget",
                            "limitDollars": 10,
                            "period": "month",
                            "scope": "combined",
                            "per": "set",
                            "selector": {},
                            "endsAt": ends_at,
                        }
                    ],
                }
            ]

        ts_policy = expiry_rule("2026-12-15T00:00:00.000Z")
        at_noon = budgets_payload(ts_policy, rows, today="2026-12-15", now=noon)
        self.assertTrue(at_noon["policies"][0]["rules"][0]["expired"])
        self.assertIsNone(at_noon["policies"][0]["rules"][0]["spent"])
        before = datetime(2026, 12, 14, 23, 59, tzinfo=timezone.utc)
        at_before = budgets_payload(ts_policy, rows, today="2026-12-14", now=before)
        self.assertFalse(at_before["policies"][0]["rules"][0]["expired"])
        # Month-to-date at 2026-12-14 includes only the 2026-12-10 row.
        self.assertAlmostEqual(at_before["policies"][0]["rules"][0]["spent"], 10.0)
        bare_policy = expiry_rule("2026-12-15")
        bare_same_day = budgets_payload(bare_policy, rows, today="2026-12-15", now=noon)
        self.assertFalse(bare_same_day["policies"][0]["rules"][0]["expired"])
        bare_next_day = budgets_payload(
            bare_policy,
            rows,
            today="2026-12-16",
            now=datetime(2026, 12, 16, 0, 1, tzinfo=timezone.utc),
        )
        self.assertTrue(bare_next_day["policies"][0]["rules"][0]["expired"])

    def test_budget_next_boundary(self):
        noon = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        # No policies: next UTC midnight (12 hours away).
        self.assertAlmostEqual(budget_next_boundary([], now=noon), 43200.0)
        # A timestamp endsAt sooner than midnight wins.
        ts_policy = [
            {
                "rules": [
                    {"kind": "budget", "endsAt": "2026-12-15T12:30:00.000Z"},
                ]
            }
        ]
        self.assertAlmostEqual(budget_next_boundary(ts_policy, now=noon), 1800.0)
        # A bare date expires at the end of that UTC day; earlier than midnight.
        bare_policy = [{"rules": [{"kind": "budget", "endsAt": "2026-12-15"}]}]
        self.assertAlmostEqual(budget_next_boundary(bare_policy, now=noon), 43200.0)
        # Past/unparseable endsAt values fall back to midnight.
        stale = [
            {
                "rules": [
                    {"kind": "budget", "endsAt": "2026-12-01"},
                    {"kind": "budget", "endsAt": "not-a-date"},
                    {"kind": "budget", "endsAt": "2026-12-15T00:00:00Z"},
                ]
            }
        ]
        self.assertAlmostEqual(budget_next_boundary(stale, now=noon), 43200.0)
        # Just before UTC midnight the boundary shrinks to seconds.
        late = datetime(2026, 12, 15, 23, 59, 50, tzinfo=timezone.utc)
        self.assertAlmostEqual(budget_next_boundary([], now=late), 10.0)

    def test_metadata_and_user_agent_version_agree(self):
        metadata = pathlib.Path(__file__).resolve().parents[1] / "metadata.yaml"
        match = re.search(
            r'^version:\s*"?([^"\n]+)"?\s*$', metadata.read_text(encoding="utf-8"), re.M
        )
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).strip(), PLUGIN_VERSION)
        self.assertTrue(USER_AGENT.endswith("/" + PLUGIN_VERSION))
        raw = metadata.read_text(encoding="utf-8")
        self.assertIn(f"name: {PLUGIN_NAME}", raw)
        self.assertIn("views:", raw)
        self.assertIn("name: usage", raw)
        self.assertIn("icon: views/usage/icon.svg", raw)
        self.assertTrue((metadata.parent / "views" / "usage" / "index.html").is_file())
        self.assertTrue((metadata.parent / "views" / "usage" / "icon.svg").is_file())

    def test_state_schema_version(self):
        self.assertEqual(STATE_VERSION, 2)


if __name__ == "__main__":
    unittest.main()
