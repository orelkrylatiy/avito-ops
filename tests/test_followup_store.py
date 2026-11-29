import tempfile
import unittest
from pathlib import Path

from avito_worker.listing_config import Listing
from avito_worker.models import Chat, Message
from avito_worker.store import Store


class FollowupStoreTests(unittest.TestCase):
    def test_deduplicates_after_restart_and_cancels_on_inbound(self):
        listing = Listing('1', 'Slovak', 'sk', 'tutor', True, 'Europe/Moscow', follow_up_enabled=True)
        first = Chat('chat', 'client', (Message('in1', 'in', 'Hello', '2026-11-29T12:00:00+00:00'), Message('out1', 'out', 'Hi', '2026-11-29T12:03:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.db'
            store = Store(path)
            store.ingest([first], bootstrap=True)
            args = dict(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True)
            self.assertFalse(store.plan_followup(**(args | {'history_complete': False})))
            self.assertTrue(store.plan_followup(**args))
            self.assertFalse(store.plan_followup(**args))
            self.assertEqual(store.db.execute('SELECT scheduled_at_utc FROM followup_plans').fetchone()[0], '2026-11-29T12:13:00+00:00')
            store.close()
            store = Store(path)
            self.assertFalse(store.plan_followup(**args))
            updated = Chat('chat', 'client', first.messages + (Message('in2', 'in', 'Thanks', '2026-11-29T12:11:00+00:00'),), listing_id='1')
            store.ingest([updated])
            self.assertEqual(store.db.execute('SELECT status FROM followup_plans').fetchone()[0], 'cancelled')
            self.assertFalse(store.plan_followup(**args))
            store.close()
