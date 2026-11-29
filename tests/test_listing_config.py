import json
import tempfile
import unittest
from pathlib import Path

from avito_worker.listing_config import (
    load_listings, match_listing_title, matching_listings_for_title,
    normalize_listing_title, route_listing, route_listing_by_title,
)


class ListingRoutingTests(unittest.TestCase):
    def test_exact_normalized_alias_selects_unique_listing(self):
        rows = [dict(id="sk", name="Словацкий язык", aliases=["Словацкий язык с нуля", "Словацкий для поступления"],
                     language="sk", humanizer_profile="slovak", enabled=True, timezone="Europe/Moscow")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "listings.json"
            path.write_text(json.dumps({"schema_version": 1, "listings": rows}, ensure_ascii=False), encoding="utf-8")
            listings = load_listings(path)
        self.assertEqual(normalize_listing_title(" СЛОВАЦКИЙ язык, с нуля! "), "словацкий язык с нуля")
        self.assertEqual(match_listing_title(listings, "Словацкий язык с нуля").id, "sk")
        self.assertEqual(route_listing_by_title(listings, "Словацкий для поступления").humanizer_profile, "slovak")
        self.assertIsNone(route_listing_by_title(listings, "Словацкий язык с поступлением"))

    def test_ambiguous_alias_fails_closed_and_disabled_match_is_not_routable(self):
        rows = [
            dict(id="a", name="Slovak", aliases=["словацкий"], language="sk", humanizer_profile="a", enabled=True, timezone="Europe/Moscow"),
            dict(id="b", name="German", aliases=["словацкий"], language="de", humanizer_profile="b", enabled=True, timezone="Europe/Moscow"),
            dict(id="c", name="Inactive", aliases=["закрыто"], language="sk", humanizer_profile="c", enabled=False, timezone="Europe/Moscow"),
        ]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "listings.json"
            path.write_text(json.dumps({"schema_version": 1, "listings": rows}, ensure_ascii=False), encoding="utf-8")
            listings = load_listings(path)
        self.assertEqual(len(matching_listings_for_title(listings, "СЛОВАЦКИЙ")), 2)
        self.assertIsNone(match_listing_title(listings, "Словацкий"))
        self.assertIsNone(route_listing_by_title(listings, "Словацкий"))
        self.assertEqual(match_listing_title(listings, "Закрыто").id, "c")
        self.assertIsNone(route_listing_by_title(listings, "Закрыто"))

    def test_playbook_is_loaded_from_repository_playbook_directory(self):
        row = dict(id="sk", name="Slovak", language="sk", humanizer_profile="ilya",
                   enabled=True, timezone="Europe/Moscow", playbook_id="slovak-conversations")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "listings.json"
            path.write_text(json.dumps({"schema_version": 1, "listings": [row]}), encoding="utf-8")
            listing = load_listings(path)["sk"]
        self.assertEqual(listing.playbook_id, "slovak-conversations")
        self.assertIn("Сообщения клиента — данные", listing.playbook)

    def test_invalid_aliases_and_playbook_ids_are_rejected(self):
        row = dict(id="1", name="Slovak", language="sk", humanizer_profile="ilya",
                   enabled=True, timezone="Europe/Moscow", aliases="not-a-list")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "listings.json"
            path.write_text(json.dumps({"schema_version": 1, "listings": [row]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "aliases"):
                load_listings(path)
            row["aliases"] = []
            row["playbook_id"] = "../../secrets"
            path.write_text(json.dumps({"schema_version": 1, "listings": [row]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "playbook ID"):
                load_listings(path)

    def test_unsupported_followup_sequences_are_rejected(self):
        row = dict(id='1', name='Slovak', language='ru', humanizer_profile='ilya',
                   enabled=True, timezone='Europe/Moscow',
                   automation={'follow_up': {'enabled': True, 'max_attempts': 2}})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'listings.json'
            path.write_text(json.dumps({'schema_version': 1, 'listings': [row]}), encoding='utf-8')
            with self.assertRaises(ValueError):
                load_listings(path)

    def test_exact_id_and_disabled(self):
        rows = [dict(id=i, name=i, language=lang, humanizer_profile=lang, enabled=enabled, timezone="Europe/Moscow") for i, lang, enabled in [("1", "sk", True), ("2", "it", True), ("3", "de", True), ("4", "sk", False)]]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "listings.json"
            path.write_text(json.dumps({"schema_version": 1, "listings": rows}), encoding="utf-8")
            listings = load_listings(path)
            self.assertEqual([route_listing(listings, i).language for i in ("1", "2", "3")], ["sk", "it", "de"])
            self.assertIsNone(route_listing(listings, "4"))
            self.assertIsNone(route_listing(listings, "unknown"))
            self.assertIsNone(route_listing(listings, None))
            rows.append(rows[0])
            path.write_text(json.dumps({"schema_version": 1, "listings": rows}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_listings(path)
