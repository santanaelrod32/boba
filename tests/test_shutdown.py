import asyncio
import os
import signal
import sys
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import monitor
import sports


class ExitRequested(BaseException):
    def __init__(self, status):
        self.status = status


def request_exit(status):
    raise ExitRequested(status)


class BrowserShutdownTests(unittest.TestCase):
    def test_close_persistent_context_uses_playwright_thread_and_clears_state(self):
        closed = []

        class Context:
            def close(self):
                closed.append("context")

        class Page:
            def is_closed(self):
                return True

        class Playwright:
            def stop(self):
                closed.append("playwright")

        state = {"page": Page(), "context": Context(), "playwright": Playwright(), "cdp_connected": False}
        with ThreadPoolExecutor(max_workers=1) as worker, \
             patch.object(sports, "_pw", state), patch.object(sports, "_pw_ex", worker):
            self.assertTrue(sports.close_browser(timeout=1))

        self.assertEqual(closed, ["context", "playwright"])
        self.assertEqual(state, {
            "page": None, "context": None, "playwright": None, "cdp_connected": False, "cdp_target_id": None,
        })

    def test_close_cdp_connection_closes_only_the_attached_page(self):
        closed = []

        class Context:
            def close(self):
                raise AssertionError("CDP cleanup must preserve unrelated Chrome tabs")

        class Page:
            context = Context()

            def is_closed(self):
                return False

            def close(self):
                closed.append("page")

        class Playwright:
            def stop(self):
                closed.append("playwright")

        state = {"page": Page(), "context": Context(), "playwright": Playwright(), "cdp_connected": True}
        with ThreadPoolExecutor(max_workers=1) as worker, \
             patch.object(sports, "_pw", state), patch.object(sports, "_pw_ex", worker):
            self.assertTrue(sports.close_browser(timeout=1))

        self.assertEqual(closed, ["page", "playwright"])
        self.assertEqual(state, {
            "page": None, "context": None, "playwright": None, "cdp_connected": False, "cdp_target_id": None,
        })

    def test_close_browser_times_out_behind_in_flight_work(self):
        started, release, closed = threading.Event(), threading.Event(), threading.Event()

        def block():
            started.set()
            release.wait()

        with ThreadPoolExecutor(max_workers=1) as worker, \
             patch.object(sports, "_pw_ex", worker), \
             patch.object(sports, "_close_browser_on_worker", closed.set):
            worker.submit(block)
            self.assertTrue(started.wait(1))
            try:
                self.assertFalse(sports.close_browser(timeout=0.01))
                self.assertFalse(closed.is_set())
            finally:
                release.set()
            worker.submit(lambda: None).result(timeout=1)

        self.assertTrue(closed.is_set())

    def test_busy_worker_closes_only_the_known_chrome_tab(self):
        future = Future()
        endpoint = "http://127.0.0.1:9222"
        response = MagicMock()
        response.__enter__.return_value.status = 200
        with (patch.object(sports, "CDP_ENDPOINT", endpoint),
              patch.object(sports, "_pw", {"cdp_target_id": "TARGET_42"}),
              patch.object(sports._pw_ex, "submit", return_value=future),
              patch.object(sports.urllib.request, "urlopen", return_value=response) as request):
            self.assertTrue(sports.close_browser(timeout=0))
        request.assert_called_once_with(f"{endpoint}/json/close/TARGET_42", timeout=0.2)


class InterruptShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_sigint_cancels_monitor_task(self):
        monitor._INTERRUPTED = False
        cleanup_called = asyncio.Event()

        async def blocked_command():
            await asyncio.Event().wait()

        async def cleanup():
            cleanup_called.set()

        task = asyncio.create_task(monitor._run_async(blocked_command()))
        await asyncio.sleep(0)
        try:
            with patch.object(monitor, "_shutdown_for_interrupt", new=cleanup):
                monitor._handle_sigint(signal.SIGINT, None)
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(cleanup_called.is_set())
            self.assertTrue(monitor._INTERRUPTED)
        finally:
            monitor._INTERRUPTED = False
            monitor._INTERRUPT_LOOP = monitor._INTERRUPT_TASK = None

    async def test_interrupt_disconnects_telegram_and_does_not_wait_for_workers(self):
        browser_started, release_browser, browser_closed = (
            threading.Event(), threading.Event(), threading.Event())
        shutdown_order = []

        def browser_operation():
            browser_started.set()
            release_browser.wait()

        class Client:
            disconnected = False

            async def disconnect(self):
                shutdown_order.append("telegram")
                self.disconnected = True

        class Executor:
            shutdown_args = None

            def shutdown(self, *, wait, cancel_futures):
                shutdown_order.append("executor")
                self.shutdown_args = wait, cancel_futures

        browser_worker = ThreadPoolExecutor(max_workers=1)
        browser_worker.submit(browser_operation)
        self.assertTrue(browser_started.wait(1))
        client, executor = Client(), Executor()
        close_browser = sports.close_browser

        def record_browser_close(timeout):
            shutdown_order.append("browser")
            return close_browser(timeout)

        with patch.object(monitor, "_INTERRUPT_CLIENT", client), \
             patch.object(monitor, "_INTERRUPT_EXECUTOR", executor), \
             patch.object(sports, "_pw_ex", browser_worker), \
             patch.object(sports, "close_browser", side_effect=record_browser_close), \
             patch.object(sports, "_close_browser_on_worker", browser_closed.set), \
             patch.object(monitor, "_exit_now", side_effect=request_exit):
            try:
                with self.assertRaises(ExitRequested) as raised:
                    await monitor._shutdown_for_interrupt()
                self.assertEqual(raised.exception.status, 130)
                self.assertTrue(client.disconnected)
                self.assertEqual(executor.shutdown_args, (False, True))
                self.assertEqual(shutdown_order, ["browser", "executor", "telegram"])
                self.assertFalse(browser_closed.is_set())
            finally:
                release_browser.set()
                browser_worker.submit(lambda: None).result(timeout=1)
                browser_worker.shutdown(wait=True)
        self.assertTrue(browser_closed.is_set())

    def test_sigint_without_running_loop_raises_for_global_handler(self):
        with patch.object(monitor, "_INTERRUPTED", False), \
             patch.object(monitor, "_INTERRUPT_LOOP", None), \
             patch.object(monitor, "_INTERRUPT_TASK", None):
            with self.assertRaises(KeyboardInterrupt):
                monitor._handle_sigint(signal.SIGINT, None)
            self.assertTrue(monitor._INTERRUPTED)


if __name__ == "__main__":
    unittest.main()
