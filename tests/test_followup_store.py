import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from avito_worker.listing_config import Listing
from avito_worker.models import Chat, Message
from avito_worker.store import Store
from avito_worker.followup import prepare_due_draft


class FollowupStoreTests(unittest.TestCase):
    def test_due_candidates_after_restart_require_current_listing_and_fresh_check(self):
        from dataclasses import replace
        listing = Listing('1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True)
        chat = Chat('chat', 'client', (Message('in1', 'in', 'Hello', '2026-11-29T12:00:00+00:00'), Message('out1', 'out', 'Hi', '2026-11-29T12:03:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.db'
            store = Store(path)
            store.ingest([chat], bootstrap=True)
            self.assertTrue(store.plan_followup(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True))
            store.close()
            store = Store(path)
            now = datetime(2026, 11, 29, 12, 13, tzinfo=UTC)
            self.assertEqual(store.due_followup_candidates(now=datetime(2026, 11, 29, 12, 12, tzinfo=UTC), listings={'1': listing}), [])
            self.assertEqual(store.due_followup_candidates(now=now, listings={}), [])
            self.assertEqual(store.due_followup_candidates(now=now, listings={'1': replace(listing, enabled=False)}), [])
            self.assertEqual(store.due_followup_candidates(now=now, listings={'1': replace(listing, follow_up_enabled=False)}), [])
            candidates = store.due_followup_candidates(now=now, listings={'1': listing})
            self.assertEqual(len(candidates), 1)
            self.assertTrue(candidates[0]['requires_fresh_verification'])
            self.assertNotIn('text', candidates[0])
            with self.assertRaises(ValueError):
                store.due_followup_candidates(now=datetime(2026, 11, 29, 12, 13), listings={'1': listing})
            reply = Chat('chat', 'client', chat.messages + (Message('in2', 'in', 'Thanks', '2026-11-29T12:11:00+00:00'),), listing_id='1')
            store.ingest([reply])
            self.assertEqual(store.due_followup_candidates(now=now, listings={'1': listing}), [])
            store.close()

    def test_new_outbound_cancels_old_plan_before_replanning(self):
        listing = Listing('1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True)
        first = Chat('chat', 'client', (Message('in1', 'in', 'Hello', '2026-11-29T12:00:00+00:00'), Message('out1', 'out', 'Hi', '2026-11-29T12:03:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.db'
            store = Store(path)
            store.ingest([first], bootstrap=True)
            args = dict(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True)
            self.assertTrue(store.plan_followup(**args))
            store.close()
            store = Store(path)
            self.assertFalse(store.plan_followup(**args))
            latest = Chat('chat', 'client', first.messages + (Message('out2', 'out', 'Additional detail', '2026-11-29T12:04:00+00:00'),), listing_id='1')
            store.ingest([latest])
            self.assertEqual(store.db.execute("SELECT status FROM followup_plans WHERE outbound_message_id='out1'").fetchone()[0], 'cancelled')
            self.assertTrue(store.plan_followup(**(args | {'outbound_message_id': 'out2', 'latest_message_id': 'out2'})))
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM followup_plans WHERE status='pending'").fetchone()[0], 1)
            store.close()

    def test_listing_quiet_hours_are_applied_to_plan(self):
        from datetime import time
        listing = Listing('1', 'Slovak', 'sk', 'tutor', True, 'Asia/Almaty',
                          follow_up_enabled=True, quiet_hours_start=time(21),
                          quiet_hours_end=time(10), quiet_hours_timezone='Europe/Moscow')
        chat = Chat('chat', 'client', (Message('in1', 'in', 'Hello', '2026-11-29T17:50:00+00:00'), Message('out1', 'out', 'Hi', '2026-11-29T17:55:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([chat], bootstrap=True)
            self.assertTrue(store.plan_followup(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True))
            self.assertEqual(store.db.execute('SELECT scheduled_at_utc FROM followup_plans').fetchone()[0], '2026-11-30T07:00:00+00:00')
            store.close()

    def test_due_draft_uses_persona_once(self):
        from humanizer_framework import MockProvider
        listing = Listing('1', 'Slovak', 'sk', 'tutor', True, 'Europe/Moscow', facts={'subject': 'Slovak'}, follow_up_enabled=True)
        chat = Chat('chat', 'client', (Message('in1', 'in', 'Dobrý deň', '2026-11-29T12:00:00+00:00'), Message('out1', 'out', 'Dobrý deň', '2026-11-29T12:03:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([chat], bootstrap=True)
            store.plan_followup(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True)
            provider = MockProvider('Dobrý deň, rada nadviažem na našu konverzáciu.')
            args = dict(now=datetime(2026, 11, 29, 12, 13, tzinfo=UTC), history_complete=True, eligible=True)
            self.assertFalse(prepare_due_draft(store, listing, chat, provider, **(args | {'eligible': False})))
            self.assertTrue(prepare_due_draft(store, listing, chat, provider, **args))
            self.assertFalse(prepare_due_draft(store, listing, chat, provider, **args))
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM followup_drafts').fetchone()[0], 1)
            store.close()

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
            draft_args = dict(chat_id='chat', outbound_message_id='out1', listing_id='1', text='Синтетический черновик')
            self.assertFalse(store.save_followup_draft(**draft_args, now=datetime(2026, 11, 29, 12, 12, tzinfo=UTC)))
            self.assertTrue(store.save_followup_draft(**draft_args, now=datetime(2026, 11, 29, 12, 13, tzinfo=UTC)))
            self.assertFalse(store.save_followup_draft(**draft_args, now=datetime(2026, 11, 29, 12, 13, tzinfo=UTC)))
            self.assertEqual(store.followup_draft('chat', 'out1')['status'], 'needs_review')
            self.assertIsNone(store.followup_draft('chat', 'unknown'))
            store.close()
            store = Store(path)
            self.assertFalse(store.plan_followup(**args))
            updated = Chat('chat', 'client', first.messages + (Message('in2', 'in', 'Thanks', '2026-11-29T12:11:00+00:00'),), listing_id='1')
            store.ingest([updated])
            self.assertEqual(store.db.execute('SELECT status FROM followup_plans').fetchone()[0], 'cancelled')
            self.assertIsNone(store.followup_draft('chat', 'out1'))
            self.assertFalse(store.plan_followup(**args))
            self.assertEqual(store.followup_plans()[0]['status'], 'cancelled')
            store.close()
