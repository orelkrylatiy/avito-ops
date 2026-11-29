import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from avito_worker.guards import HumanRequired, OperationBlocked, ReconRequired, guarded_send
from avito_worker.sender import _validate_chat_id, normalize_send_ui_snapshot, send_one_test_message


def ready_snapshot(**overrides):
    value = {
        "origin": "https://www.avito.ru",
        "path": "/profile/messenger/channel/test-chat",
        "chat_id": "test-chat",
        "login_required": False,
        "captcha": False,
        "loading": False,
        "account_verified": True,
        "history_loaded": True,
        "composer_candidates": [{"tag": "textarea", "placeholder": "Напишите сообщение"}],
        "input_candidates": [{"tag": "textarea", "placeholder": "Напишите сообщение"}],
        "send_button_candidates": [{"tag": "button", "text": "Отправить"}],
        "button_candidates": [{"tag": "button", "text": "Отправить"}],
    }
    value.update(overrides)
    return value


class SendGuardTests(unittest.TestCase):
    def test_explicit_one_shot_test_send_is_authorized(self):
        result = guarded_send(
            target_chat_id="test-chat",
            allowlisted_chat_id="test-chat",
            visible_chat_id="test-chat",
            expected_account_name="Synthetic Seller",
            account_verified=True,
            body="Hello test",
            reviewed_body="Hello test",
            confirmation="SEND test-chat",
        )
        self.assertIsNone(result)

    def test_send_guard_rejects_wrong_chat_account_body_or_confirmation(self):
        common = {
            "target_chat_id": "test-chat",
            "allowlisted_chat_id": "test-chat",
            "visible_chat_id": "test-chat",
            "expected_account_name": "Synthetic Seller",
            "account_verified": True,
            "body": "Hello test",
            "reviewed_body": "Hello test",
            "confirmation": "SEND test-chat",
        }
        for change in (
            {"allowlisted_chat_id": "another-chat"},
            {"visible_chat_id": "another-chat"},
            {"account_verified": False},
            {"reviewed_body": "Changed after review"},
            {"confirmation": "SEND wrong"},
        ):
            with self.subTest(change=change):
                with self.assertRaises((OperationBlocked, HumanRequired)):
                    guarded_send(**(common | change))

    def test_send_guard_rejects_empty_or_overlong_body(self):
        common = {
            "target_chat_id": "test-chat",
            "allowlisted_chat_id": "test-chat",
            "visible_chat_id": "test-chat",
            "expected_account_name": "Synthetic Seller",
            "account_verified": True,
            "body": "",
            "reviewed_body": "",
            "confirmation": "SEND test-chat",
        }
        with self.assertRaises(OperationBlocked):
            guarded_send(**common)
        common["body"] = "x" * 2001
        common["reviewed_body"] = common["body"]
        with self.assertRaises(OperationBlocked):
            guarded_send(**common)
        with self.assertRaises(OperationBlocked):
            guarded_send(**(common | {"target_chat_id": "тест"}))
        with self.assertRaises(OperationBlocked):
            guarded_send(**(common | {"target_chat_id": 123}))


