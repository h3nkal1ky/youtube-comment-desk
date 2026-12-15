"""Core/UI isolation and immediate non-automatic recovery contract."""
from helpers import *
from ytcomment.storage import State
from ytcomment.engine import Engine
from ytcomment.models import Job
from ytcomment.workflow import CommentWorkflow
from ytcomment.api import ApiTransportError


class Workflow250(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.flow = CommentWorkflow(self.files, self.state)
        self.flow.replace_plan([Job(A, 'Message A'), Job(B, 'Message B')])
        self.state.record(CHANNEL, A, 'sent', 'ID_A')
        self.state.record(CHANNEL, B, 'sent', 'ID_B')
        self.engine = Engine(self.state, self.api, delay=0)
        self.flow.engine = self.engine
        self.engine.connect()

    def test_preflight_immediately_rechecks_missing_comment(self):
        batch = self.engine.preflight([Job(A, 'Do not duplicate')])
        self.assertFalse(batch.ready)
        looked_up = [x for x in self.api.calls if x[0] == 'comment_by_id' and x[1] == 'ID_A']
        self.assertEqual(len(looked_up), 2)
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 2)
        self.assertEqual(self.api.sent, [])

    def test_preflight_missing_then_found_stays_blocked(self):
        responses = [None, {'id': 'ID_A', 'snippet': {'authorChannelId': {'value': CHANNEL}}}]
        self.api.comment_by_id = lambda cid: responses.pop(0)
        batch = self.engine.preflight([Job(A, 'Do not duplicate')])
        self.assertFalse(batch.ready)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'found')
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 0)

    def test_preflight_missing_then_error_is_not_confirmation(self):
        responses = [None, ApiTransportError('temporary')]
        def check(cid):
            result = responses.pop(0)
            if isinstance(result, Exception): raise result
            return result
        self.api.comment_by_id = check
        batch = self.engine.preflight([Job(A, 'Do not duplicate')])
        self.assertFalse(batch.ready)
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 0)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'error')

    def test_one_scan_with_three_not_founds_allows_one_manual_retry(self):
        stats = self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual(stats['unconfirmed'], 2)
        candidates = self.flow.retry_candidates()
        self.assertEqual(len(candidates), 2)
        self.assertEqual(self.api.sent, [])
        selected = [(r['channel_id'], r['video_id'], r['comment_id']) for r in candidates]
        self.assertEqual(self.flow.approve_retries(selected), 2)
        self.assertEqual(len(self.state.archived_records), 2)
        self.assertIsNone(self.state.get(CHANNEL, A))
        self.assertEqual(self.api.sent, [])
        # Posting still requires a NEW preflight and separate UI confirmation.
        self.assertIsNone(self.flow.batch)
        # A new comment would not be automatically posted after approval.
        self.assertEqual(self.engine.preflight([Job(A, 'Again')]).items[0].status, 'recovery_hold')
        self.assertEqual(self.api.sent, [])

    def test_only_one_not_found_does_not_allow_retry(self):
        self.engine.verify_history(attempts=1, retry_delay=0)
        self.assertEqual(self.flow.retry_candidates(), [])
        self.assertEqual(self.state.get(CHANNEL, A)['missing_confirmations'], 1)

    def test_mixed_api_errors_never_authorize_repeat(self):
        def mixed_lookup(cid):
            self.api.calls.append(('comment_by_id', cid))
            if len([x for x in self.api.calls if x[0] == 'comment_by_id']) % 3 == 2:
                raise ApiTransportError('temporary')
            return None
        self.api.comment_by_id = mixed_lookup
        self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual(self.flow.retry_candidates(), [])

    def test_retry_candidates_only_current_plan(self):
        self.flow.replace_plan([Job(A, 'Message A')])
        self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual([r['video_id'] for r in self.flow.retry_candidates()], [A])

    def test_new_saved_id_is_not_permanently_blocked_by_prior_retry(self):
        self.engine.verify_history(attempts=3, retry_delay=0)
        self.flow.approve_retries([(CHANNEL, A, 'ID_A')])
        self.state.record(CHANNEL, A, 'sent', 'ID_NEW')
        self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertCountEqual([r['video_id'] for r in self.flow.retry_candidates()], [B, A])

    def test_status_found_prevents_retry(self):
        self.api.saved_comments['ID_A'] = {'id':'ID_A','snippet':{'authorChannelId':{'value':CHANNEL}}}
        self.engine.verify_history(attempts=3, retry_delay=0)
        self.assertEqual([r['video_id'] for r in self.flow.retry_candidates()], [B])

    def test_no_qt_import_in_workflow_module(self):
        import ytcomment.workflow as workflow
        self.assertNotIn('PySide6', workflow.__dict__)
