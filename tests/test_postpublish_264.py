"""Regression coverage for scoped automatic post-publication verification."""
from pathlib import Path
from helpers import *
from ytcomment.api import ApiTransportError
from ytcomment.engine import Engine
from ytcomment.models import Job
from ytcomment.storage import State
from ytcomment.workflow import CommentWorkflow


class ScopedPostPublishChecks(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.flow = CommentWorkflow(self.files, self.state)
        self.flow.replace_plan([Job(A, 'First comment')])
        self.flow.engine = Engine(self.state, self.api, delay=0)
        self.channel = CHANNEL
        # An older comment on another video must never be included in this
        # current-packet post-send check.
        self.state.record(CHANNEL, B, 'sent', 'OLDER_B', comment_text='Old')
        self.state.record(OTHER, C, 'sent', 'OTHER_CHANNEL', comment_text='Other')

    def test_scoped_check_updates_only_just_published_comment(self):
        cid = 'POSTED.' + A
        self.state.record(CHANNEL, A, 'sent', cid, comment_text='First comment')
        self.api.saved_comments[cid] = {
            'id': cid, 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        summary = self.flow.verify_published([A], 'unused.json', 10000, 0,
                                             self.flow.engine.stop, lambda *_: None)
        self.assertEqual(summary, {'checked': 1, 'found': 1, 'unconfirmed': 0, 'error': 0})
        self.assertEqual(self.api.calls.count(('comment_by_id', cid)), 1)
        self.assertNotIn(('comment_by_id', 'OLDER_B'), self.api.calls)
        self.assertNotIn(('comment_by_id', 'OTHER_CHANNEL'), self.api.calls)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'found')
        self.assertIsNone(self.state.get(CHANNEL, B).get('last_check_status'))
        self.assertEqual(self.api.sent, [])

    def test_missing_id_does_not_trigger_another_post(self):
        cid = 'POSTED.' + A
        self.state.record(CHANNEL, A, 'sent', cid, comment_text='First comment')
        summary = self.flow.verify_published([A], 'unused.json', 10000, 0,
                                             self.flow.engine.stop, lambda *_: None)
        self.assertEqual(summary, {'checked': 1, 'found': 0, 'unconfirmed': 1, 'error': 0})
        self.assertEqual(self.api.calls.count(('comment_by_id', cid)), 3)
        self.assertEqual(self.api.sent, [])

    def test_transient_transport_errors_do_not_post_or_confirm_missing(self):
        cid = 'POSTED.' + A
        self.state.record(CHANNEL, A, 'sent', cid)
        self.api.saved_comments[cid] = ApiTransportError('Temporary failure')
        summary = self.flow.verify_published([A], 'unused.json', 10000, 0,
                                             self.flow.engine.stop, lambda *_: None)
        self.assertEqual(summary['error'], 1)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'error')
        self.assertEqual(self.api.sent, [])

    def test_cannot_verify_unactivated_or_other_plan(self):
        self.state.record(CHANNEL, A, 'sent', 'POSTED.' + A)
        with self.assertRaisesRegex(ValueError, 'Нет отправленных комментариев'):
            self.flow.verify_published([B], 'unused.json', 10000, 0,
                                       self.flow.engine.stop, lambda *_: None)
        self.flow.deactivate_plan()
        with self.assertRaisesRegex(ValueError, 'Пакет не активирован'):
            self.flow.verify_published([A], 'unused.json', 10000, 0,
                                       self.flow.engine.stop, lambda *_: None)


class CompactMainPageTests(TempCase):
    def test_unneeded_buttons_removed_from_main_page_but_core_preserved(self):
        source = __import__('ui_source').sources()
        self.assertNotIn("self.action_button('Импорт CSV / TSV / JSON'", source)
        self.assertNotIn("self.action_button('Восстановить предыдущий пакет'", source)
        self.assertIn('def import_structured(self)', source)
        self.assertIn('def restore_previous_plan(self)', source)
        self.assertNotIn('self.restore_plan_btn', source)
        self.assertNotIn("self.account_label.setText(('Активный YouTube-канал", source)
        self.assertIn('self.account_combo.addItem(p[\'title\']', source)

    def test_postsend_verification_is_automatic_and_visible_in_main_page(self):
        source = __import__('ui_source').sources()
        self.assertIn('self.postcheck_label', source)
        self.assertIn('self._post_session.due()', source)
        self.assertIn('defer_missing=True', source)
        self.assertIn('self.flow.verify_published(', source)
        self.assertIn('def postcheck_done(self, summary):', source)
        self.assertNotIn('QTimer.singleShot(300, lambda: self.guard(self.check_history))', source)


if __name__ == '__main__':
    import unittest
    unittest.main()