class SendUiSnapshotTests(unittest.TestCase):
    def test_avito_channel_ids_with_tilde_are_supported(self):
        chat_id = "channel~suffix"
        _validate_chat_id(chat_id)
        result = normalize_send_ui_snapshot(
            ready_snapshot(
                chat_id=chat_id,
                path=f"/profile/messenger/channel/{chat_id}",
            ),
            chat_id,
        )
        self.assertEqual(result["chat_id"], chat_id)

    def test_accepts_exact_account_and_test_chat_with_candidates(self):
        result = normalize_send_ui_snapshot(ready_snapshot(), "test-chat")
        self.assertEqual(result["chat_id"], "test-chat")
        self.assertTrue(result["account_verified"])
        self.assertEqual(len(result["composer_candidates"]), 1)
        self.assertEqual(len(result["send_button_candidates"]), 1)

    def test_rejects_wrong_origin_or_target_chat(self):
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(origin="https://example.com"), "test-chat")
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(chat_id="other"), "test-chat")
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(path="/profile/messenger"), "test-chat")

    def test_login_and_captcha_are_classified_before_route_mismatch(self):
        with self.assertRaises(HumanRequired):
            normalize_send_ui_snapshot(
                ready_snapshot(path="/profile/login", chat_id="", login_required=True),
                "test-chat",
            )
        with self.assertRaises(HumanRequired):
            normalize_send_ui_snapshot(ready_snapshot(captcha=True), "test-chat")

    def test_requires_manual_account_check(self):
        with self.assertRaises(HumanRequired):
            normalize_send_ui_snapshot(ready_snapshot(account_verified=False), "test-chat")

    def test_requires_loaded_thread_history_and_valid_candidate_lists(self):
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(loading=True), "test-chat")
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(history_loaded=False), "test-chat")
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(composer_candidates="textarea"), "test-chat")


class FakeStore:
    def __init__(self):
        self.status = None
        self.started_before_click = False

    def begin_test_send(self, chat_id, body):
        self.status = "sending"
        return "attempt-1"

    def finish_test_send(self, attempt_id, *, confirmed):
        if attempt_id != "attempt-1" or self.status != "sending":
            return False
        self.status = "sent" if confirmed else "unknown"
        return True


class FakeLocator:
    def __init__(self, page, kind):
        self.page = page
        self.kind = kind

    async def count(self):
        return 1

    async def evaluate_all(self, expression, body):
        return self.page.message_count

    async def fill(self, body):
        self.page.composer_value = body

    async def evaluate(self, expression):
        return self.page.composer_value

    async def is_enabled(self):
        return True

    async def click(self, timeout):
        self.page.clicks += 1
        self.page.store.started_before_click = self.page.store.status == "sending"
        if self.page.confirm_after_click:
            self.page.message_count += 1
            self.page.composer_value = ""


class FakePage:
    def __init__(self, store, *, confirm_after_click=True):
        self.store = store
        self.confirm_after_click = confirm_after_click
        self.message_count = 1
        self.composer_value = ""
        self.clicks = 0

    def locator(self, selector):
        if selector == '[data-avito-worker-target="composer"]':
            return FakeLocator(self, "composer")
        if selector == '[data-avito-worker-target="send"]':
            return FakeLocator(self, "send")
        if selector == '[data-marker="messageText"]':
            return FakeLocator(self, "messages")
        raise AssertionError(f"Unexpected locator: {selector}")

    async def wait_for_function(self, expression, arg, timeout):
        if r"replace(/\s+/g" not in expression:
            raise AssertionError("Confirmation expression must normalize whitespace correctly")
        if self.confirm_after_click:
            self.asserted_arg = arg
            return
        raise TimeoutError("Synthetic confirmation timeout")


class SendExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def run_with_fake_page(self, *, confirm_after_click=True, snapshot=None):
        store = FakeStore()
        page = FakePage(store, confirm_after_click=confirm_after_click)
        entered = {"value": False}

        @asynccontextmanager
        async def fake_target(*args, **kwargs):
            entered["value"] = True
            yield page, normalize_send_ui_snapshot(snapshot or ready_snapshot(), "test-chat")

        kwargs = {
            "store": store,
            "cdp_url": "http://127.0.0.1:9222",
            "chat_id": "test-chat",
            "allowlisted_chat_id": "test-chat",
            "expected_account_name": "Synthetic Seller",
            "user_data_dir": "/tmp/fake-profile",
            "profile_directory": "Default",
            "body": "A unique test message",
            "confirmation": "SEND test-chat",
        }
        with patch("avito_worker.sender._target_chat_page", fake_target):
            result = await send_one_test_message(**kwargs)
        return result, store, page, entered

    async def test_refuses_to_overwrite_existing_composer_draft(self):
        store = FakeStore()
        page = FakePage(store)
        page.composer_value = "An unsent draft"

        @asynccontextmanager
        async def fake_target(*args, **kwargs):
            yield page, normalize_send_ui_snapshot(ready_snapshot(), "test-chat")

        with patch("avito_worker.sender._target_chat_page", fake_target):
            with self.assertRaisesRegex(OperationBlocked, "already contains an unsent draft"):
                await send_one_test_message(
                    store=store,
                    cdp_url="http://127.0.0.1:9222",
                    chat_id="test-chat",
                    allowlisted_chat_id="test-chat",
                    expected_account_name="Synthetic Seller",
                    user_data_dir="/tmp/fake-profile",
                    profile_directory="Default",
                    body="A unique test message",
                    confirmation="SEND test-chat",
                )

        self.assertEqual(page.composer_value, "An unsent draft")
        self.assertEqual(page.clicks, 0)
        self.assertIsNone(store.status)

    async def test_persists_attempt_before_single_click_and_confirms_sent(self):
        result, store, page, _ = await self.run_with_fake_page()
        self.assertEqual(result["status"], "sent")
        self.assertTrue(store.started_before_click)
        self.assertEqual(store.status, "sent")
        self.assertEqual(page.clicks, 1)
        self.assertEqual(result["automatic_retries"], 0)

    async def test_ambiguous_ui_result_is_unknown_and_never_retried(self):
        store = FakeStore()
        page = FakePage(store, confirm_after_click=False)

        @asynccontextmanager
        async def fake_target(*args, **kwargs):
            yield page, normalize_send_ui_snapshot(ready_snapshot(), "test-chat")

        with patch("avito_worker.sender._target_chat_page", fake_target):
            with self.assertRaisesRegex(OperationBlocked, "UNKNOWN"):
                await send_one_test_message(
                    store=store,
                    cdp_url="http://127.0.0.1:9222",
                    chat_id="test-chat",
                    allowlisted_chat_id="test-chat",
                    expected_account_name="Synthetic Seller",
                    user_data_dir="/tmp/fake-profile",
                    profile_directory="Default",
                    body="A unique test message",
                    confirmation="SEND test-chat",
                )
        self.assertEqual(store.status, "unknown")
        self.assertEqual(page.clicks, 1)

    async def test_non_allowlisted_target_is_rejected_before_browser_access(self):
        store = FakeStore()
        entered = {"value": False}

        @asynccontextmanager
        async def fake_target(*args, **kwargs):
            entered["value"] = True
            yield FakePage(store), normalize_send_ui_snapshot(ready_snapshot(), "test-chat")

        with patch("avito_worker.sender._target_chat_page", fake_target):
            with self.assertRaises(OperationBlocked):
                await send_one_test_message(
                    store=store,
                    cdp_url="http://127.0.0.1:9222",
                    chat_id="test-chat",
                    allowlisted_chat_id="another-chat",
                    expected_account_name="Synthetic Seller",
                    user_data_dir="/tmp/fake-profile",
                    profile_directory="Default",
                    body="A unique test message",
                    confirmation="SEND test-chat",
                )
        self.assertFalse(entered["value"])
        self.assertIsNone(store.status)

    async def test_missing_unique_composer_stops_before_attempt(self):
        store = FakeStore()
        page = FakePage(store)

        @asynccontextmanager
        async def fake_target(*args, **kwargs):
            yield page, normalize_send_ui_snapshot(
                ready_snapshot(composer_candidates=[]), "test-chat"
            )

        with patch("avito_worker.sender._target_chat_page", fake_target):
            with self.assertRaisesRegex(ReconRequired, "unique"):
                await send_one_test_message(
                    store=store,
                    cdp_url="http://127.0.0.1:9222",
                    chat_id="test-chat",
                    allowlisted_chat_id="test-chat",
                    expected_account_name="Synthetic Seller",
                    user_data_dir="/tmp/fake-profile",
                    profile_directory="Default",
                    body="A unique test message",
                    confirmation="SEND test-chat",
                )
        self.assertEqual(page.clicks, 0)
        self.assertIsNone(store.status)


if __name__ == "__main__":
    unittest.main()
