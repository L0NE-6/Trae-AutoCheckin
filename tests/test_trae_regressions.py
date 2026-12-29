import importlib.util
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECKIN = load_module("trae_checkin", "trae_checkin.py")
MONITOR = load_module("trae_credit_monitor", "trae_credit_monitor.py")


class TraeAlreadyCheckedInTests(unittest.TestCase):
    def test_claim_with_retry_treats_9004_as_already(self):
        with patch.object(
            CHECKIN, "claim", return_value=(200, 9004, "device already", None)
        ) as claim:
            ok, code, msg, points = CHECKIN.claim_with_retry(
                {"accessToken": "token", "deviceId": "device", "refreshToken": "refresh"},
                {},
            )
        self.assertFalse(ok)
        self.assertEqual(9004, code)
        self.assertEqual("device already", msg)
        self.assertIsNone(points)
        self.assertEqual(1, claim.call_count)

    def test_claim_with_retry_reports_9095_without_retrying(self):
        # 9095 是「本设备今日已签到」（一台设备一天只能签一个账号），
        # claim_with_retry 本身不重试，交给 checkin_account 换同源衍生号重试一次。
        with patch.object(
            CHECKIN, "claim", return_value=(200, 9095, "device already checked in", None)
        ) as claim:
            ok, code, msg, points = CHECKIN.claim_with_retry(
                {"accessToken": "token", "deviceId": "device", "refreshToken": "refresh"},
                {},
            )
        self.assertFalse(ok)
        self.assertEqual(9095, code)
        self.assertIsNone(points)
        self.assertEqual(1, claim.call_count)

    def test_claim_9074_is_single_attempt_even_with_legacy_env(self):
        with patch.dict(os.environ, {"CLAIM_TRIES": "5"}), patch.object(
            CHECKIN, "claim", return_value=(200, 9074, "too many", None)
        ) as claim:
            with redirect_stdout(io.StringIO()):
                ok, code, msg, points = CHECKIN.claim_with_retry(
                    {"accessToken": "token", "deviceId": "device", "refreshToken": "refresh"},
                    {},
                )
        self.assertFalse(ok)
        self.assertEqual(9074, code)
        self.assertEqual("too many", msg)
        self.assertIsNone(points)
        self.assertEqual(1, claim.call_count)

    def test_checkin_account_reports_9004_as_signed(self):
        account = {"accessToken": "token", "deviceId": "device", "name": "tester"}
        with patch.object(CHECKIN, "device_id_for", return_value="device"), \
                patch.object(CHECKIN, "status_of", return_value=(False, 0, True, 0, "{}")), \
                patch.object(CHECKIN, "claim_with_retry", return_value=(False, 9004, "already", None)), \
                patch.object(CHECKIN, "credits_summary", return_value=250):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})
        self.assertEqual("已签到", result["status"])
        self.assertEqual("☑️", result["icon"])
        self.assertIn("9004", result["detail"])

    def test_checkin_account_retries_once_with_derived_device_on_9095(self):
        account = {"accessToken": "token", "deviceId": "1111222233334444", "name": "tester"}
        derived = "1111222233335678"
        with patch.object(CHECKIN, "device_id_for", return_value="1111222233334444"), \
                patch.object(
                    CHECKIN, "rederive_checkin_device_id", return_value=derived
                ) as rederive, \
                patch.object(
                    CHECKIN,
                    "status_of",
                    side_effect=[
                        (False, 0, True, 0, "{}"),
                        (True, 10, True, 0, "{}"),
                    ],
                ) as status, \
                patch.object(
                    CHECKIN,
                    "claim_with_retry",
                    side_effect=[
                        (False, 9095, "device already", None),
                        (True, 0, "ok", 10),
                    ],
                ) as claim, \
                patch.object(CHECKIN, "credits_summary", return_value=10):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})

        self.assertEqual("签到成功", result["status"])
        self.assertEqual("1111222233334444", account["deviceId"])
        rederive.assert_called_once_with(account, "1111222233334444")
        self.assertEqual(
            ["1111222233334444", derived],
            [call.args[2] for call in claim.call_args_list],
        )
        self.assertEqual(("token", derived), status.call_args_list[1].args)

    def test_checkin_account_reports_9095_as_pending_when_retry_conflicts(self):
        account = {"accessToken": "token", "deviceId": "1111222233334444", "name": "tester"}
        with patch.object(CHECKIN, "device_id_for", return_value="1111222233334444"), \
                patch.object(
                    CHECKIN, "rederive_checkin_device_id", return_value="1111222233335678"
                ), \
                patch.object(CHECKIN, "status_of", return_value=(False, 0, True, 0, "{}")), \
                patch.object(
                    CHECKIN,
                    "claim_with_retry",
                    side_effect=[
                        (False, 9095, "device already", None),
                        (False, 9095, "device already", None),
                    ],
                ) as claim, \
                patch.object(CHECKIN, "credits_summary", return_value=10):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})

        self.assertEqual("待重试", result["status"])
        self.assertEqual("⏳", result["icon"])
        self.assertIn("9095", result["detail"])
        self.assertEqual(2, claim.call_count)

    def test_checkin_account_uses_planned_device_id(self):
        account = {"accessToken": "token", "deviceId": "1111222233334444", "name": "tester"}
        planned = "1111222233335678"
        with patch.object(CHECKIN, "device_id_for", return_value="1111222233334444"), \
                patch.object(
                    CHECKIN, "status_of", return_value=(True, 75, True, 0, "{}")
                ) as status, \
                patch.object(CHECKIN, "credits_summary", return_value=None):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {}, planned)

        self.assertEqual("已签到", result["status"])
        self.assertEqual(("token", planned), status.call_args.args)
        self.assertEqual("1111222233334444", account["deviceId"])


