import asyncio
import logging
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import monitor
from telethon.errors import AuthKeyNotFound


class FakeLog:
    def warning(self, *args):
        pass

    def info(self, *args):
        pass


class FakeClient:
    def __init__(self, *, connected):
        self.connected = connected
        self.disconnected = asyncio.get_running_loop().create_future()
        self.connect_outcomes = []
        self.catch_up_outcomes = []
        self.connect_calls = 0
        self.catch_up_calls = 0
        self.recovered = asyncio.Event()
        self._updates_error = None

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connect_calls += 1
        outcome = self.connect_outcomes.pop(0) if self.connect_outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == 'hang':
            await asyncio.Future()
        self.connected = True
        self.disconnected = asyncio.get_running_loop().create_future()

    async def catch_up(self):
        self.catch_up_calls += 1
        outcome = self.catch_up_outcomes.pop(0) if self.catch_up_outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == 'hang':
            await asyncio.Future()
        self.recovered.set()


class TelegramReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def _watch_until_recovered(self, client, *, lose_transport=False):
        online, wake = asyncio.Event(), asyncio.Event()
        delays = []

        async def pause(delay):
            delays.append(delay)
            wake.clear()
            await asyncio.sleep(0)

        task = asyncio.create_task(monitor._watch_telegram(client, FakeLog(), online, wake, pause=pause))
        if lose_transport:
            await asyncio.wait_for(online.wait(), timeout=1)
            client.connected = False
            client.disconnected.set_exception(ConnectionError('transport closed'))
        await asyncio.wait_for(client.recovered.wait(), timeout=1)
        await asyncio.wait_for(wake.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(online.is_set())
        return delays

    async def test_transport_loss_retries_and_wakes_poller_after_catchup(self):
        client = FakeClient(connected=True)
        client.connect_outcomes = [OSError('reconnect failed'), None]
        client.catch_up_outcomes = [TimeoutError('temporary catch-up failure'), None]

        delays = await self._watch_until_recovered(client, lose_transport=True)

        self.assertEqual(delays, [2, 4, 8])
        self.assertEqual(client.connect_calls, 2)
        self.assertEqual(client.catch_up_calls, 2)

    async def test_connect_and_catchup_are_bounded(self):
        client = FakeClient(connected=False)
        client.connect_outcomes = ['hang', None]
        client.catch_up_outcomes = ['hang', None]

        with patch.object(monitor, 'TELEGRAM_CONNECT_TIMEOUT', 0.01), \
                patch.object(monitor, 'TELEGRAM_CATCHUP_TIMEOUT', 0.01):
            delays = await self._watch_until_recovered(client)

        self.assertEqual(delays, [2, 4, 8])
        self.assertEqual(client.connect_calls, 2)
        self.assertEqual(client.catch_up_calls, 2)

    async def test_permanent_auth_error_is_not_retried_or_swallowed(self):
        client = FakeClient(connected=False)
        client.connect_outcomes = [AuthKeyNotFound()]

        with self.assertRaises(AuthKeyNotFound):
            await monitor._watch_telegram(
                client,
                FakeLog(),
                asyncio.Event(),
                asyncio.Event(),
                pause=asyncio.sleep,
            )

        self.assertEqual(client.connect_calls, 1)
        self.assertEqual(client.catch_up_calls, 0)

    async def test_permanent_update_error_is_not_swallowed(self):
        client = FakeClient(connected=True)
        online = asyncio.Event()
        task = asyncio.create_task(monitor._watch_telegram(client, FakeLog(), online, asyncio.Event()))
        await asyncio.wait_for(online.wait(), timeout=1)
        client._updates_error = AuthKeyNotFound()
        client.disconnected.set_result(None)

        with self.assertRaises(AuthKeyNotFound):
            await task

        self.assertFalse(online.is_set())


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    unittest.main()
