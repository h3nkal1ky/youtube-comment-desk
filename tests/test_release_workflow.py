"""Controlled recovery, no silent republishing, and direct TXT link export."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from helpers import *
from ytcomment.storage import State
from ytcomment.engine import Engine
from ytcomment.models import Job

class RecoveryTests(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.state.record(CHANNEL, A, 'sent', 'CID_A')
        self.engine = Engine(self.state, self.api, delay=0)
        self.entry = (CHANNEL, A, 'CID_A')

    def _missing_once(self):
        self.state.note_verification(CHANNEL, A, 'missing', 'commentNotFound')

    def _mature(self):
        row = self.state.get(CHANNEL, A)
        row['missing_since_at_utc'] = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()

    def test_one_missing_check_cannot_authorize_retry(self):
        self._missing_once()
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 1)
        with self.assertRaises(ValueError):
            self.state.authorize_limited_retries([self.entry])
        self.assertIsNotNone(self.state.get(CHANNEL, A))
        self.assertEqual(self.api.sent, [])

    def test_repeated_checks_in_one_minute_allow_explicit_retry(self):
        self._missing_once()
        self._missing_once()
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 2)

    def test_different_monitoring_cycles_release_only_after_user_action(self):
        self._missing_once()
        self._mature()
        self._missing_once()
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 2)
        self.assertEqual(self.state.authorize_limited_retries([self.entry]), 1)
        self.assertIsNone(self.state.get(CHANNEL, A))
        self.assertEqual(self.state.archived_records[0]['archive_reason'], 'user_authorized_retry')
        self.assertEqual(self.api.sent, [])
        self.assertEqual(State(self.files).archived_records[0]['comment_id'], 'CID_A')
        self.assertEqual(self.engine.preflight([Job(A, 'Second post')]).items[0].status, 'recovery_hold')
        self.assertEqual(self.api.sent, [])  # preflight must never send

    def test_new_saved_id_can_be_recovered_in_another_batch_after_restart(self):
        self._missing_once()
        self._mature()
        self._missing_once()
        self.assertEqual(self.state.authorize_limited_retries([self.entry]), 1)
        self.state.record(CHANNEL, A, 'sent', 'CID_A_2')
        # A subsequent, separately confirmed send generated a distinct ID.
        self.state.note_verification(CHANNEL, A, 'missing', 'commentNotFound')
        self.state.note_verification(CHANNEL, A, 'missing', 'commentNotFound')
        reloaded = State(self.files)
        self.assertEqual(reloaded.authorize_limited_retries([(CHANNEL, A, 'CID_A_2')]), 1)
        self.assertIsNone(reloaded.get(CHANNEL, A))
        self.assertEqual([r['comment_id'] for r in reloaded.archived_records], ['CID_A', 'CID_A_2'])
        # An interrupted run with no new active ID must remain blocked.
        self.assertEqual(Engine(State(self.files), self.api, delay=0).preflight([Job(A, 'Cannot assume fresh')]).items[0].status, 'recovery_hold')

    def test_same_archived_id_cannot_be_authorized_twice(self):
        self._missing_once()
        self._missing_once()
        self.state.authorize_limited_retries([self.entry])
        # Fail-closed even if a stale backup/import reintroduces the same ID.
        self.state.record(CHANNEL, A, 'sent', 'CID_A')
        self._missing_once()
        self._missing_once()
        with self.assertRaisesRegex(ValueError, 'Этот ID комментария'):
            self.state.authorize_limited_retries([self.entry])
        self.assertEqual(len(self.state.archived_records), 1)
        self.assertEqual(self.state.get(CHANNEL, A)['comment_id'], 'CID_A')

    def test_network_error_resets_consecutive_missing(self):
        self._missing_once()
        self._mature()
        self.state.note_verification(CHANNEL, A, 'error', 'networkError')
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 0)
        self._missing_once()
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 1)

    def test_found_resets_consecutive_missing(self):
        self._missing_once()
        self.state.note_verification(CHANNEL, A, 'found', 'commentVerified')
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 0)

    def test_stale_entries_do_not_modify_history(self):
        self._missing_once()
        self._mature()
        self._missing_once()
        with self.assertRaises(ValueError):
            self.state.authorize_limited_retries([(CHANNEL,A,'WRONG')])
        self.assertEqual(self.state.archived_records, [])

    def test_api_not_found_cannot_trigger_spontaneous_repost(self):
        self.engine.verify_history(attempts=3,retry_delay=0)
        self.assertEqual(self.api.sent, [])
        self.assertFalse(self.engine.preflight([Job(A, 'New')]).ready)

    def test_second_check_does_not_wait_ten_minutes(self):
        self._missing_once()
        self._missing_once()
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 2)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'missing')