class TraeCheckinDevicePlanTests(unittest.TestCase):
    def test_shared_real_device_keeps_first_and_derives_rest(self):
        accounts = [
            {"uid": "a", "_realDid": "1111222233334444"},
            {"uid": "b", "_realDid": "1111222233334444"},
            {"uid": "c", "_realDid": "1111222233334444"},
        ]
        store = {}
        with patch.object(CHECKIN, "save_checkin_devices") as save:
            plan = CHECKIN.plan_checkin_devices(accounts, store)

        self.assertEqual("1111222233334444", plan["a"])
        self.assertEqual("1111222233334444", store["a"])
        for key in ("b", "c"):
            self.assertTrue(CHECKIN.is_valid_device_id(plan[key]))
            self.assertEqual("111122223333", plan[key][:-4])
            self.assertNotEqual("1111222233334444", plan[key])
        self.assertEqual(3, len(set(plan.values())))
        save.assert_called_once_with(store)

        with patch.object(CHECKIN, "save_checkin_devices"):
            again = CHECKIN.plan_checkin_devices(accounts, store)
        self.assertEqual(plan, again)

    def test_distinct_real_devices_are_used_as_is(self):
        accounts = [
            {"uid": "a", "_realDid": "1111222233334444"},
            {"uid": "b", "_realDid": "5555666677778888"},
        ]
        store = {}
        with patch.object(CHECKIN, "save_checkin_devices"):
            plan = CHECKIN.plan_checkin_devices(accounts, store)
        self.assertEqual("1111222233334444", plan["a"])
        self.assertEqual("5555666677778888", plan["b"])

    def test_rederive_uses_same_prefix_and_persists(self):
        account = {"uid": "b", "name": "b"}
        store = {"a": "1111222233334444", "b": "1111222233334444"}
        with patch.object(CHECKIN, "load_checkin_devices", return_value=store), \
                patch.object(CHECKIN, "save_checkin_devices") as save:
            new_id = CHECKIN.rederive_checkin_device_id(account, "1111222233334444")

        self.assertTrue(CHECKIN.is_valid_device_id(new_id))
        self.assertEqual("111122223333", new_id[:-4])
        self.assertNotEqual("1111222233334444", new_id)
        self.assertEqual(new_id, store["b"])
        save.assert_called_once_with(store)


