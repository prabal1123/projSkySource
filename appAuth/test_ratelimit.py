from datetime import timedelta
from unittest import mock

from django.test import RequestFactory, TestCase
from django.utils import timezone

from appAuth import ratelimit
from appAuth.models import RateLimitCounter


class ClientIpTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()

    def test_uses_real_ip_behind_loopback(self):
        req = self.rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="203.0.113.7")
        self.assertEqual(ratelimit.client_ip(req), "203.0.113.7")

    def test_spoofed_forwarded_for_is_ignored(self):
        req = self.rf.get(
            "/",
            REMOTE_ADDR="127.0.0.1",
            HTTP_X_REAL_IP="203.0.113.7",
            HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.7",
        )
        self.assertEqual(ratelimit.client_ip(req), "203.0.113.7")

    def test_headers_ignored_when_not_from_loopback(self):
        req = self.rf.get("/", REMOTE_ADDR="198.51.100.9", HTTP_X_REAL_IP="1.2.3.4")
        self.assertEqual(ratelimit.client_ip(req), "198.51.100.9")

    def test_invalid_real_ip_falls_back_to_remote(self):
        req = self.rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="not-an-ip")
        self.assertEqual(ratelimit.client_ip(req), "127.0.0.1")

    def test_ipv6_is_collapsed_to_its_64(self):
        a = self.rf.get("/", REMOTE_ADDR="2001:db8:1:2:aaaa::1")
        b = self.rf.get("/", REMOTE_ADDR="2001:db8:1:2:bbbb::9")
        c = self.rf.get("/", REMOTE_ADDR="2001:db8:1:3::1")
        self.assertEqual(ratelimit.limiter_ip(a), ratelimit.limiter_ip(b))
        self.assertNotEqual(ratelimit.limiter_ip(a), ratelimit.limiter_ip(c))

    def test_ipv4_stays_as_is(self):
        req = self.rf.get("/", REMOTE_ADDR="198.51.100.9")
        self.assertEqual(ratelimit.limiter_ip(req), "198.51.100.9")


class HitTests(TestCase):
    def test_allows_up_to_limit_then_blocks(self):
        for _ in range(5):
            allowed, left = ratelimit.hit("demo", "1.1.1.1", 5, 3600)
            self.assertTrue(allowed)
            self.assertEqual(left, 0)
        allowed, left = ratelimit.hit("demo", "1.1.1.1", 5, 3600)
        self.assertFalse(allowed)
        self.assertGreater(left, 0)
        self.assertLessEqual(left, 3600)

    def test_each_ident_has_its_own_counter(self):
        self.assertTrue(ratelimit.hit("demo", "1.1.1.1", 1, 3600)[0])
        self.assertFalse(ratelimit.hit("demo", "1.1.1.1", 1, 3600)[0])
        self.assertTrue(ratelimit.hit("demo", "2.2.2.2", 1, 3600)[0])

    def test_window_resets_after_expiry(self):
        ratelimit.hit("demo", "1.1.1.1", 1, 3600)
        self.assertFalse(ratelimit.hit("demo", "1.1.1.1", 1, 3600)[0])
        RateLimitCounter.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertTrue(ratelimit.hit("demo", "1.1.1.1", 1, 3600)[0])
        self.assertEqual(RateLimitCounter.objects.get(key="demo:1.1.1.1").count, 1)

    def test_fails_open_on_error(self):
        with mock.patch.object(ratelimit, "_upsert", side_effect=Exception("boom")):
            self.assertEqual(ratelimit.hit("demo", "1.1.1.1", 5, 3600), (True, 0))

    def test_purge_removes_expired_rows(self):
        RateLimitCounter.objects.create(
            key="old:1", count=3, expires_at=timezone.now() - timedelta(hours=1)
        )
        with mock.patch.object(ratelimit.random, "random", return_value=0.0):
            ratelimit.hit("demo", "9.9.9.9", 5, 3600)
        self.assertFalse(RateLimitCounter.objects.filter(key="old:1").exists())


class BreakerTests(TestCase):
    def test_not_tripped_by_default(self):
        self.assertFalse(ratelimit.is_tripped("ai"))

    def test_trip_then_expire(self):
        ratelimit.trip("ai", 600)
        self.assertTrue(ratelimit.is_tripped("ai"))
        RateLimitCounter.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(ratelimit.is_tripped("ai"))

    def test_error_counts_as_tripped(self):
        with mock.patch.object(ratelimit, "RateLimitCounter") as fake:
            fake.objects.filter.side_effect = Exception("boom")
            self.assertTrue(ratelimit.is_tripped("ai"))
