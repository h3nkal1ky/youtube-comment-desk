"""Regression tests: manual deletion must not erase audit history or auto-publish."""
import unittest
from unittest.mock import patch
from helpers import A, B, CHANNEL, OTHER, FakeAPI, TempCase
from ytcomment.storage import State
from ytcomment.engine import Engine
from ytcomment.models import Job


class ManualDeletionTests(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.engine = Engine(self.state, self.api, delay=0)

    def test_archive_and_reuse_same_video_requires_fresh_preflight(self):
        self.state.record(CHANNEL, A, 'sent', 'FIRST_COMMENT')
        self.state.record(CHANNEL, B, 'sent', 'OTHER_VIDEO')
        previous = self.state.get(CHANNEL, A)['published_at_utc']
        self.assertTrue(self.files.read('comment_links.dpapi')['links'])

        archived = self.state.confirm_manual_deletion(CHANNEL, A, 'FIRST_COMMENT')
        self.assertIsNone(self.state.get(CHANNEL, A))
        self.assertEqual(archived['comment_id'], 'FIRST_COMMENT')
        self.assertEqual(archived['published_at_utc'], previous)
        self.assertEqual(archived['archive_reason'], 'user_confirmed_deleted')
        self.assertEqual(len(self.state.archived_records), 1)
        self.assertEqual(self.state.get(CHANNEL, B)['comment_id'], 'OTHER_VIDEO')
        self.assertEqual([r['video_id'] for r in self.files.read('comment_links.dpapi')['links']], [B])
        self.assertFalse(self.api.sent, 'The manual deletion button MUST NOT publish')

        restored = State(self.files)
        self.assertEqual(len(restored.archived_records), 1)
        self.assertIsNone(restored.get(CHANNEL, A))
        engine = Engine(restored, self.api, delay=0)
        batch = engine.preflight([Job(A, 'Another message')])
        self.assertEqual([x.job.video_id for x in batch.ready], [A])
        self.assertFalse(self.api.sent)
        engine.publish(batch)
        self.assertEqual(len(self.api.sent), 1)
        self.assertEqual(restored.get(CHANNEL, A)['status'], 'sent')
        self.assertEqual(restored.get(CHANNEL, A)['comment_id'], 'POSTED.' + A)
        self.assertEqual(restored.archived_records[0]['comment_id'], 'FIRST_COMMENT')
        self.assertEqual(len(State(self.files).archived_records), 1)

    def test_block_without_exact_saved_comment_id(self):
        self.state.record(CHANNEL, A, 'sent', 'EXACT_1')
        for ch, vid, cid in ((CHANNEL, A, 'DIFFERENT'), (OTHER, A, 'EXACT_1'), (CHANNEL, B, 'EXACT_1')):
            with self.subTest(ch=ch, vid=vid, cid=cid):
                with self.assertRaises(ValueError):
                    self.state.confirm_manual_deletion(ch, vid, cid)
        self.assertEqual(self.state.get(CHANNEL, A)['comment_id'], 'EXACT_1')
        self.assertFalse(self.state.archived_records)

    def test_unknown_without_known_comment_id_cannot_be_cleared(self):
        self.state.record(CHANNEL, A, 'unknown', code='networkOrResponseError')
        with self.assertRaises(ValueError):
            self.state.confirm_manual_deletion(CHANNEL, A, '')
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'unknown')

    def test_unknown_with_saved_id_and_user_confirmed_deletion(self):
        self.state.record(CHANNEL, A, 'unknown', 'COMMENT_UNKNOWN', code='commentNotFound')
        self.state.confirm_manual_deletion(CHANNEL, A, 'COMMENT_UNKNOWN')
        self.assertEqual(self.state.archived_records[0]['status'], 'unknown')
        self.assertIsNone(self.state.get(CHANNEL, A))
        self.assertEqual(self.engine.preflight([Job(A, 'New comment')]).items[0].status, 'ready')

    def test_bad_archived_payload_fails_closed(self):
        self.state.save()
        state = self.files.read('state.dpapi')
        state['archived_records'] = [{'status': 'sent', 'channel_id': CHANNEL, 'video_id': A,
                                      'comment_id': 'XYZ', 'published_at_utc': '', 'code': '',
                                      'archive_reason': 'not_manual', 'archived_at_utc': 'NOW'}]
        self.files.write('state.dpapi', state)
        with self.assertRaisesRegex(ValueError, 'Повреждена структура'):
            State(self.files)

    def test_failed_atomic_save_reverts_in_memory_state(self):
        self.state.record(CHANNEL, A, 'sent', 'COMMENT1')
        with patch.object(self.state, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.state.confirm_manual_deletion(CHANNEL, A, 'COMMENT1')
        self.assertIsNotNone(self.state.get(CHANNEL, A))
        self.assertFalse(self.state.archived_records)
        self.assertIsNotNone(State(self.files).get(CHANNEL, A))

    def test_no_automatic_release_on_missing_comment(self):
        self.state.record(CHANNEL, A, 'sent', 'NOT_FOUND')
        result = self.engine.preflight([Job(A, 'New comment')])
        self.assertEqual(result.items[0].status, 'unknown')
        self.assertFalse(result.ready)
        self.assertFalse(self.state.archived_records)


if __name__ == '__main__':
    unittest.main()
