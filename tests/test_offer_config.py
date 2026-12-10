import json
import tempfile
import unittest
from pathlib import Path

from avito_worker.listing_config import Offer, load_listings


class OfferConfigTests(unittest.TestCase):
    def load_one(self, offer=None, voice=None):
        row = {
            "id": "slovak",
            "name": "Словацкий язык",
            "language": "ru",
            "humanizer_profile": "ilya",
            "enabled": True,
            "timezone": "Europe/Moscow",
        }
        if offer is not None:
            row["offer"] = offer
        if voice is not None:
            row["voice"] = voice
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "listings.json"
            path.write_text(
                json.dumps({"schema_version": 1, "listings": [row]}, ensure_ascii=False),
                encoding="utf-8",
            )
            return load_listings(path)["slovak"]

    def test_offer_and_voice_are_loaded_as_typed_config(self):
        listing = self.load_one(
            offer={
                "price_rub": 987,
                "price_unit": None,
                "price_policy": "on_request",
                "trial": {
                    "available": True, "free": True,
                    "format": "individual", "duration_minutes": None,
                },
                "contact": {"policy": "ask_client", "channel": "Telegram"},
            },
            voice={
                "description": "Коротко и естественно",
                "prefer": ["Прямой ответ"],
                "avoid": ["Канцелярит"],
            },
        )
        self.assertEqual(listing.offer.price_rub, 987)
        self.assertEqual(listing.offer.price_policy, "on_request")
        self.assertTrue(listing.offer.trial_available)
        self.assertTrue(listing.offer.trial_free)
        self.assertEqual(listing.offer.trial_format, "individual")
        self.assertEqual(listing.offer.contact_policy, "ask_client")
        self.assertEqual(listing.offer.contact_channel, "Telegram")
        self.assertEqual(listing.voice_description, "Коротко и естественно")
        self.assertEqual(listing.voice_prefer, ("Прямой ответ",))
        self.assertEqual(listing.voice_avoid, ("Канцелярит",))

    def test_client_contact_request_and_teacher_contact_share_are_separate(self):
        listing = self.load_one(offer={
            "contact": {
                "policy": "ask_client",
                "channel": "номер телефона или Telegram username",
                "share_on_request": {"channel": "Telegram", "handle": "@example"},
            },
        })
        self.assertEqual(listing.offer.contact_channel, "номер телефона или Telegram username")
        self.assertEqual(listing.offer.share_on_request_channel, "Telegram")
        self.assertEqual(listing.offer.share_on_request_handle, "@example")

    def test_pair_offer_is_typed_and_requires_price_and_unit_together(self):
        listing = self.load_one(offer={
            "price_rub": 2000,
            "price_unit": "час",
            "pair_price_rub": 1500,
            "pair_price_unit": "час",
        })
        self.assertEqual(listing.offer.pair_price_rub, 1500)
        self.assertEqual(listing.offer.pair_price_unit, "час")
        with self.assertRaisesRegex(ValueError, "configured together"):
            self.load_one(offer={"price_rub": 2000, "pair_price_rub": 1500})

    def test_legacy_config_keeps_safe_defaults(self):
        listing = self.load_one()
        self.assertEqual(listing.offer, Offer())
        self.assertEqual(listing.voice_prefer, ())
        self.assertEqual(listing.voice_avoid, ())

    def test_invalid_offer_values_fail_closed(self):
        for offer in (
            {"price_rub": -1},
            {"price_rub": 987, "price_policy": "invent"},
            {"price_rub": 987, "counteroffer_price_rub": 987},
            {"trial": {"available": False, "free": True}},
            {"contact": {"policy": "share_configured", "channel": "Telegram"}},
            {"unexpected": "field"},
        ):
            with self.subTest(offer=offer), self.assertRaises(ValueError):
                self.load_one(offer=offer)

    def test_contact_handle_cannot_be_exposed_without_explicit_policy(self):
        with self.assertRaisesRegex(ValueError, "requires share_configured"):
            self.load_one(offer={
                "contact": {"policy": "ask_client", "channel": "Telegram", "handle": "@teacher"}
            })

    def test_voice_config_rejects_unknown_fields(self):
        with self.assertRaisesRegex(ValueError, "invalid voice profile"):
            self.load_one(voice={"description": "ok", "system_prompt": "inject"})


if __name__ == "__main__":
    unittest.main()
