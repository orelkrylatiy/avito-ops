import json
import tempfile
import unittest
from pathlib import Path

from avito_worker.listing_config import load_listings, route_listing


class ListingRoutingTests(unittest.TestCase):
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
