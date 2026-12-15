import unittest
from helpers import *
from ytcomment.api import ApiError, ApiTransportError, YouTubeAPI
from unittest.mock import Mock
from ytcomment.engine import Engine
from ytcomment.models import Job
from ytcomment.storage import State


def saved(cid, video=A, actor=CHANNEL):
    return {'id': cid, 'snippet': {'videoId': video, 'authorChannelId': {'value': actor},
                                  'textOriginal': 'Test comment'}}


class DirectHistoryTests(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.engine = Engine(self.state, self.api, delay=0)
        self.job = Job(A, 'Thanks for the video')

    def test_direct_lookup_calls_comments_endpoint_by_exact_id(self):
        service = Mock()
        adapter = YouTubeAPI(service, 'test')
        adapter._execute = lambda request: {'items': [saved('EXACT')]}
        self.assertEqual(adapter.comment_by_id('EXACT')['id'], 'EXACT')
        called = service.comments.return_value.list.call_args.kwargs
        self.assertEqual(called['id'], 'EXACT')
        self.assertEqual(called['part'], 'snippet')
        self.assertFalse(service.commentThreads.called)

    def test_fresh_video_is_ready_without_scanning_all_comments(self):
        batch = self.engine.preflight([self.job])
        self.assertEqual(batch.items[0].status, 'ready')
        self.assertEqual(batch.items[0].code, 'noLocalHistory')
        self.assertFalse([x for x in self.api.calls if x[0] in ('threads','replies','comment_by_id')])

    def test_successful_publish_saves_id_no_double_post(self):
        batch = self.engine.preflight([self.job])
        self.engine.publish(batch)
        self.assertEqual(len(self.api.sent), 1)
        record = self.state.get(CHANNEL, A)
        self.assertEqual(record['status'], 'sent')
        self.assertEqual(record['comment_id'], 'POSTED.' + A)
        self.api.saved_comments[record['comment_id']] = saved(record['comment_id'])
        again = self.engine.preflight([self.job])
        self.assertEqual(again.items[0].status, 'existing')
        self.assertFalse(again.ready)
        self.assertEqual(len(self.api.sent), 1)
        self.assertEqual([x for x in self.api.calls if x[0] == 'comment_by_id'],
                         [('comment_by_id', 'POSTED.' + A)])
        self.assertFalse([x for x in self.api.calls if x[0] in ('threads','replies')])

    def test_missing_known_id_never_auto_retries(self):
        self.state.record(CHANNEL, A, 'sent', 'MISSING1')
        batch = self.engine.preflight([self.job])
        self.assertEqual(batch.items[0].status, 'unknown')
        self.assertEqual(batch.items[0].code, 'commentNotFound')
        self.assertEqual(self.state.get(CHANNEL, A)['comment_id'], 'MISSING1')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'unknown')
        self.engine.publish(batch)
        self.assertFalse(self.api.sent)
        self.assertEqual(self.engine.preflight([self.job]).items[0].status, 'unknown')

    def test_404_comment_not_found(self):
        self.state.record(CHANNEL, A, 'sent', 'MISSING2')
        self.api.saved_comments['MISSING2'] = ApiError(404, 'commentNotFound')
        self.assertEqual(self.engine.preflight([self.job]).items[0].code, 'commentNotFound')

    def test_403_does_not_mean_comment_deleted(self):
        self.state.record(CHANNEL, A, 'sent', 'KNOWN1')
        self.api.saved_comments['KNOWN1'] = ApiError(403, 'forbidden')
        result = self.engine.preflight([self.job])
        self.assertEqual(result.items[0].status, 'unchecked')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')
        self.assertFalse(result.ready)

    def test_wrong_video_or_author_is_not_accepted(self):
        for altered in (saved('KNOWN2', video=B), saved('KNOWN2', actor=OTHER)):
            with self.subTest(altered=altered):
                self.state.record(CHANNEL, A, 'sent', 'KNOWN2')
                self.api.saved_comments['KNOWN2'] = altered
                item = self.engine.preflight([self.job]).items[0]
                self.assertEqual(item.code, 'commentIdentityMismatch')
                self.assertEqual(item.status, 'unknown')
                self.assertFalse(self.engine._batch.ready)

    def test_unknown_history_with_id_can_recover(self):
        self.state.record(CHANNEL, A, 'unknown', 'POSTED1', 'commentNotFound')
        self.api.saved_comments['POSTED1'] = saved('POSTED1')
        self.assertEqual(self.engine.preflight([self.job]).items[0].status, 'existing')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')

    def test_unknown_history_without_id_stays_blocked(self):
        self.state.record(CHANNEL, A, 'unknown', code='networkOrResponseError')
        result = self.engine.preflight([self.job])
        self.assertEqual(result.items[0].status, 'unknown')
        self.assertFalse(result.ready)
        self.assertFalse([x for x in self.api.calls if x[0] == 'comment_by_id'])

    def test_history_check_only_current_channel_and_known_ids(self):
        self.state.record(CHANNEL, A, 'sent', 'ACTIVE')
        self.state.record(OTHER, B, 'sent', 'UNRELATED')
        self.api.saved_comments['ACTIVE'] = saved('ACTIVE')
        summary = self.engine.verify_history()
        self.assertEqual(summary, {'checked':1, 'found':1, 'unconfirmed':0,'error':0})
        self.assertEqual([x for x in self.api.calls if x[0] == 'comment_by_id'], [('comment_by_id','ACTIVE')])

    def test_comment_check_preserves_original_published_time(self):
        self.state.record(CHANNEL, A, 'sent', 'KEEPTIME', published_at='2026-01-03T00:00:00Z')
        self.api.saved_comments['KEEPTIME'] = saved('KEEPTIME')
        self.engine.preflight([self.job])
        self.assertEqual(self.state.get(CHANNEL,A)['published_at_utc'], '2026-01-03T00:00:00Z')

    def test_an_unknown_insert_response_blocks_retries(self):
        batch = self.engine.preflight([self.job])
        self.api.insert_response = {}
        self.engine.publish(batch)
        row = self.state.get(CHANNEL, A)
        self.assertEqual(row['status'], 'unknown')
        self.assertEqual(self.engine.preflight([self.job]).ready, ())

    def test_verified_known_comment_is_never_published_twice(self):
        self.state.record(CHANNEL, A, 'sent', 'COMMENTX')
        self.api.saved_comments['COMMENTX'] = saved('COMMENTX')
        batch = self.engine.preflight([self.job])
        self.engine.publish(batch)
        self.assertFalse(self.api.sent)

    def test_second_video_does_not_inherit_first_comments(self):
        self.state.record(CHANNEL, A, 'sent', 'A1')
        self.api.saved_comments['A1'] = saved('A1')
        jobs = [self.job, Job(B, 'Second')]
        batch = self.engine.preflight(jobs)
        self.assertEqual([i.status for i in batch.items], ['existing','ready'])
        self.engine.publish(batch)
        self.assertEqual(self.api.sent, [(B, 'Second', OWNER)])


if __name__ == '__main__':
    unittest.main()
