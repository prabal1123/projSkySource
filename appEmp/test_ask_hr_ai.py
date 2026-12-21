import io
import json
import os
import urllib.error
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from app_organizations.models import Organization
from appAuth import ratelimit
from appEmp import ask_hr, ask_hr_ai
from appEmp.models import AskHrUnmatched

ENV = {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "test-model"}
OPTIONS = {"leave_balance": "What is my leave balance?", "next_holiday": "When is the next holiday?"}


def make_viewer(enabled=True, user_pk=7):
    return SimpleNamespace(
        pk=5, user=SimpleNamespace(pk=user_pk),
        organization=SimpleNamespace(ask_hr_ai_enabled=enabled), is_owner=False)


class MaskTests(TestCase):
    def test_masks_personal_data(self):
        text = ("mail priya.s@example.com call +91 98765 43210 aadhaar 123456789012 "
                "pan ABCDE1234F ask Priya Sharma about leave")
        with mock.patch.object(ask_hr_ai, "_org_names", return_value={"Priya", "Sharma"}):
            out = ask_hr_ai.mask(text, object())
        for secret in ("example.com", "98765", "123456789012", "ABCDE1234F"):
            self.assertNotIn(secret, out)
        self.assertNotIn("priya", out.lower())
        self.assertNotIn("sharma", out.lower())
        self.assertIn("[name]", out)
        self.assertIn("leave", out)

    def test_limits_length(self):
        with mock.patch.object(ask_hr_ai, "_org_names", return_value=set()):
            self.assertEqual(len(ask_hr_ai.mask("a " * 1000, object())), ask_hr_ai.MAX_CHARS)


