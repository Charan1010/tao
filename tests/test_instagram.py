import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from backend.providers.instagram import Config, Episode, Ledger, Publisher, PublishError


class Fake:
    offline_only = True

    def __init__(self, status="FINISHED", fail=False, username="tao_sutradhara"):
        self.calls = []
        self.status, self.fail, self.username = status, fail, username

    def request(self, method, url, *, headers, params=None, data=None):
        self.calls.append((method, url, data))
        if url.endswith("/me/assigned_instagram_accounts"):
            return {"data": [{"id": "123", "username": self.username}]}
        if url.endswith("/me"):
            return {"user_id": "123", "username": self.username, "account_type": "MEDIA_CREATOR"}
        if url.endswith("/media"):
            return {"id": "456"}
        if url.endswith("/media_publish"):
            if self.fail:
                raise RuntimeError("secret token")
            return {"id": "789"}
        return {"status_code": self.status}


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name)
        self.video = path / "fake.mp4"
        self.video.write_bytes(b"fake")
        self.ledger = Ledger(path / "ledger.db")
        self.episode = Episode("e1", self.video, "disclosure")

    def pub(self, fake, enabled=True, mode="unified", expires=None):
        return Publisher(
            Config(
                "123",
                enabled=enabled,
                staging_host="test.blob.core.windows.net",
                login_mode=mode,
                granted_scopes=frozenset(
                    {"instagram_basic", "instagram_content_publish"}
                    if mode == "unified"
                    else {"instagram_business_basic", "instagram_business_content_publish"}
                ),
                token_expires_at=expires,
                token_nonexpiring_verified=expires is None,
            ),
            fake,
            self.ledger,
            lambda: "fake-token",
            lambda _: "https://test.blob.core.windows.net/x?sig=fake",
            lambda _: None,
            validator=lambda _: None,
        )

    def test_disabled_no_calls(self):
        fake = Fake()
        self.assertEqual(self.pub(fake, False).run(self.episode).state, "DISABLED")
        self.assertEqual(fake.calls, [])

    def test_success_and_duplicate(self):
        fake = Fake()
        p = self.pub(fake)
        self.assertEqual(p.run(self.episode).media_id, "789")
        self.assertEqual(p.run(self.episode).media_id, "789")
        post = [x for x in fake.calls if x[0] == "POST"]
        self.assertEqual(len(post), 2)
        self.assertEqual(post[0][2]["is_ai_generated"], "true")
        self.assertEqual(self.ledger.read("123", "e1")[2:], ("456", "789"))

    def test_ambiguous_publish_no_retry(self):
        fake = Fake(fail=True)
        p = self.pub(fake)
        self.assertEqual(p.run(self.episode).state, "PUBLISH_PENDING")
        self.assertEqual(p.run(self.episode).state, "PUBLISH_PENDING")
        fake.status = "PUBLISHED"
        self.assertEqual(p.run(self.episode).state, "PUBLISHED_UNKNOWN")
        self.assertEqual(sum(x[1].endswith("/media_publish") for x in fake.calls), 1)

    def test_wrong_identity(self):
        fake = Fake(username="other")
        with self.assertRaisesRegex(PublishError, "identity mismatch"):
            self.pub(fake).run(self.episode)
        self.assertFalse(any(x[0] == "POST" for x in fake.calls))

    def test_not_ready(self):
        fake = Fake(status="IN_PROGRESS")
        p = self.pub(fake)
        self.assertEqual(p.run(self.episode).state, "CONTAINER_CREATED")
        self.assertEqual(sum(x[1].endswith("/456") for x in fake.calls), 5)
        fake.status = "FINISHED"
        self.assertEqual(p.run(self.episode).state, "PUBLISHED")

    def test_expired(self):
        fake = Fake(status="EXPIRED")
        self.assertEqual(self.pub(fake).run(self.episode).state, "EXPIRED")
        self.assertFalse(any(x[1].endswith("/media_publish") for x in fake.calls))

    def test_unified_host_and_identity_path(self):
        fake = Fake()
        self.assertEqual(self.pub(fake).run(self.episode).state, "PUBLISHED")
        self.assertTrue(fake.calls[0][1].endswith("/me/assigned_instagram_accounts"))
        self.assertTrue(all("https://graph.facebook.com/v27.0/" in x[1] for x in fake.calls))

    def test_legacy_explicit_mode(self):
        fake = Fake()
        self.assertEqual(self.pub(fake, mode="instagram").run(self.episode).state, "PUBLISHED")
        self.assertTrue(fake.calls[0][1].endswith("/me"))
        self.assertTrue(all("https://graph.instagram.com/v27.0/" in x[1] for x in fake.calls))

    def test_expired_token_no_http(self):
        fake = Fake()
        with self.assertRaisesRegex(PublishError, "token expired"):
            self.pub(fake, expires=datetime(2000, 1, 1, tzinfo=UTC)).run(self.episode)
        self.assertFalse(fake.calls)

    def test_unverified_unified_metadata(self):
        with self.assertRaisesRegex(ValueError, "scopes"):
            Config("123", enabled=True)
        with self.assertRaisesRegex(ValueError, "expiration"):
            Config(
                "123",
                enabled=True,
                granted_scopes=frozenset({"instagram_basic", "instagram_content_publish"}),
            )

    def test_stale_poller_returns_persisted_terminal_not_its_guess(self):
        fake = Fake(status="IN_PROGRESS")
        p = self.pub(fake)
        self.assertEqual(p.run(self.episode).state, "CONTAINER_CREATED")
        original = self.ledger.transition

        def racing(account, episode, previous, state, **kwargs):
            if state == "EXPIRED":
                original(account, episode, previous, "PUBLISH_PENDING")
                original(account, episode, "PUBLISH_PENDING", "PUBLISHED", media="789")
                return False
            return original(account, episode, previous, state, **kwargs)

        self.ledger.transition = racing
        fake.status = "EXPIRED"
        result = p.run(self.episode)
        self.assertEqual(result.state, "PUBLISHED")
        self.assertEqual(result.media_id, "789")

    def test_caption_immutable_after_reservation(self):
        fake = Fake(status="IN_PROGRESS")
        p = self.pub(fake)
        p.run(self.episode)
        before = len(fake.calls)
        with self.assertRaisesRegex(PublishError, "different content or caption"):
            p.run(Episode("e1", self.video, "changed caption"))
        self.assertEqual(len(fake.calls), before)

    def test_legacy_requires_its_own_scope_and_expiration(self):
        with self.assertRaisesRegex(ValueError, "scopes"):
            Config("123", enabled=True, login_mode="instagram")
        with self.assertRaisesRegex(ValueError, "expiration"):
            Config(
                "123",
                enabled=True,
                login_mode="instagram",
                granted_scopes=frozenset(
                    {"instagram_business_basic", "instagram_business_content_publish"}
                ),
            )

    def test_content_dedup(self):
        p = self.pub(Fake())
        p.run(self.episode)
        with self.assertRaisesRegex(PublishError, "duplicate"):
            p.run(Episode("e2", self.video, "different"))

    def test_unmarked_transport_refused_before_io(self):
        fake = Fake()
        fake.offline_only = False
        publisher = self.pub(fake)
        with self.assertRaisesRegex(PublishError, "actual Instagram transport is disabled"):
            publisher.run(self.episode)
        with self.assertRaisesRegex(PublishError, "actual Instagram transport is disabled"):
            publisher.call("POST", "123/media_publish")
        self.assertEqual(fake.calls, [])
        with self.assertRaisesRegex(PublishError, "missing publication"):
            self.ledger.read("123", "e1")


if __name__ == "__main__":
    unittest.main()