class TraeRewardCreditsTests(unittest.TestCase):
    def test_positive_credits_is_used(self):
        self.assertEqual(100, CHECKIN.reward_credits({
            "credits": 100,
            "extra_credits": 80,
        }))

    def test_extra_credits_is_used_when_credits_is_zero(self):
        self.assertEqual(80, CHECKIN.reward_credits({
            "credits": 0,
            "extra_credits": 80,
        }))

    def test_parallel_fields_are_never_summed(self):
        self.assertEqual(100, CHECKIN.reward_credits({
            "credits": 100,
            "extra_credits": 100,
        }))

    def test_missing_string_bool_and_invalid_values_are_ignored(self):
        cases = [
            ({}, 0),
            ({"credits": "100"}, 0),
            ({"credits": 0, "extra_credits": "80"}, 0),
            ({"credits": True, "extra_credits": 80}, 80),
            ({"credits": None, "extra_credits": []}, 0),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(expected, CHECKIN.reward_credits(payload))

    def test_negative_values_are_not_reported(self):
        self.assertEqual(80, CHECKIN.reward_credits({
            "credits": -10,
            "extra_credits": 80,
        }))
        self.assertEqual(0, CHECKIN.reward_credits({
            "credits": -10,
            "extra_credits": -20,
        }))

    def test_status_of_uses_unified_reward_value(self):
        response = {
            "code": 0,
            "checked_in": False,
            "enable": True,
            "credits": 0,
            "extra_credits": 75,
        }
        with patch.object(CHECKIN, "_post", return_value=(200, json.dumps(response))):
            checked_in, credits, enable, code, _ = CHECKIN.status_of("token", "device")
        self.assertFalse(checked_in)
        self.assertEqual(75, credits)
        self.assertTrue(enable)
        self.assertEqual(0, code)

    def test_fresh_checkin_device_ids_are_16_digits(self):
        values = {CHECKIN.fresh_checkin_device_id() for _ in range(20)}
        self.assertGreater(len(values), 1)
        for value in values:
            self.assertEqual(16, len(value))
            self.assertTrue(value.isdigit())
            self.assertNotEqual("0", value[0])

    def test_status_and_claim_send_empty_json_body(self):
        with patch.object(
            CHECKIN, "_post", return_value=(200, '{"code":0,"checked_in":false,"enable":true}')
        ) as post:
            CHECKIN.status_of("token", "1234567890123456")
        self.assertEqual("{}", post.call_args.args[2])
        self.assertEqual("1234567890123456", post.call_args.args[1]["x-device-id"])

        with patch.object(
            CHECKIN, "_post", return_value=(200, '{"code":0,"data":{"points":10}}')
        ) as post:
            CHECKIN.claim("token", "1234567890123456")
        self.assertEqual("{}", post.call_args.args[2])
        self.assertEqual("1234567890123456", post.call_args.args[1]["x-device-id"])

    def test_checkin_reuses_account_real_device_without_replacing_login_device(self):
        # #20：签到必须复用账号已注册的真实设备号（status / claim / 回查同一个号），
        # 不能每轮随机生成 16 位号 —— 随机号会被上游设备检查拒成 9074。
        account = {
            "accessToken": "token",
            "deviceId": "login-device",
            "refreshToken": "refresh",
            "name": "tester",
        }
        with patch.object(CHECKIN, "device_id_for", return_value="login-device"), \
                patch.object(
                    CHECKIN,
                    "status_of",
                    side_effect=[
                        (False, 0, True, 0, "{}"),
                        (True, 10, True, 0, "{}"),
                    ],
                ) as status, \
                patch.object(
                    CHECKIN, "claim_with_retry", return_value=(True, 0, "ok", 10)
                ) as claim, \
                patch.object(CHECKIN, "credits_summary", return_value=10):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})

        self.assertEqual("签到成功", result["status"])
        self.assertEqual("login-device", account["deviceId"])
        self.assertEqual(
            [("token", "login-device"), ("token", "login-device")],
            [call.args for call in status.call_args_list],
        )
        claim.assert_called_once_with(account, {}, "login-device")

    def test_report_uses_selected_reward_value(self):
        account = {
            "accessToken": "token",
            "deviceId": "device",
            "name": "tester",
        }
        with patch.object(CHECKIN, "device_id_for", return_value="device"), \
                patch.object(CHECKIN, "status_of", return_value=(True, 75, True, 0, "{}")), \
                patch.object(CHECKIN, "credits_summary", return_value=None):
            with redirect_stdout(io.StringIO()):
                result = CHECKIN.checkin_account(account, {})
        self.assertEqual("已签到", result["status"])
        self.assertEqual(75, result["credits"])
        self.assertIn("积分 75", result["detail"])


class TraeEntitlementPackTests(unittest.TestCase):
    def test_skips_exhausted_packs_and_reports_earliest_remaining(self):
        payload = {
            "data": {
                "user_entitlement_pack_list": [
                    {
                        "expire_time": "2026-11-02 00:00:00",
                        "entitlement_base_info": {"quota": {"credits_limit": 100}},
                        "usage": {"credits_amount": 40},
                    },
                    {
                        "expire_time": "2026-10-30 00:00:00",
                        "quota": {"credits_limit": 50},
                        "usage": {"credits_amount": 50},
                    },
                    {
                        "expire_time": "2026-11-01 00:00:00",
                        "quota": {"credits_limit": 200},
                        "usage": {"credits_amount": 10},
                    },
                ]
            }
        }
        packs = MONITOR.parse_entitlement_packs(payload)
        self.assertEqual(2, len(packs))
        self.assertEqual("2026-11-01 00:00:00", packs[0]["expire_time"])
        self.assertEqual(190.0, packs[0]["remaining"])
        self.assertEqual(60.0, packs[1]["remaining"])

    def test_accepts_root_level_pack_list(self):
        payload = {
            "user_entitlement_pack_list": [
                {
                    "expire_time": 1761955200000,
                    "quota": {"credits_limit": 10},
                    "usage": {"credits_amount": 3},
                }
            ]
        }
        packs = MONITOR.parse_entitlement_packs(payload)
        self.assertEqual(1, len(packs))
        self.assertEqual(7.0, packs[0]["remaining"])

    def test_falls_back_to_root_list_when_data_is_present(self):
        payload = {
            "data": {},
            "user_entitlement_pack_list": [
                {
                    "expire_time": "2026-11-01 00:00:00",
                    "quota": {"credits_limit": 20},
                    "usage": {"credits_amount": 5},
                }
            ],
        }
        packs = MONITOR.parse_entitlement_packs(payload)
        self.assertEqual(1, len(packs))
        self.assertEqual(15.0, packs[0]["remaining"])

    def test_missing_pack_list_is_empty(self):
        self.assertEqual([], MONITOR.parse_entitlement_packs({"data": {}}))
        self.assertEqual([], MONITOR.parse_entitlement_packs({}))