@mock.patch.dict(os.environ, ENV)
class SuggestKeyTests(TestCase):
    def test_switch_off_skips_ai(self):
        with mock.patch.object(ask_hr_ai, "_call_gemini") as call:
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(False), SimpleNamespace(pk=7), "hi", OPTIONS), (None, False))
        call.assert_not_called()

    def test_missing_api_key_skips_ai(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}), \
                mock.patch.object(ask_hr_ai, "_call_gemini") as call:
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS), (None, False))
        call.assert_not_called()

    def test_empty_text_skips_ai(self):
        with mock.patch.object(ask_hr_ai, "_call_gemini") as call:
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "", OPTIONS), (None, False))
        call.assert_not_called()

    def test_valid_key_is_returned(self):
        with mock.patch.object(ask_hr_ai, "_call_gemini", return_value="leave_balance"):
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS), ("leave_balance", True))

    def test_invalid_or_forbidden_keys_are_rejected(self):
        for bad in ("hack", "payroll_total", "none", None, 5, ["leave_balance"]):
            with mock.patch.object(ask_hr_ai, "_call_gemini", return_value=bad):
                self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS), (None, True))

    def test_quota_error_trips_breaker(self):
        with mock.patch.object(ask_hr_ai, "_call_gemini", side_effect=ask_hr_ai.AIQuotaError("q")) as call:
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS), (None, True))
            self.assertTrue(ratelimit.is_tripped(ask_hr_ai.BREAKER_SCOPE))
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS), (None, False))
        self.assertEqual(call.call_count, 1)

    def test_other_error_falls_back_without_breaker(self):
        with mock.patch.object(ask_hr_ai, "_call_gemini", side_effect=ask_hr_ai.AIError("boom")):
            self.assertEqual(ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS), (None, True))
        self.assertFalse(ratelimit.is_tripped(ask_hr_ai.BREAKER_SCOPE))

    def test_per_user_limit_blocks(self):
        with mock.patch.object(ask_hr_ai, "USER_LIMIT", 1), \
                mock.patch.object(ask_hr_ai, "_call_gemini", return_value="leave_balance") as call:
            first = ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS)
            second = ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS)
            other = ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=8), "hi", OPTIONS)
        self.assertEqual(first, ("leave_balance", True))
        self.assertEqual(second, (None, False))
        self.assertEqual(other, ("leave_balance", True))
        self.assertEqual(call.call_count, 2)

    def test_daily_cap_blocks(self):
        with mock.patch.object(ask_hr_ai, "DAILY_LIMIT", 1), \
                mock.patch.object(ask_hr_ai, "_call_gemini", return_value="leave_balance") as call:
            ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=7), "hi", OPTIONS)
            second = ask_hr_ai.suggest_key(make_viewer(), SimpleNamespace(pk=8), "hi", OPTIONS)
        self.assertEqual(second, (None, False))
        self.assertEqual(call.call_count, 1)


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ConfigTests(TestCase):
    def test_default_model_when_env_not_set(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GEMINI_MODEL": ""}):
            self.assertEqual(ask_hr_ai._config(), ("k", "gemini-3.1-flash-lite"))

    def test_env_model_overrides_default(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GEMINI_MODEL": "other-model"}):
            self.assertEqual(ask_hr_ai._config(), ("k", "other-model"))


@mock.patch.dict(os.environ, ENV)
class CallGeminiTests(TestCase):
    def test_parses_key_and_keeps_api_key_out_of_url(self):
        payload = {"candidates": [{"content": {"parts": [{"text": "{\"key\": \"leave_balance\"}"}]}}]}
        with mock.patch.object(ask_hr_ai.urllib.request, "urlopen", return_value=FakeResponse(payload)) as op:
            self.assertEqual(ask_hr_ai._call_gemini("hi", OPTIONS), "leave_balance")
        req = op.call_args[0][0]
        self.assertNotIn("test-key", req.full_url)
        self.assertIn("test-model", req.full_url)
        self.assertEqual(req.get_header("X-goog-api-key"), "test-key")

    def test_429_is_quota_error(self):
        err = urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b""))
        with mock.patch.object(ask_hr_ai.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(ask_hr_ai.AIQuotaError):
                ask_hr_ai._call_gemini("hi", OPTIONS)

    def test_other_http_error_and_timeout_and_bad_shape(self):
        err = urllib.error.HTTPError("u", 500, "Server", {}, io.BytesIO(b"x"))
        with mock.patch.object(ask_hr_ai.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(ask_hr_ai.AIError):
                ask_hr_ai._call_gemini("hi", OPTIONS)
        with mock.patch.object(ask_hr_ai.urllib.request, "urlopen", side_effect=TimeoutError("t")):
            with self.assertRaises(ask_hr_ai.AIError):
                ask_hr_ai._call_gemini("hi", OPTIONS)
        with mock.patch.object(ask_hr_ai.urllib.request, "urlopen", return_value=FakeResponse({})):
            with self.assertRaises(ask_hr_ai.AIError):
                ask_hr_ai._call_gemini("hi", OPTIONS)


class LogTests(TestCase):
    def test_log_rows_and_default_switch(self):
        user = get_user_model().objects.create_user(username="ai_log_user", password="x")
        org = Organization.objects.create(name="Log Org", created_by=user)
        self.assertFalse(org.ask_hr_ai_enabled)
        ask_hr_ai.log_unmatched(org, "some masked text", "leave_balance", True)
        ask_hr_ai.log_unmatched(org, "", None, False)
        ask_hr_ai.log_unmatched(None, "text", None, False)
        row = AskHrUnmatched.objects.get()
        self.assertEqual((row.masked_text, row.ai_key, row.ai_tried), ("some masked text", "leave_balance", True))


class ChatViewTests(TestCase):
    def setUp(self):
        self.v = make_viewer()
        for obj, name, value in (
            (ask_hr, "viewer_for", mock.Mock(return_value=self.v)),
            (ask_hr, "_role_ok", mock.Mock(return_value=True)),
            (ask_hr, "_enabled", mock.Mock(return_value=True)),
            (ask_hr, "answer", mock.Mock(return_value="ANSWER")),
            (ask_hr_ai, "mask", mock.Mock(side_effect=lambda text, org: text)),
            (ask_hr_ai, "log_unmatched", mock.Mock()),
        ):
            patcher = mock.patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
            setattr(self, name.strip("_"), value)

    def post(self, text):
        req = RequestFactory().post("/chat/", {"message": text})
        req.user = SimpleNamespace(pk=7, is_authenticated=True)
        return json.loads(ask_hr.chat_view(req).content)["answer"]

    def test_keyword_match_skips_ai(self):
        with mock.patch.object(ask_hr, "match_keys", return_value=["leave_balance"]), \
                mock.patch.object(ask_hr_ai, "suggest_key") as suggest:
            out = self.post("leave balance")
        suggest.assert_not_called()
        self.assertIn("ANSWER", out)

    def test_miss_uses_ai_key_and_logs(self):
        with mock.patch.object(ask_hr, "match_keys", return_value=[]), \
                mock.patch.object(ask_hr_ai, "suggest_key", return_value=("next_holiday", True)):
            out = self.post("something unusual")
        self.assertIn("When is the next holiday?", out)
        self.assertIn("ANSWER", out)
        self.log_unmatched.assert_called_once_with(self.v.organization, "something unusual", "next_holiday", True)

    def test_ai_crash_gives_normal_reply(self):
        with mock.patch.object(ask_hr, "match_keys", return_value=[]), \
                mock.patch.object(ask_hr_ai, "suggest_key", side_effect=RuntimeError("x")):
            out = self.post("something unusual")
        self.assertIn("I can answer about leave", out)

    def test_ai_no_mapping_gives_normal_reply(self):
        with mock.patch.object(ask_hr, "match_keys", return_value=[]), \
                mock.patch.object(ask_hr_ai, "suggest_key", return_value=(None, True)):
            out = self.post("something unusual")
        self.assertIn("I can answer about leave", out)
        self.log_unmatched.assert_called_once_with(self.v.organization, "something unusual", None, True)

    def test_options_exclude_keys_the_role_cannot_use(self):
        self.role_ok.side_effect = lambda viewer, key: key not in ("payroll_total", "headcount")
        with mock.patch.object(ask_hr, "match_keys", return_value=[]), \
                mock.patch.object(ask_hr_ai, "suggest_key", return_value=(None, True)) as suggest:
            self.post("something unusual")
        options = suggest.call_args[0][3]
        self.assertNotIn("payroll_total", options)
        self.assertNotIn("headcount", options)
        self.assertIn("leave_balance", options)
