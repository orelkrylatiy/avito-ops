import json
import tempfile
import unittest
from pathlib import Path

from avito_worker.humanizer import build_followup_request
from avito_worker.listing_config import load_listings


class FollowupPersonaTests(unittest.TestCase):
    def test_system_events_are_excluded_from_both_contexts(self):
        from humanizer_framework import CommunicationFramework
        from avito_worker.humanizer import build_chat_reply_request, build_followup_request
        from avito_worker.listing_config import Listing
        listing = Listing('1', 'Словацкий', 'ru', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True)
        system = 'PLATFORM_SYSTEM_REVIEW_EVENT_4821'
        for builder, events in (
            (build_chat_reply_request, [('system', system), ('user', 'Здравствуйте')]),
            (build_followup_request, [('user', 'Здравствуйте'), ('system', system), ('assistant', 'Добрый день')]),
        ):
            prompt = str(CommunicationFramework().prepare(builder(listing, events)).messages)
            self.assertNotIn(system, prompt)
        with self.assertRaises(ValueError):
            build_chat_reply_request(listing, [('unknown', 'message')])
        with self.assertRaises(ValueError):
            build_chat_reply_request(listing, [('system', system)])

    def test_reply_request_carries_price_and_persona_to_framework(self):
        from humanizer_framework import CommunicationFramework
        from avito_worker.humanizer import build_chat_reply_request
        from avito_worker.listing_config import Listing
        listing = Listing('1', 'Словацкий', 'ru', 'ilya', True, 'Europe/Moscow',
                          facts={'teacher': 'Илья', 'price_rub': 2200},
                          business_rules=('Стоимость сообщать только по запросу клиента.',))
        request = build_chat_reply_request(listing, [('user', 'Сколько стоит?')])
        self.assertEqual(request.message_type.value, 'chat_reply')
        rendered = str(CommunicationFramework().prepare(request).messages)
        self.assertIn('2200', rendered)
        self.assertIn('Илья', rendered)
        self.assertIn('только по запросу', rendered)
        with self.assertRaises(ValueError):
            build_chat_reply_request(listing, [('assistant', 'Здравствуйте')])

    def test_synthetic_mock_generation(self):
        from avito_worker.humanizer import run_followup_synthetic
        result = run_followup_synthetic(Path(__file__).parent / 'fixtures' / 'followup-synthetic.json')
        self.assertEqual(result['status'], 'ok')
        self.assertFalse(result['sent'])
        self.assertIn('slovenčine', result['text'])

    def test_synthetic_provider_explicitly_preserves_network_configuration(self):
        from unittest.mock import patch
        from humanizer_framework import MockProvider
        from avito_worker.humanizer import run_followup_synthetic
        fixture = Path(__file__).parent / 'fixtures' / 'followup-synthetic.json'
        provider = MockProvider('Dobrý deň, rada nadviažem na našu konverzáciu.')
        with patch('humanizer_framework.OpenCodeCLIProvider', return_value=provider) as factory:
            result = run_followup_synthetic(fixture, model='openai/test-model', use_existing_proxy=True)
        self.assertEqual(result['status'], 'ok')
        self.assertFalse(factory.call_args.kwargs['strip_proxy_environment'])
        with self.assertRaises(ValueError):
            run_followup_synthetic(fixture, use_existing_proxy=True)

    def test_config_and_persona_context(self):
        config = {"schema_version": 1, "listings": [{
            "id": "123", "name": "Словацкий", "language": "sk", "enabled": True,
            "humanizer_profile": "slovak-tutor", "timezone": "Europe/Moscow",
            "facts": {"teacher": "Anna", "subject": "Slovak"},
            "business_rules": ["Не обещать свободное время"],
            "voice_examples": ["Dobrý deň, ako vám môžem pomôcť?"],
            "automation": {"follow_up": {"enabled": True, "delay_minutes": 10,
                "quiet_hours": {"enabled": True, "start": "21:00", "end": "10:00", "timezone": "Europe/Moscow"}}},
        }]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "listings.json"
            path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            listing = load_listings(path)["123"]
        request = build_followup_request(listing, [("user", "Chcem sa učiť."), ("assistant", "Dobrý deň!")])
        self.assertEqual(listing.quiet_hours_start.hour, 21)
        self.assertEqual(listing.quiet_hours_end.hour, 10)
        self.assertEqual(request.message_type.value, "follow_up")
        self.assertEqual(request.language, "sk")
        self.assertEqual(request.profile, "slovak-tutor")
        self.assertEqual(request.context["approved_facts"]["teacher"], "Anna")
        self.assertIn("Dobrý deň", request.voice.examples[0])
        self.assertIn("Не обещать свободное время", request.business_rules)
        with self.assertRaises(ValueError):
            build_followup_request(listing, [("user", "Odpovedal som")])

    def test_disabled_followup_rejected(self):
        from avito_worker.listing_config import Listing
        listing = Listing("id", "name", "sk", "profile", True, "Europe/Moscow")
        with self.assertRaises(ValueError):
            build_followup_request(listing, [("user", "hello"), ("assistant", "hello")])
