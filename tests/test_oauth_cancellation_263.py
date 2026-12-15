"""Regression coverage for cancellable desktop OAuth without Google/Qt wheels."""
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ytcomment.api import OAuthCancelled, run_cancellable_oauth


class _Flow:
    def __init__(self):
        self.ready = threading.Event()
        self.credentials = object()
        self.redirect_uri = None
        self.response = None
    def authorization_url(self, **kwargs):
        assert kwargs['access_type'] == 'offline'
        assert self.redirect_uri.startswith('http://127.0.0.1:')
        self.ready.set()
        return ('https://accounts.google.com/o/oauth2/v2/auth?test=true', 'state-expected')
    def fetch_token(self, authorization_response):
        self.response = authorization_response


class OAuthCancellationTests(unittest.TestCase):
    def _start(self, flow, cancel, duration=5):
        result = {}
        def work():
            try:
                result['credentials'] = run_cancellable_oauth(
                    flow, cancel_event=cancel, timeout_seconds=duration, open_browser=False)
            except Exception as exc:
                result['error'] = exc
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self.assertTrue(flow.ready.wait(3), f'OAuth listener did not start: {result.get("error")!r}')
        return thread, result

    def test_browser_closed_no_callback_cancel_releases_worker_quickly(self):
        flow, cancel = _Flow(), threading.Event()
        thread, result = self._start(flow, cancel)
        t0 = time.monotonic()
        cancel.set()
        thread.join(2.0)
        self.assertFalse(thread.is_alive(), 'Cancel must not wait for the 180 s OAuth timeout')
        self.assertLess(time.monotonic()-t0, 1.5)
        self.assertIsInstance(result.get('error'), OAuthCancelled)
        self.assertIsNone(flow.response)

    def test_cancel_before_browser_open(self):
        with self.assertRaises(OAuthCancelled):
            run_cancellable_oauth(_Flow(), _set_event(), open_browser=False)

    def test_valid_google_callback_exchanges_token(self):
        flow, cancel = _Flow(), threading.Event()
        thread, result = self._start(flow, cancel)
        with urlopen(flow.redirect_uri+'?state=state-expected&code=test-code', timeout=3) as response:
            self.assertEqual(response.status, 200)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertNotIn('error', result)
        self.assertIs(result.get('credentials'),flow.credentials)
        self.assertTrue(flow.response.startswith('https://127.0.0.1:'))
        self.assertIn('code=test-code',flow.response)

    def test_wrong_state_does_not_exchange_token(self):
        flow, cancel = _Flow(), threading.Event()
        thread, result = self._start(flow, cancel)
        with self.assertRaises(HTTPError) as ctx:
            urlopen(flow.redirect_uri+'?state=incorrect&code=fake', timeout=3)
        self.assertEqual(ctx.exception.code, 400)
        cancel.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(flow.response)
        self.assertIsInstance(result.get('error'), OAuthCancelled)

    def test_google_access_denied_is_cancellation(self):
        flow, cancel = _Flow(), threading.Event()
        thread, result = self._start(flow,cancel)
        with urlopen(flow.redirect_uri+'?state=state-expected&error=access_denied',timeout=3) as response:
            self.assertEqual(response.status, 200)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result.get('error'), OAuthCancelled)
        self.assertIsNone(flow.response)

    def test_no_callback_timeout_is_finite(self):
        flow, cancel = _Flow(), threading.Event()
        thread,result = self._start(flow,cancel,duration=0.2)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result.get('error'),ValueError)
        self.assertIn('истекло',str(result['error']))

    def test_gui_cancel_and_close_are_connected(self):
        source=__import__('ui_source').sources()
        self.assertIn('self.cancel_oauth_btn.clicked.connect(self.request_stop)',source)
        self.assertIn('cancel_event=stop',source)
        self.assertIn('self.closing_requested = True',source)
        self.assertIn('self.request_stop()',source)
        self.assertIn("message.startswith('OAuthCancelled:')",source)


def _set_event():
    event=threading.Event()
    event.set()
    return event

if __name__=='__main__':unittest.main()
