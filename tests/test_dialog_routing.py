import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from avito_worker.dialog_routing import (
    ListingTitleUnavailable,
    normalize_dialog_title_snapshot,
    scan_dialog_listing_routes,
)
from avito_worker.listing_config import Listing
from avito_worker.store import Store
from avito_worker.conversation_list import ConversationPreview
from avito_worker.guards import HumanRequired, ReconRequired


def snapshot(**overrides):
    value = {
        "origin": "https://www.avito.ru",
        "path": "/profile/messenger/channel/channel~one",
        "chat_id": "channel~one",
        "account_verified": True,
        "login_required": False,
        "captcha": False,
        "loading": False,
        "history_loaded": True,
        "item_title_present": True,
        "item_title": "Словацкий язык с нуля",
    }
    value.update(overrides)
    return value


def preview(channel_id="channel~one", title="Словацкий язык с нуля", read_state=True):
    return ConversationPreview(
        channel_id, True, bool(title), True, "", read_state, "unknown",
        False, title,
    )


class FakeTitleReader:
    def __init__(self, titles):
        self.titles = titles
        self.opened = []

    async def read_title(self, channel_id):
        self.opened.append(channel_id)
        title = self.titles[channel_id]
        if isinstance(title, Exception):
            raise title
        return title


class DialogTitleSnapshotTests(unittest.TestCase):
    def test_extracts_only_one_verified_dialog_header_title(self):
        self.assertEqual(
            normalize_dialog_title_snapshot(snapshot(), "channel~one"),
            "Словацкий язык с нуля",
        )

    def test_fails_closed_on_wrong_channel_account_loading_or_ambiguous_title(self):
        with self.assertRaises(ReconRequired):
            normalize_dialog_title_snapshot(snapshot(chat_id="other"), "channel~one")
        with self.assertRaises(HumanRequired):
            normalize_dialog_title_snapshot(snapshot(account_verified=False), "channel~one")
        with self.assertRaises(ReconRequired):
            normalize_dialog_title_snapshot(snapshot(history_loaded=False), "channel~one")
        with self.assertRaises(ReconRequired):
            normalize_dialog_title_snapshot(snapshot(item_title="Title\nPrice"), "channel~one")
        with self.assertRaises(ListingTitleUnavailable):
            normalize_dialog_title_snapshot(snapshot(item_title_present=False, item_title=""), "channel~one")


class DialogRouteCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "routing.sqlite3")
        self.listing = Listing(
            "sk", "Словацкий язык", "sk", "slovak", True,
            "Europe/Moscow", aliases=("Словацкий язык с нуля",),
        )

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_unique_alias_is_persisted_and_same_title_is_not_reopened(self):
        row = preview()
        reader = FakeTitleReader({row.channel_id: row.item_title})
        first = await scan_dialog_listing_routes(
            store=self.store, rows=[row], listings={"sk": self.listing},
            title_reader=reader,
        )
        self.assertEqual(first["routed"], 1)
        self.assertEqual(first["opened_dialogs"], 1)
        self.assertEqual(self.store.channel_listing_route(row.channel_id)["listing_id"], "sk")
        second = await scan_dialog_listing_routes(
            store=self.store, rows=[row], listings={"sk": self.listing},
            title_reader=reader,
        )
        self.assertEqual(second["cached_skipped"], 1)
        self.assertEqual(second["opened_dialogs"], 0)
        self.assertEqual(reader.opened, [row.channel_id])

    async def test_unknown_mismatch_and_disabled_profiles_stay_out_of_routing(self):
        rows = [
            preview("unknown", "Немецкий язык"),
            preview("changed", "Словацкий язык"),
            preview("disabled", "Словацкий язык с нуля"),
        ]
        disabled = Listing(
            "inactive", "Inactive", "sk", "inactive-profile", False,
            "Europe/Moscow", aliases=("Словацкий язык с нуля",),
        )
        reader = FakeTitleReader({
            "unknown": "Немецкий язык",
            "changed": "Словацкий язык с нуля",
            "disabled": "Словацкий язык с нуля",
        })
        result = await scan_dialog_listing_routes(
            store=self.store, rows=rows, listings={"inactive": disabled},
            title_reader=reader,
        )
        self.assertEqual(result["manual_review"], 2)
        self.assertEqual(result["disabled"], 1)
        self.assertIsNone(self.store.channel_listing_route("unknown")["listing_id"])
        self.assertIsNone(self.store.channel_listing_route("changed")["listing_id"])
        self.assertEqual(self.store.channel_listing_route("disabled")["status"], "disabled")
        self.assertEqual(result["unread_or_unknown_rows_may_be_marked_read"], 0)

    async def test_ambiguous_alias_is_saved_for_manual_review(self):
        second = Listing(
            "other", "Другой профиль", "de", "other-profile", True,
            "Europe/Moscow", aliases=("Словацкий язык с нуля",),
        )
        row = preview()
        result = await scan_dialog_listing_routes(
            store=self.store, rows=[row], listings={"sk": self.listing, "other": second},
            title_reader=FakeTitleReader({row.channel_id: row.item_title}),
        )
        self.assertEqual(result["ambiguous"], 1)
        self.assertEqual(self.store.channel_listing_route(row.channel_id)["status"], "ambiguous")
        self.assertIsNone(self.store.channel_listing_route(row.channel_id)["listing_id"])

    async def test_duplicate_title_with_identical_effective_route_is_resolved(self):
        duplicate = replace(
            self.listing,
            id="sk-copy",
            name="Duplicate title",
            aliases=("Словацкий язык с нуля",),
        )
        row = preview()
        result = await scan_dialog_listing_routes(
            store=self.store,
            rows=[row],
            listings={"sk": self.listing, "sk-copy": duplicate},
            title_reader=FakeTitleReader({row.channel_id: row.item_title}),
        )
        self.assertEqual(result["routed"], 1)
        self.assertEqual(self.store.channel_listing_route(row.channel_id)["listing_id"], "sk")

    async def test_missing_dialog_title_is_cached_for_manual_review(self):
        row = preview("no-title", "")
        reader = FakeTitleReader({row.channel_id: ListingTitleUnavailable("no header title")})
        result = await scan_dialog_listing_routes(
            store=self.store, rows=[row], listings={"sk": self.listing},
            title_reader=reader,
        )
        self.assertEqual(result["opened_dialogs"], 1)
        self.assertEqual(result["manual_review"], 1)
        cached = self.store.channel_listing_route(row.channel_id)
        self.assertEqual(cached["status"], "manual_review")
        self.assertEqual(cached["display_title"], "")
        self.assertEqual(len(self.store.channel_listing_routes(unresolved_only=True)), 1)

    async def test_changed_title_forces_dialog_recheck(self):
        row = preview()
        self.store.save_channel_listing_route(
            chat_id=row.channel_id, listing_id="sk", display_title=row.item_title,
            status="matched",
        )
        changed = preview(title="Словацкий язык")
        reader = FakeTitleReader({changed.channel_id: changed.item_title})
        result = await scan_dialog_listing_routes(
            store=self.store, rows=[changed], listings={"sk": self.listing},
            title_reader=reader,
        )
        self.assertEqual(result["opened_dialogs"], 1)

    async def test_configuration_change_reroutes_cached_title_without_reopening(self):
        row = preview()
        disabled = Listing(
            "sk", "Словацкий язык", "sk", "slovak", False,
            "Europe/Moscow", aliases=("Словацкий язык с нуля",),
        )
        reader = FakeTitleReader({row.channel_id: row.item_title})
        await scan_dialog_listing_routes(
            store=self.store, rows=[row], listings={"sk": disabled},
            title_reader=reader,
        )
        self.assertEqual(self.store.channel_listing_route(row.channel_id)["status"], "disabled")
        enabled = Listing(
            "sk", "Словацкий язык", "sk", "slovak", True,
            "Europe/Moscow", aliases=("Словацкий язык с нуля",),
        )
        result = await scan_dialog_listing_routes(
            store=self.store, rows=[row], listings={"sk": enabled},
            title_reader=reader,
        )
        self.assertEqual(result["opened_dialogs"], 0)
        self.assertEqual(self.store.channel_listing_route(row.channel_id)["status"], "matched")
        self.assertEqual(reader.opened, [row.channel_id])

    async def test_route_scan_is_bounded(self):
        rows = [preview(f"channel-{i}") for i in range(3)]
        reader = FakeTitleReader({row.channel_id: row.item_title for row in rows})
        result = await scan_dialog_listing_routes(
            store=self.store, rows=rows, listings={"sk": self.listing},
            title_reader=reader, limit=2,
        )
        self.assertEqual(result["opened_dialogs"], 2)
        self.assertEqual(result["remaining"], 1)
        with self.assertRaises(ValueError):
            await scan_dialog_listing_routes(
                store=self.store, rows=rows, listings={"sk": self.listing},
                title_reader=reader, limit=101,
            )


if __name__ == "__main__":
    unittest.main()