class TraePickBatchTests(unittest.TestCase):
    """TRAE_BATCH=<数字> 分支必须受数量约束，且非法值不得抛错。"""

    def _pick(self, value, pending, peak=False):
        with patch.dict("os.environ", {"TRAE_BATCH": value}, clear=False), \
                patch.object(CHECKIN, "in_peak_hour", return_value=peak), \
                patch.object(CHECKIN, "bj_now", return_value=time.gmtime(0)):
            return CHECKIN.pick_batch(pending)

    def test_batch_two_returns_two(self):
        self.assertEqual(["a", "b"], self._pick("2", ["a", "b", "c", "d"]))

    def test_batch_one_returns_one(self):
        self.assertEqual(["a"], self._pick("1", ["a", "b", "c"]))

    def test_batch_larger_than_pending_is_capped(self):
        self.assertEqual(["a", "b", "c"], self._pick("9", ["a", "b", "c"]))

    def test_invalid_value_falls_back_to_one(self):
        self.assertEqual(["a"], self._pick("abc", ["a", "b", "c"]))

    def test_all_returns_everything(self):
        self.assertEqual(["a", "b", "c"], self._pick("all", ["a", "b", "c"]))

    def test_peak_hour_returns_everything(self):
        self.assertEqual(["a", "b", "c"], self._pick("1", ["a", "b", "c"], peak=True))

    def test_rotation_uses_beijing_hour(self):
        with patch.dict("os.environ", {"TRAE_BATCH": "1"}, clear=False), \
                patch.object(CHECKIN, "in_peak_hour", return_value=False), \
                patch.object(CHECKIN, "bj_now", return_value=time.gmtime(2 * 3600)):
            self.assertEqual(["c"], CHECKIN.pick_batch(["a", "b", "c", "d"]))

    def test_empty_pending_is_empty(self):
        self.assertEqual([], self._pick("2", []))


class TraeTelegramPushTests(unittest.TestCase):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    def test_unconfigured_skips_request(self):
        with patch.object(CHECKIN, "TG_BOT_TOKEN", ""), \
                patch.object(CHECKIN, "TG_CHAT_ID", ""), \
                patch.object(CHECKIN.urllib.request, "urlopen") as urlopen:
            self.assertFalse(CHECKIN.notify_telegram("title", "body"))
        urlopen.assert_not_called()

    def test_success_posts_truncated_body(self):
        with patch.object(CHECKIN, "TG_BOT_TOKEN", "bot-token"), \
                patch.object(CHECKIN, "TG_CHAT_ID", "chat-id"), \
                patch.object(
                    CHECKIN.urllib.request, "urlopen",
                    return_value=self.Response({"ok": True}),
                ) as urlopen:
            self.assertTrue(CHECKIN.notify_telegram("title", "x" * 5000))
        request = urlopen.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/botbot-token/sendMessage"))
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual("chat-id", payload["chat_id"])
        self.assertEqual(4000, len(payload["text"]))
        self.assertTrue(payload["disable_web_page_preview"])

    def test_failed_response_returns_false(self):
        with patch.object(CHECKIN, "TG_BOT_TOKEN", "bot-token"), \
                patch.object(CHECKIN, "TG_CHAT_ID", "chat-id"), \
                patch.object(
                    CHECKIN.urllib.request, "urlopen",
                    return_value=self.Response({"ok": False}),
                ):
            self.assertFalse(CHECKIN.notify_telegram("title", "body"))

    def test_exception_does_not_leak_bot_token(self):
        output = io.StringIO()
        with patch.object(CHECKIN, "TG_BOT_TOKEN", "secret-bot-token"), \
                patch.object(CHECKIN, "TG_CHAT_ID", "chat-id"), \
                patch.object(
                    CHECKIN.urllib.request, "urlopen",
                    side_effect=RuntimeError("secret-bot-token"),
                ), redirect_stdout(output):
            self.assertFalse(CHECKIN.notify_telegram("title", "body"))
        self.assertNotIn("secret-bot-token", output.getvalue())
        self.assertIn("RuntimeError", output.getvalue())


if __name__ == "__main__":
    unittest.main()
