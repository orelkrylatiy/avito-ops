import unittest

from avito_worker.guards import HumanRequired, OperationBlocked, ReconRequired, guarded_send
from avito_worker.sender import normalize_send_ui_snapshot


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


class SendUiSnapshotTests(unittest.TestCase):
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

    def test_requires_manual_login_and_account_checks(self):
        with self.assertRaises(HumanRequired):
            normalize_send_ui_snapshot(ready_snapshot(login_required=True), "test-chat")
        with self.assertRaises(HumanRequired):
            normalize_send_ui_snapshot(ready_snapshot(captcha=True), "test-chat")
        with self.assertRaises(HumanRequired):
            normalize_send_ui_snapshot(ready_snapshot(account_verified=False), "test-chat")

    def test_requires_loaded_thread_history(self):
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(loading=True), "test-chat")
        with self.assertRaises(ReconRequired):
            normalize_send_ui_snapshot(ready_snapshot(history_loaded=False), "test-chat")


if __name__ == "__main__":
    unittest.main()
