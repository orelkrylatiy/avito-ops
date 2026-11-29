import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from avito_worker.cli import execute, parser


class ListWatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_poll_then_sleep_keeps_lock_and_closes_on_cancel(self):
        args = parser().parse_args(['--db', '/unused/test.db', 'list-watch', '--cdp', 'http://127.0.0.1:9222', '--expected-account-name', 'synthetic', '--adaptive'])
        store = MagicMock()
        store.observe_channels.return_value = {'visible_rows': 1, 'newly_observed_channels': 0, 'unread_activity_signals': 1}
        reader = MagicMock()
        reader.read_rows = AsyncMock(return_value=[SimpleNamespace(incoming_unread=True)])
        with (patch('avito_worker.cli.Store', return_value=store),
              patch('avito_worker.cli.ConversationListReader', return_value=reader),
              patch('avito_worker.cli.verify_configured_chrome_profile') as verify,
              patch('avito_worker.cli.asyncio.sleep', new=AsyncMock(side_effect=asyncio.CancelledError)) as sleep):
            with self.assertRaises(asyncio.CancelledError):
                await execute(args)
        verify.assert_called_once()
        store.observe_channels.assert_called_once()
        store.close.assert_called_once()
        self.assertGreater(sleep.await_args.args[0], 0)
        self.assertLessEqual(sleep.await_args.args[0], 60)

    async def test_short_interval_fails_before_reading(self):
        args = parser().parse_args(['list-watch', '--cdp', 'http://127.0.0.1:9222', '--interval', '5'])
        store = MagicMock()
        with patch('avito_worker.cli.Store', return_value=store):
            with self.assertRaisesRegex(ValueError, '>=60'):
                await execute(args)
        store.close.assert_called_once()
