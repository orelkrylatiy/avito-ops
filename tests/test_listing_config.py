import json
import tempfile
import unittest
from pathlib import Path

from avito_worker.listing_config import (
    load_listings, match_listing_title, matching_listings_for_title,
    normalize_listing_title, route_listing, route_listing_by_title,
)


class ListingRoutingTests(unittest.TestCase):
    def write_config(self, root, routes, personas):
        config_path = root / "listings.json"
        persona_dir = root / "personas"
        persona_dir.mkdir(exist_ok=True)
        config_path.write_text(
            json.dumps({"schema_version": 2, "listings": routes}, ensure_ascii=False),
            encoding="utf-8",
        )
        for persona_id, payload in personas.items():
            (persona_dir / f"{persona_id}.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        return config_path, persona_dir

    def persona(self, persona_id="slovak-tutor", **overrides):
        payload = {
            "schema_version": 1,
            "id": persona_id,
            "language": "ru",
            "humanizer_profile": persona_id,
            "domain": "tutoring",
            "facts": {"teacher": "Example Teacher", "subject": "Slovak"},
            "offer": {"price_rub": 987, "price_unit": "час"},
            "business_rules": ["Только подтвержденные условия"],
            "persona_instructions": "Позиционирование тестовой персоны.",
            "voice": {"description": "Коротко и естественно", "prefer": ["Прямой ответ"], "avoid": ["Канцелярит"]},
            "voice_examples": ["Здравствуйте! Чем могу помочь?"],
            "automation": {"follow_up": {"enabled": True, "delay_minutes": 10, "max_attempts": 1}},
        }
        payload.update(overrides)
        return payload

    def test_exact_normalized_alias_selects_unique_listing_and_external_persona(self):
        routes = [{
            "id": "sk", "name": "Словацкий язык",
            "aliases": ["Словацкий язык с нуля", "Словацкий для поступления"],
            "persona_id": "slovak-tutor", "enabled": True, "timezone": "Europe/Moscow",
        }]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, persona_dir = self.write_config(root, routes, {"slovak-tutor": self.persona()})
            listings = load_listings(path, persona_dir=persona_dir)
        self.assertEqual(normalize_listing_title(" СЛОВАЦКИЙ язык, с нуля! "), "словацкий язык с нуля")
        self.assertEqual(match_listing_title(listings, "Словацкий язык с нуля").id, "sk")
        selected = route_listing_by_title(listings, "Словацкий для поступления")
        self.assertEqual(selected.humanizer_profile, "slovak-tutor")
        self.assertEqual(selected.facts["teacher"], "Example Teacher")
        self.assertEqual(selected.persona_id, "slovak-tutor")
        self.assertEqual(selected.persona_instructions, "Позиционирование тестовой персоны.")
        self.assertIsNone(route_listing_by_title(listings, "Словацкий язык с поступлением"))

    def test_ambiguous_alias_fails_closed_and_disabled_match_is_not_routable(self):
        routes = [
            {"id": "a", "name": "Slovak", "aliases": ["словацкий"], "persona_id": "a", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "b", "name": "German", "aliases": ["словацкий"], "persona_id": "b", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "c", "name": "Inactive", "aliases": ["закрыто"], "persona_id": "c", "enabled": False, "timezone": "Europe/Moscow"},
        ]
        personas = {key: self.persona(key) for key in ("a", "b", "c")}
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, personas)
            listings = load_listings(path, persona_dir=persona_dir)
        self.assertEqual(len(matching_listings_for_title(listings, "СЛОВАЦКИЙ")), 2)
        self.assertIsNone(match_listing_title(listings, "Словацкий"))
        self.assertIsNone(route_listing_by_title(listings, "Словацкий"))
        self.assertEqual(match_listing_title(listings, "Закрыто").id, "c")
        self.assertIsNone(route_listing_by_title(listings, "Закрыто"))

    def test_duplicate_exact_title_routes_only_when_effective_settings_are_identical(self):
        routes = [
            {"id": "a", "name": "Словацкий язык с нуля", "aliases": [], "persona_id": "same", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "b", "name": "Словацкий язык с нуля", "aliases": [], "persona_id": "same", "enabled": True, "timezone": "Europe/Moscow"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(
                Path(directory), routes, {"same": self.persona("same")},
            )
            listings = load_listings(path, persona_dir=persona_dir)
        self.assertEqual(len(matching_listings_for_title(listings, "Словацкий язык с нуля")), 2)
        self.assertIsNone(match_listing_title(listings, "Словацкий язык с нуля"))
        self.assertEqual(route_listing_by_title(listings, "Словацкий язык с нуля").id, "a")

        routes[1]["timezone"] = "Europe/Paris"
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(
                Path(directory), routes, {"same": self.persona("same")},
            )
            listings = load_listings(path, persona_dir=persona_dir)
        self.assertIsNone(route_listing_by_title(listings, "Словацкий язык с нуля"))

    def test_shared_sales_playbook_is_loaded_from_private_path(self):
        routes = [{
            "id": "sk", "name": "Slovak", "persona_id": "slovak-tutor",
            "enabled": True, "timezone": "Europe/Moscow",
        }]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, persona_dir = self.write_config(root, routes, {"slovak-tutor": self.persona()})
            playbook_path = root / "sales-playbook.md"
            playbook_path.write_text("PRIVATE_SHARED_SALES_STRATEGY", encoding="utf-8")
            listing = load_listings(
                path, persona_dir=persona_dir, sales_playbook_path=playbook_path
            )["sk"]
        self.assertEqual(listing.playbook, "PRIVATE_SHARED_SALES_STRATEGY")

    def test_owner_configured_weekday_and_weekend_trial_windows_load(self):
        routes = [{
            "id": "sk", "name": "Slovak", "persona_id": "slovak-tutor",
            "enabled": True, "timezone": "Europe/Moscow",
        }]
        schedule = {
            "timezone": "Europe/Moscow",
            "weekdays": {"start": "14:00", "end": "19:00"},
            "weekends": {"start": "12:00", "end": "20:00"},
            "weekdays_proposals": ["16:00", "17:00", "18:00"],
            "weekends_proposals": ["14:00", "16:00", "18:00"],
        }
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(
                Path(directory), routes,
                {"slovak-tutor": self.persona(trial_schedule=schedule)},
            )
            listing = load_listings(path, persona_dir=persona_dir)["sk"]
        self.assertEqual(listing.trial_schedule.timezone, "Europe/Moscow")
        self.assertEqual(listing.trial_schedule.weekdays_start.isoformat(), "14:00:00")
        self.assertEqual(listing.trial_schedule.weekends_end.isoformat(), "20:00:00")
        self.assertEqual(
            [item.isoformat() for item in listing.trial_schedule.weekdays_proposals],
            ["16:00:00", "17:00:00", "18:00:00"],
        )

    def test_trial_invitation_template_loads_from_persona_config(self):
        routes = [{
            "id": "sk", "name": "Slovak", "persona_id": "slovak-tutor",
            "enabled": True, "timezone": "Europe/Moscow",
        }]
        persona = self.persona("slovak-tutor")
        persona["trial_invitation_template"] = (
            "Здравствуйте, давайте попробуем поставить {trial_wording} "
            "{trial_slot}. Вам удобно?"
        )
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(
                Path(directory), routes, {"slovak-tutor": persona},
            )
            listing = load_listings(path, persona_dir=persona_dir)["sk"]
        self.assertIn("{trial_slot}", listing.trial_invitation_template)

    def test_pair_price_followup_template_loads_only_with_approved_pair_offer(self):
        routes = [{
            "id": "sk", "name": "Slovak", "persona_id": "slovak-tutor",
            "enabled": True, "timezone": "Europe/Moscow",
        }]
        persona = self.persona(
            offer={
                "price_rub": 2000, "price_unit": "час",
                "pair_price_rub": 1500, "pair_price_unit": "час",
            },
            pair_price_followup_template=(
                "Пара стоит {pair_price_rub} ₽ за {pair_price_unit}. Рассмотреть?"
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {"slovak-tutor": persona})
            listing = load_listings(path, persona_dir=persona_dir)["sk"]
        self.assertEqual(listing.offer.pair_price_rub, 1500)
        self.assertEqual(listing.pair_price_followup_template, persona["pair_price_followup_template"])

        persona["offer"].pop("pair_price_unit")
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {"slovak-tutor": persona})
            with self.assertRaisesRegex(ValueError, "configured together"):
                load_listings(path, persona_dir=persona_dir)

    def test_persona_file_is_required_and_identifier_cannot_escape_directory(self):
        routes = [{
            "id": "sk", "name": "Slovak", "persona_id": "../outside",
            "enabled": True, "timezone": "Europe/Moscow",
        }]
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {})
            with self.assertRaisesRegex(ValueError, "persona ID"):
                load_listings(path, persona_dir=persona_dir)

        routes[0]["persona_id"] = "missing"
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {})
            with self.assertRaisesRegex(ValueError, "persona profile not found"):
                load_listings(path, persona_dir=persona_dir)

    def test_invalid_persona_schema_and_duplicate_listing_ids_are_rejected(self):
        routes = [
            {"id": "same", "name": "One", "persona_id": "p", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "same", "name": "Two", "persona_id": "p", "enabled": True, "timezone": "Europe/Moscow"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {"p": self.persona("p")})
            with self.assertRaisesRegex(ValueError, "duplicate listing ID"):
                load_listings(path, persona_dir=persona_dir)

        routes.pop()
        invalid = self.persona("p", unexpected_private_field="not allowed")
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {"p": invalid})
            with self.assertRaisesRegex(ValueError, "invalid persona profile"):
                load_listings(path, persona_dir=persona_dir)

    def test_legacy_inline_config_is_supported_but_repository_playbook_ids_are_rejected(self):
        row = {
            "id": "legacy", "name": "Legacy", "language": "ru",
            "humanizer_profile": "legacy", "enabled": True, "timezone": "Europe/Moscow",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "listings.json"
            path.write_text(json.dumps({"schema_version": 1, "listings": [row]}), encoding="utf-8")
            self.assertEqual(load_listings(path)["legacy"].id, "legacy")
            row["playbook_id"] = "old-repository-playbook"
            path.write_text(json.dumps({"schema_version": 1, "listings": [row]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "private persona file"):
                load_listings(path)

    def test_unsupported_followup_sequences_are_rejected(self):
        persona = self.persona(
            "p",
            automation={"follow_up": {"enabled": True, "max_attempts": 2}},
        )
        routes = [{
            "id": "1", "name": "Slovak", "persona_id": "p",
            "enabled": True, "timezone": "Europe/Moscow",
        }]
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, {"p": persona})
            with self.assertRaises(ValueError):
                load_listings(path, persona_dir=persona_dir)

    def test_exact_id_and_disabled(self):
        routes = [
            {"id": "1", "name": "One", "persona_id": "sk", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "2", "name": "Two", "persona_id": "it", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "3", "name": "Three", "persona_id": "de", "enabled": True, "timezone": "Europe/Moscow"},
            {"id": "4", "name": "Four", "persona_id": "inactive", "enabled": False, "timezone": "Europe/Moscow"},
        ]
        personas = {key: self.persona(key) for key in ("sk", "it", "de", "inactive")}
        with tempfile.TemporaryDirectory() as directory:
            path, persona_dir = self.write_config(Path(directory), routes, personas)
            listings = load_listings(path, persona_dir=persona_dir)
        self.assertEqual([route_listing(listings, i).persona_id for i in ("1", "2", "3")], ["sk", "it", "de"])
        self.assertIsNone(route_listing(listings, "4"))
        self.assertIsNone(route_listing(listings, "unknown"))
        self.assertIsNone(route_listing(listings, None))


if __name__ == "__main__":
    unittest.main()
