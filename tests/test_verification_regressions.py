"""Regression coverage for comments.list responses that omit videoId."""
from helpers import *
from ytcomment.api import ApiError
from ytcomment.engine import Engine, history_status
from ytcomment.storage import State


class VerificationRegressionTests(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.engine = Engine(self.state, self.api, delay=0)
        self.cid = 'UgT.REAL_COMMENT_123'
        self.state.record(CHANNEL, A, 'sent', self.cid)

    def test_google_comment_resource_without_video_id_is_confirmed(self):
        # Real comments.list resource schema does not list snippet.videoId.
        self.api.saved_comments[self.cid] = {
            'kind': 'youtube#comment', 'id': self.cid,
            'snippet': {'authorChannelId': {'value': CHANNEL},
                        'textOriginal': 'Nice video!', 'publishedAt': '2026-11-22T10:00:00Z'}
        }
        summary = self.engine.verify_history()
        self.assertEqual(summary, {'checked': 1, 'found': 1, 'unconfirmed': 0, 'error': 0})
        row = self.state.get(CHANNEL, A)
        self.assertEqual(row['status'], 'sent')
        self.assertEqual(row['code'], 'commentVerified')
        self.assertEqual(row['last_check_status'], 'found')
        self.assertEqual(history_status(row), 'existing')
        self.assertEqual(row['comment_id'], self.cid)

    def test_api_403_is_visible_as_error_and_does_not_erase_publication(self):
        self.api.saved_comments[self.cid] = ApiError(403, 'forbidden')
        result = self.engine.verify_history()
        self.assertEqual(result['error'], 1)
        row = self.state.get(CHANNEL, A)
        self.assertEqual(row['last_check_status'], 'error')
        self.assertEqual(row['last_check_code'], 'forbidden')
        self.assertEqual(row['status'], 'sent')
        self.assertEqual(row['comment_id'], self.cid)

    def test_missing_author_remains_unverified(self):
        self.api.saved_comments[self.cid] = {'id': self.cid, 'snippet': {'textDisplay': 'Nice video!'}}
        self.assertEqual(self.engine.verify_history()['error'], 1)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_code'], 'commentDetailMissing')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')

    def test_optional_mismatching_video_id_still_blocks(self):
        self.api.saved_comments[self.cid] = {'id': self.cid, 'snippet': {
            'videoId': B, 'authorChannelId': {'value': CHANNEL}}}
        self.assertEqual(self.engine.verify_history()['unconfirmed'], 1)
        row = self.state.get(CHANNEL, A)
        self.assertEqual(row['status'], 'unknown')
        self.assertEqual(row['last_check_status'], 'error')
        self.assertEqual(row['comment_id'], self.cid)

    def test_check_information_survives_state_reload(self):
        self.api.saved_comments[self.cid] = ApiError(403, 'forbidden')
        self.engine.verify_history()
        reloaded = State(self.files).get(CHANNEL, A)
        self.assertEqual(reloaded['last_check_code'], 'forbidden')
        self.assertEqual(reloaded['last_check_status'], 'error')

    def test_after_error_a_successful_lookup_restores_confirmed_status(self):
        self.api.saved_comments[self.cid] = ApiError(403, 'forbidden')
        self.engine.verify_history()
        self.api.saved_comments[self.cid] = {'id': self.cid, 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        self.assertEqual(self.engine.verify_history()['found'], 1)
        row = self.state.get(CHANNEL, A)
        self.assertEqual(row['last_check_status'], 'found')
        self.assertEqual(row['status'], 'sent')

    def test_verification_does_not_trigger_publication(self):
        self.api.saved_comments[self.cid] = {'id': self.cid, 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        self.engine.verify_history()
        self.assertEqual(self.api.sent, [])
        self.assertEqual([x[0] for x in self.api.calls].count('insert'), 0)

if __name__ == '__main__':
    import unittest
    unittest.main()
