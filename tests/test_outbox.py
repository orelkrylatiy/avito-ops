import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from avito_worker.guards import OperationBlocked, guarded_send
from avito_worker.listing_config import Listing
from avito_worker.models import Chat, Message
from avito_worker.outbox import FollowupOutbox
from avito_worker.store import Store


class FollowupOutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = Store(self.path)
        self.listing = Listing('listing', 'Example', 'ru', 'teacher', True, 'Europe/Moscow', follow_up_enabled=True)
        self.chat = Chat('chat', 'synthetic', (Message('in', 'in', 'Hello', '2026-11-29T12:00:00Z'), Message('out', 'out', 'Hi', '2026-11-29T12:03:00Z')), listing_id='listing')
        self.store.ingest([self.chat], bootstrap=True)
        self.store.plan_followup(chat_id='chat', listing=self.listing, outbound_message_id='out', history_complete=True, latest_message_id='out', eligible=True)
        self.store.save_followup_draft(chat_id='chat', outbound_message_id='out', listing_id='listing', now=datetime(2026, 11, 29, 12, 13, tzinfo=UTC), text='Synthetic follow-up')
        self.outbox = FollowupOutbox(self.store)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_exact_approval_and_one_use_survive_restart(self):
        item = self.outbox.stage('chat', 'out')
        self.assertEqual(item, self.outbox.stage('chat', 'out'))
        self.assertFalse(self.outbox.approve(item, 'Changed follow-up'))
        self.assertFalse(self.outbox.claim_once(item))
        self.assertTrue(self.outbox.approve(item, 'Synthetic follow-up'))
        self.assertFalse(self.outbox.approve(item, 'Synthetic follow-up'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute('UPDATE followup_outbox SET body=? WHERE id=?', ('Changed', item))
        self.assertTrue(self.outbox.claim_once(item))
        self.assertFalse(self.outbox.claim_once(item))
        self.store.close()
        self.store = Store(self.path)
        self.outbox = FollowupOutbox(self.store)
        self.assertEqual(self.store.db.execute('SELECT status FROM followup_outbox WHERE id=?', (item,)).fetchone()[0], 'unknown')
        self.assertFalse(self.outbox.claim_once(item))
        with self.assertRaises(OperationBlocked):
            guarded_send('chat', 'Synthetic follow-up')

    def test_new_inbound_blocks_approved_attempt(self):
        item = self.outbox.stage('chat', 'out')
        self.assertTrue(self.outbox.approve(item, 'Synthetic follow-up'))
        updated = Chat('chat', 'synthetic', self.chat.messages + (Message('new', 'in', 'Thanks', '2026-11-29T12:12:00Z'),), listing_id='listing')
        self.store.ingest([updated])
        self.assertFalse(self.outbox.claim_once(item))
        with self.assertRaises(OperationBlocked):
            self.outbox.stage('chat', 'out')
