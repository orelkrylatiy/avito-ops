import asyncio
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from avito_worker.listing_config import Listing
from avito_worker.core import run_once
from avito_worker.models import Chat, Message
from avito_worker.store import Store
from avito_worker.followup import prepare_due_draft


class FollowupStoreTests(unittest.TestCase):
    def test_recent_unanswered_inbounds_force_recheck_even_when_inbox_row_is_unchanged(self):
        now = datetime.now(UTC)
        listing = Listing('1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow')
        fresh = Chat('fresh', 'client', (
            Message('fresh-in', 'in', 'Question', (now + timedelta(seconds=2)).isoformat()),
        ), listing_id='1')
        stale = Chat('stale', 'client', (
            Message('stale-in', 'in', 'Old question', (now - timedelta(hours=7)).isoformat()),
        ), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            try:
                store.ingest([], bootstrap=True)
                store.ingest([fresh, stale])
                candidates = store.unanswered_inbound_candidates(
                    now=now + timedelta(seconds=3), listings={'1': listing},
                )
                self.assertEqual(
                    [(row['chat_id'], row['source_message_id']) for row in candidates],
                    [('fresh', 'fresh-in')],
                )
                store.reserve_autonomous_send(
                    chat_id='fresh', source_message_id='fresh-in', kind='reply',
                    body='Generated draft',
                )
                candidates = store.unanswered_inbound_candidates(
                    now=now + timedelta(seconds=3), listings={'1': listing},
                )
                self.assertEqual([row['chat_id'] for row in candidates], ['fresh'])
                store.db.execute(
                    "UPDATE autonomous_outbox SET status='cancelled' WHERE chat_id='fresh'"
                )
                self.assertEqual(
                    store.unanswered_inbound_candidates(
                        now=now + timedelta(seconds=3), listings={'1': listing},
                    ),
                    [],
                )
            finally:
                store.close()

    def test_ingest_cancels_stale_reply_and_followup_outboxes_after_plan_cancel(self):
        listing = Listing(
            '1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow',
            follow_up_enabled=True, follow_up_delay_minutes=10,
        )
        first = Chat('chat', 'client', (
            Message('in1', 'in', 'Question', '2026-11-29T12:00:00+00:00'),
            Message('out1', 'out', 'Answer', '2026-11-29T12:03:00+00:00'),
        ), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([first], bootstrap=True)
            store.plan_followup(
                chat_id='chat', listing=listing, outbound_message_id='out1',
                history_complete=True, latest_message_id='out1', eligible=True,
            )
            store.reserve_autonomous_send(
                chat_id='chat', source_message_id='out1', kind='followup',
                body='Worker follow-up draft',
            )
            store.reserve_autonomous_send(
                chat_id='chat', source_message_id='in1', kind='reply',
                body='Worker reply draft',
            )
            self.assertTrue(store.finish_followup_plan('chat', 'out1'))
            later = Chat('chat', 'client', first.messages + (
                Message('in2', 'in', 'A later question', '2026-11-29T12:05:00+00:00'),
            ), listing_id='1')
            store.ingest([later])
            self.assertEqual(store.autonomous_send_item(
                chat_id='chat', source_message_id='out1', kind='followup',
            )['status'], 'cancelled')
            self.assertEqual(store.autonomous_send_item(
                chat_id='chat', source_message_id='in1', kind='reply',
            )['status'], 'cancelled')
            store.close()

    def test_only_cancels_worker_draft_when_its_source_is_stale(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            chat = Chat('chat', 'client', (
                Message('old-in', 'in', 'Older message', '2026-11-29T12:00:00+00:00'),
                Message('new-in', 'in', 'Latest message', '2026-11-29T12:03:00+00:00'),
            ), listing_id='1')
            store.ingest([chat], bootstrap=True)
            item = store.reserve_autonomous_send(
                chat_id='chat', source_message_id='old-in', kind='reply',
                body='Worker-owned stale draft',
            )
            self.assertTrue(store.cancel_stale_autonomous_composer_draft(
                chat_id='chat', latest_source_message_id='new-in',
                body='Worker-owned stale draft',
            ))
            self.assertEqual(store.autonomous_send_item(
                chat_id='chat', source_message_id='old-in', kind='reply',
            )['status'], 'cancelled')
            self.assertFalse(store.cancel_stale_autonomous_composer_draft(
                chat_id='chat', latest_source_message_id='new-in', body='Owner draft',
            ))
            store.close()

    def test_worker_cycle_plans_after_new_outbound_and_cancels_on_inbound(self):
        sent_at = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=2)
        bootstrap_in = sent_at - timedelta(minutes=30)
        listing = Listing(
            '1', 'Slovak', 'sk', 'ilya', True, 'Europe/Moscow',
            follow_up_enabled=True, follow_up_delay_minutes=1440,
            quiet_hours_enabled=False,
        )
        baseline = Chat('chat', 'student', (
            Message('in1', 'in', 'Dobrý deň, mám záujem.', bootstrap_in.isoformat()),
        ), listing_id='1')
        replied = Chat('chat', 'student', baseline.messages + (
            Message('out1', 'out', 'Môžeme pokračovať v slovenčine.', sent_at.isoformat()),
        ), listing_id='1')

        class Reader:
            def __init__(self, chat):
                self.chat = chat

            async def read_chats(self):
                return [self.chat]

        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            asyncio.run(run_once(Reader(baseline), store, bootstrap=True, listings={'1': listing}))
            created = asyncio.run(run_once(Reader(replied), store, listings={'1': listing}))
            self.assertEqual(created['followup_plans_created'], 1)
            due = datetime.fromisoformat(
                store.db.execute('SELECT scheduled_at_utc FROM followup_plans').fetchone()[0]
            )
            self.assertEqual(due, sent_at + timedelta(minutes=1440))
            repeated = asyncio.run(run_once(Reader(replied), store, listings={'1': listing}))
            self.assertEqual(repeated['followup_plans_created'], 0)
            ignored = Chat('chat', 'student', replied.messages + (
                Message('in2', 'in', 'Ďakujem, ozvem sa neskôr.',
                        (sent_at + timedelta(minutes=5)).isoformat()),
            ), listing_id='1')
            asyncio.run(run_once(Reader(ignored), store, listings={'1': listing}))
            self.assertEqual(store.followup_plans()[0]['status'], 'cancelled')
            store.close()

    def test_worker_cycle_plans_followup_when_seller_initiated_and_buyer_never_replied(self):
        sent_at = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=2)
        listing = Listing(
            '1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow',
            follow_up_enabled=True, follow_up_delay_minutes=1440,
            quiet_hours_enabled=False,
        )
        empty = Chat('chat', 'client', (), listing_id='1')
        first_outbound = Chat('chat', 'client', (
            Message('out1', 'out', 'Synthetic first outreach.', sent_at.isoformat()),
        ), listing_id='1')

        class Reader:
            def __init__(self, chat):
                self.chat = chat

            async def read_chats(self):
                return [self.chat]

        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            try:
                asyncio.run(run_once(Reader(empty), store, bootstrap=True, listings={'1': listing}))
                created = asyncio.run(run_once(Reader(first_outbound), store, listings={'1': listing}))
                self.assertEqual(created['followup_plans_created'], 1)
                row = store.db.execute(
                    'SELECT scheduled_at_utc,status FROM followup_plans'
                ).fetchone()
                self.assertEqual(row[1], 'pending')
                self.assertEqual(
                    datetime.fromisoformat(row[0]),
                    sent_at + timedelta(minutes=1440),
                )
            finally:
                store.close()

    def test_price_answer_gets_one_followup_after_ten_minutes(self):
        from avito_worker.listing_config import Offer

        listing = Listing(
            '1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow',
            follow_up_enabled=True, follow_up_delay_minutes=1440,
            quiet_hours_enabled=False, offer=Offer(price_rub=1200, price_unit='занятие'),
        )
        asked_at = '2026-11-29T12:00:00+00:00'
        answered_at = '2026-11-29T12:02:00+00:00'
        question = Chat('chat', 'student', (
            Message('in-price', 'in', 'Сколько стоит занятие?', asked_at),
        ), listing_id='1')
        answer = Chat('chat', 'student', question.messages + (
            Message('out-price', 'out', 'Стоимость занятия — 1200 ₽.', answered_at),
        ), listing_id='1')

        class Reader:
            def __init__(self, chat):
                self.chat = chat

            async def read_chats(self):
                return [self.chat]

        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            asyncio.run(run_once(Reader(question), store, bootstrap=True, listings={'1': listing}))
            result = asyncio.run(run_once(Reader(answer), store, listings={'1': listing}))
            self.assertEqual(result['followup_plans_created'], 1)
            due = store.db.execute('SELECT scheduled_at_utc FROM followup_plans').fetchone()[0]
            self.assertEqual(due, '2026-11-29T12:12:00+00:00')
            store.close()

    def test_worker_cycle_never_plans_after_slovak_refusal_or_opt_out(self):
        from avito_worker.sales_engine import SalesEngine, SalesRuntimeContext

        listing = Listing('1', 'Slovak', 'sk', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True)
        for inbound, reason in (
            ('Prosím, nepíšte mi.', 'client_opted_out'),
            ('Ďakujem, nemám záujem.', 'client_refused'),
        ):
            with self.subTest(inbound=inbound):
                plan = SalesEngine().plan_followup(
                    listing,
                    SalesRuntimeContext(),
                    [('user', inbound), ('assistant', 'Rozumiem.')],
                )
                self.assertFalse(plan.allowed)
                self.assertEqual(plan.block_reason, reason)

    def test_due_candidates_after_restart_require_current_listing_and_fresh_check(self):
        from dataclasses import replace
        listing = Listing('1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True, follow_up_delay_minutes=10)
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
        listing = Listing('1', 'Slovak', 'ru', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True, follow_up_delay_minutes=10)
        first = Chat('chat', 'client', (Message('in1', 'in', 'Hello', '2026-11-29T12:00:00+00:00'), Message('out1', 'out', 'Hi', '2026-11-29T12:03:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.db'
            store = Store(path)
            store.ingest([first], bootstrap=True)
            args = dict(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True)
            self.assertTrue(store.plan_followup(**args))
            store.reserve_autonomous_send(
                chat_id='chat', source_message_id='out1', kind='followup', body='Привет, попробуем занятие?'
            )
            store.close()
            store = Store(path)
            self.assertFalse(store.plan_followup(**args))
            latest = Chat('chat', 'client', first.messages + (Message('out2', 'out', 'Additional detail', '2026-11-29T12:04:00+00:00'),), listing_id='1')
            store.ingest([latest])
            self.assertEqual(store.db.execute("SELECT status FROM followup_plans WHERE outbound_message_id='out1'").fetchone()[0], 'cancelled')
            self.assertEqual(store.db.execute("SELECT status FROM autonomous_outbox WHERE source_message_id='out1' AND kind='followup'").fetchone()[0], 'cancelled')
            self.assertTrue(store.plan_followup(**(args | {'outbound_message_id': 'out2', 'latest_message_id': 'out2'})))
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM followup_plans WHERE status='pending'").fetchone()[0], 1)
            store.close()

    def test_sent_followup_blocks_another_followup_for_the_same_chat(self):
        listing = Listing('1', 'Slovak', 'sk', 'ilya', True, 'Europe/Moscow', follow_up_enabled=True)
        first = Chat('chat', 'client', (
            Message('in1', 'in', 'Dobrý deň', '2026-11-29T12:00:00+00:00'),
            Message('out1', 'out', 'Môžeme skúsiť hodinu?', '2026-11-29T12:03:00+00:00'),
        ), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([first], bootstrap=True)
            self.assertTrue(store.plan_followup(
                chat_id='chat', listing=listing, outbound_message_id='out1',
                history_complete=True, latest_message_id='out1', eligible=True,
            ))
            item = store.reserve_autonomous_send(
                chat_id='chat', source_message_id='out1', kind='followup',
                body='Kedy vám vyhovuje skúšobná hodina?',
            )
            self.assertTrue(store.begin_autonomous_send(int(item['id'])))
            self.assertTrue(store.finish_autonomous_send(
                int(item['id']), confirmed=True, sent_message_id='followup-1',
            ))
            later = Chat('chat', 'client', first.messages + (
                Message('in2', 'in', 'Večer.', '2026-11-29T12:20:00+00:00'),
                Message('out2', 'out', 'Ďakujem.', '2026-11-29T12:22:00+00:00'),
            ), listing_id='1')
            store.ingest([later])
            self.assertFalse(store.plan_followup(
                chat_id='chat', listing=listing, outbound_message_id='out2',
                history_complete=True, latest_message_id='out2', eligible=True,
            ))
            store.close()

    def test_listing_quiet_hours_are_applied_to_plan(self):
        from datetime import time
        listing = Listing('1', 'Slovak', 'sk', 'tutor', True, 'Asia/Almaty',
                          follow_up_enabled=True, quiet_hours_start=time(21),
                          quiet_hours_end=time(10), quiet_hours_timezone='Europe/Moscow',
                          follow_up_delay_minutes=10)
        chat = Chat('chat', 'client', (Message('in1', 'in', 'Hello', '2026-11-29T17:50:00+00:00'), Message('out1', 'out', 'Hi', '2026-11-29T17:55:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([chat], bootstrap=True)
            self.assertTrue(store.plan_followup(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True))
            self.assertEqual(store.db.execute('SELECT scheduled_at_utc FROM followup_plans').fetchone()[0], '2026-11-30T07:00:00+00:00')
            store.close()

    def test_due_draft_uses_persona_once(self):
        from humanizer_framework import MockProvider
        listing = Listing('1', 'Slovak', 'ru', 'tutor', True, 'Europe/Moscow', facts={'subject': 'Slovak'}, follow_up_enabled=True, follow_up_delay_minutes=10)
        chat = Chat('chat', 'client', (Message('in1', 'in', 'Dobrý deň', '2026-11-29T12:00:00+00:00'), Message('out1', 'out', 'Dobrý deň', '2026-11-29T12:03:00+00:00')), listing_id='1')
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([chat], bootstrap=True)
            store.plan_followup(chat_id='chat', listing=listing, outbound_message_id='out1', history_complete=True, latest_message_id='out1', eligible=True)
            provider = MockProvider('Хотела бы продолжить наш разговор.')
            args = dict(now=datetime(2026, 11, 29, 12, 13, tzinfo=UTC), history_complete=True, eligible=True)
            self.assertFalse(prepare_due_draft(store, listing, chat, provider, **(args | {'eligible': False})))
            self.assertTrue(prepare_due_draft(store, listing, chat, provider, **args))
            self.assertFalse(prepare_due_draft(store, listing, chat, provider, **args))
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM followup_drafts').fetchone()[0], 1)
            store.close()

    def test_deduplicates_after_restart_and_cancels_on_inbound(self):
        listing = Listing('1', 'Slovak', 'sk', 'tutor', True, 'Europe/Moscow', follow_up_enabled=True, follow_up_delay_minutes=10)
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

    def test_unknown_followup_rearms_only_after_complete_absent_thread(self):
        now = datetime.now(UTC).replace(microsecond=0)
        inbound = Message('in-price', 'in', 'Сколько стоит?', (now - timedelta(minutes=20)).isoformat())
        outbound = Message('out-price', 'out', '2000 ₽ за час.', (now - timedelta(minutes=18)).isoformat())
        baseline = Chat('chat', 'student', (inbound,), listing_id='1')
        replied = Chat('chat', 'student', (inbound, outbound), listing_id='1')
        live = Chat('chat', 'student', (inbound, outbound), listing_id='1', history_complete=True)
        listing = Listing(
            '1', 'Slovak', 'ru', 'tutor', True, 'Europe/Moscow',
            follow_up_enabled=True, follow_up_delay_minutes=10,
            quiet_hours_enabled=False,
        )
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'state.db')
            store.ingest([baseline], bootstrap=True)
            store.ingest([replied])
            self.assertTrue(store.plan_followup(
                chat_id='chat', listing=listing, outbound_message_id='out-price',
                history_complete=True, latest_message_id='out-price', eligible=True,
            ))
            item = store.reserve_autonomous_send(
                chat_id='chat', source_message_id='out-price', kind='followup',
                body='Кстати, можно бесплатно попробовать )',
            )
            self.assertTrue(store.begin_autonomous_send(int(item['id'])))
            self.assertTrue(store.finish_autonomous_send(int(item['id']), confirmed=False))
            store.finish_followup_plan('chat', 'out-price')
            store.db.execute(
                'UPDATE autonomous_outbox SET attempted_at_utc=? WHERE id=?',
                ((now - timedelta(minutes=3)).isoformat(), item['id']),
            )
            candidates = store.unknown_followup_candidates(now=now, listings={'1': listing})
            self.assertEqual([x['chat_id'] for x in candidates], ['chat'])
            self.assertEqual(
                store.reconcile_unknown_followup(live, now=now), 'rearmed_not_visible'
            )
            self.assertEqual(
                store.autonomous_send_item(
                    chat_id='chat', source_message_id='out-price', kind='followup',
                )['status'], 'pending',
            )
            self.assertEqual(store.followup_plans()[0]['status'], 'pending')
            self.assertIsNone(store.db.execute(
                'SELECT 1 FROM conversation_followup_attempts WHERE chat_id=?', ('chat',)
            ).fetchone())
            store.close()
