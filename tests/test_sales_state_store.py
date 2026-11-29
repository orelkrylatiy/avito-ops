import tempfile
import unittest
from pathlib import Path

from avito_worker.models import Chat, Message
from avito_worker.sales_engine import SalesRuntimeContext
from avito_worker.store import Store


class SalesStateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "state.sqlite3")
        self.chat = Chat(
            "chat-1",
            "client",
            (Message("in-1", "in", "Хочу учить словацкий", "2026-11-30T00:00:00+00:00"),),
            listing_id="slovak",
        )
        self.store.ingest([self.chat], bootstrap=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_sales_state_round_trips_and_survives_restart(self):
        state = SalesRuntimeContext(
            stage="discovery",
            client_goal="поступление в Словакию",
            current_level="A1",
            price_state="quoted",
            quoted_price_rub=2200,
        )
        self.store.save_sales_state(chat_id="chat-1", listing_id="slovak", state=state)
        self.assertEqual(
            self.store.load_sales_state(chat_id="chat-1", listing_id="slovak"),
            state,
        )
        path = self.store.path
        self.store.close()
        self.store = Store(path)
        self.assertEqual(
            self.store.load_sales_state(chat_id="chat-1", listing_id="slovak"),
            state,
        )

    def test_missing_state_is_not_fabricated(self):
        self.assertIsNone(
            self.store.load_sales_state(chat_id="chat-1", listing_id="slovak")
        )

    def test_state_requires_verified_chat_and_matching_listing(self):
        state = SalesRuntimeContext(stage="discovery")
        with self.assertRaisesRegex(ValueError, "before a verified chat"):
            self.store.save_sales_state(chat_id="unknown", listing_id="slovak", state=state)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.store.save_sales_state(chat_id="chat-1", listing_id="italian", state=state)
        self.store.save_sales_state(chat_id="chat-1", listing_id="slovak", state=state)
        with self.assertRaisesRegex(ValueError, "different listing"):
            self.store.load_sales_state(chat_id="chat-1", listing_id="italian")

    def test_unresolved_or_changed_listing_route_clears_state(self):
        self.store.save_sales_state(
            chat_id="chat-1",
            listing_id="slovak",
            state=SalesRuntimeContext(stage="discovery"),
        )
        self.store.save_channel_listing_route(
            chat_id="chat-1",
            listing_id="slovak",
            display_title="Словацкий язык",
            status="matched",
        )
        self.assertIsNotNone(
            self.store.load_sales_state(chat_id="chat-1", listing_id="slovak")
        )
        self.store.save_channel_listing_route(
            chat_id="chat-1",
            listing_id=None,
            display_title="Неизвестное объявление",
            status="manual_review",
        )
        self.assertIsNone(
            self.store.load_sales_state(chat_id="chat-1", listing_id="slovak")
        )

    def test_ingesting_chat_under_another_listing_invalidates_old_state(self):
        self.store.save_sales_state(
            chat_id="chat-1",
            listing_id="slovak",
            state=SalesRuntimeContext(stage="discovery"),
        )
        changed = Chat(
            "chat-1",
            "client",
            self.chat.messages,
            listing_id="italian",
        )
        self.store.ingest([changed])
        self.assertIsNone(
            self.store.load_sales_state(chat_id="chat-1", listing_id="italian")
        )


if __name__ == "__main__":
    unittest.main()
