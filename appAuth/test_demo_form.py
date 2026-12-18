import time
from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.test import RequestFactory, TestCase
from django.urls import reverse

from appAuth import views
from appAuth.models import DemoRequest, RateLimitCounter


def token_aged(seconds):
    with mock.patch("time.time", return_value=time.time() - seconds):
        return views._form_token()


VALID = {
    "name": "Asha Rao",
    "company": "Acme",
    "team_size": "1-20",
    "phone": "9876543210",
    "email": "asha@example.com",
    "message": "",
}


class DemoFormTests(TestCase):
    def setUp(self):
        self.url = reverse("demo_request")
        patcher = mock.patch("appAuth.views.send_demo_notification")
        self.notify = patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, token=None, ip="198.51.100.9", meta=None, **extra):
        data = dict(VALID)
        data["form_token"] = token_aged(10) if token is None else token
        data.update(extra)
        return self.client.post(self.url, data, REMOTE_ADDR=ip, secure=True, **(meta or {}))

    def texts(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def test_valid_submission_is_saved_and_notified(self):
        response = self.post()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DemoRequest.objects.count(), 1)
        self.notify.assert_called_once()
        self.assertIn("Thanks", self.texts(response)[0])

    def test_honeypot_gets_thanks_but_saves_nothing(self):
        response = self.post(website="http://spam.example")
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.notify.assert_not_called()
        self.assertIn("Thanks", self.texts(response)[0])
        self.assertFalse(RateLimitCounter.objects.exists())

    def test_missing_token_is_rejected(self):
        response = self.post(token="")
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.assertIn("reload", self.texts(response)[0])

    def test_tampered_token_is_rejected(self):
        response = self.post(token=token_aged(10) + "x")
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.assertIn("reload", self.texts(response)[0])

    def test_too_fast_submission_is_rejected(self):
        response = self.post(token=token_aged(0))
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.assertIn("reload", self.texts(response)[0])

    def test_expired_token_is_rejected(self):
        response = self.post(token=token_aged(7300))
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.assertIn("reload", self.texts(response)[0])

    def test_invalid_input_does_not_use_quota(self):
        for _ in range(7):
            self.post(phone="123")
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.assertFalse(RateLimitCounter.objects.filter(key__startswith="demo:").exists())
        self.post()
        self.assertEqual(DemoRequest.objects.count(), 1)

    def test_sixth_valid_submission_is_blocked(self):
        for _ in range(5):
            self.post()
        response = self.post()
        self.assertEqual(DemoRequest.objects.count(), 5)
        self.assertEqual(self.notify.call_count, 5)
        self.assertIn("Too many", self.texts(response)[-1])

    def test_other_ip_is_not_blocked(self):
        for _ in range(6):
            self.post(ip="198.51.100.9")
        self.post(ip="203.0.113.20")
        self.assertEqual(DemoRequest.objects.count(), 6)

    def test_spoofed_forwarded_for_cannot_dodge_the_limit(self):
        for i in range(6):
            self.post(
                ip="127.0.0.1",
                meta={"HTTP_X_REAL_IP": "203.0.113.7", "HTTP_X_FORWARDED_FOR": f"10.0.0.{i}"},
            )
        self.assertEqual(DemoRequest.objects.count(), 5)


class HomeViewAndIpTests(TestCase):
    def test_get_client_ip_ignores_spoofed_forwarded_for(self):
        req = RequestFactory().get(
            "/", REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="203.0.113.7", HTTP_X_FORWARDED_FOR="1.2.3.4"
        )
        self.assertEqual(views.get_client_ip(req), "203.0.113.7")

    def test_home_view_passes_a_valid_token(self):
        req = RequestFactory().get("/")
        req.user = AnonymousUser()
        with mock.patch("appAuth.views.render") as fake:
            views.home_view(req)
        context = fake.call_args[0][2]
        self.assertIsNotNone(views._form_age(context["form_token"]))
