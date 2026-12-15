"""Regression tests for mass verification and bulk user-confirmed removals."""
from helpers import *
from ytcomment.api import ApiTransportError, ApiError
from ytcomment.engine import Engine
from ytcomment.storage import State


class MultiCheckTests(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.engine = Engine(self.state, self.api, delay=0)
        self.state.record(CHANNEL, A, 'sent', 'ID_A')

    def test_three_missing_responses_do_not_authorize_repost(self):
        stats = self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual(stats['unconfirmed'], 1)
        self.assertEqual(self.engine.history_diagnostics['attempts'], 3)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'missing')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'unknown')
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 2)
        self.assertFalse(self.engine.preflight([Job(A, 'New comment')]).ready)
        self.assertFalse(self.api.sent)

    def test_missing_followed_by_found_resolves_as_found(self):
        samples = [None, {'id': 'ID_A', 'snippet': {'authorChannelId': {'value': CHANNEL}}}]
        def lookup(cid):
            self.api.calls.append(('comment_by_id', cid))
            return samples.pop(0)
        self.api.comment_by_id = lookup
        stats = self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual(stats['found'], 1)
        self.assertEqual(self.engine.history_diagnostics['attempts'], 2)
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'found')

    def test_error_mixed_with_missing_is_inconclusive(self):
        samples = [None, ApiTransportError('Timeout'), None]
        def lookup(cid):
            self.api.calls.append(('comment_by_id', cid))
            r = samples.pop(0)
            if isinstance(r, Exception): raise r
            return r
        self.api.comment_by_id = lookup
        stats = self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual(stats['error'], 1)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'error')
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 0)
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')
        self.assertFalse(self.api.sent)

    def test_three_403_errors_do_not_clear_history(self):
        self.api.saved_comments['ID_A'] = ApiError(403, 'forbidden')
        stats = self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual(stats['error'], 1)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_code'], 'forbidden')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')

    def test_bulk_confirm_removal_archives_all_atomically(self):
        self.state.record(CHANNEL, B, 'sent', 'ID_B')
        entries = [(CHANNEL, A, 'ID_A'), (CHANNEL, B, 'ID_B')]
        records = self.state.confirm_manual_deletions(entries)
        self.assertEqual(len(records), 2)
        self.assertEqual(len(self.state.archived_records), 2)
        self.assertIsNone(self.state.get(CHANNEL, A))
        self.assertIsNone(self.state.get(CHANNEL, B))
        # Future posting still needs a new preflight + separate user approval.
        batch = self.engine.preflight([Job(A, 'Different comment')])
        self.assertEqual(batch.items[0].status, 'ready')
        self.assertEqual(self.api.sent, [])
        self.assertEqual(len(State(self.files).archived_records), 2)

    def test_bulk_rejects_stale_input_without_changes(self):
        self.state.record(CHANNEL, B, 'sent', 'ID_B')
        before = self.state.data.copy()
        with self.assertRaises(ValueError):
            self.state.confirm_manual_deletions([(CHANNEL, A, 'ID_A'), (CHANNEL, B, 'WRONG')])
        self.assertEqual(len(self.state.records), 2)
        self.assertEqual(len(self.state.archived_records), 0)

    def test_bulk_cannot_be_given_duplicate_entries(self):
        with self.assertRaises(ValueError):
            self.state.confirm_manual_deletions([(CHANNEL, A, 'ID_A'), (CHANNEL, A, 'ID_A')])
        self.assertIsNotNone(self.state.get(CHANNEL, A))


from ytcomment.models import Job
