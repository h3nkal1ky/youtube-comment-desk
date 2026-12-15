"""Regression: new YouTube comments remain sent while verification catches up."""
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from helpers import *
from ytcomment.api import ApiTransportError
from ytcomment.confirmation import (
    PACIFIC, POSTCHECK_SECONDS, PostPublicationSchedule,
    format_countdown, next_quota_reset_utc, quota_reset_countdown,
)
from ytcomment.engine import Engine
from ytcomment.models import Job
from ytcomment.storage import State
from ytcomment.workflow import CommentWorkflow


class QuotaResetTests(unittest.TestCase):
    def test_winter_reset_is_pacific_midnight_utc_08(self):
        now = datetime(2026, 11, 22, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(next_quota_reset_utc(now), datetime(2026, 11, 23, 8, tzinfo=timezone.utc))
        self.assertEqual(quota_reset_countdown(now), 43200)

    def test_summer_reset_is_utc_07(self):
        now = datetime(2026, 7, 2, 6, 0, tzinfo=timezone.utc)
        self.assertEqual(next_quota_reset_utc(now), datetime(2026, 7, 2, 7, tzinfo=timezone.utc))
        self.assertEqual(quota_reset_countdown(now), 3600)

    def test_dst_start_day_is_23_hours(self):
        now = datetime(2026, 3, 8, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(quota_reset_countdown(now), 23 * 3600)
        self.assertEqual(next_quota_reset_utc(now), datetime(2026, 3, 9, 7, tzinfo=timezone.utc))

    def test_dst_end_day_is_25_hours(self):
        now = datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc)
        self.assertEqual(quota_reset_countdown(now), 25 * 3600)
        self.assertEqual(next_quota_reset_utc(now), datetime(2026, 11, 2, 8, tzinfo=timezone.utc))

    def test_rounding_and_format(self):
        now = datetime(2026, 11, 22, 7, 59, 59, 1, tzinfo=timezone.utc)
        self.assertEqual(quota_reset_countdown(now), 1)
        self.assertEqual(format_countdown(3601), '01:00:01')
        self.assertEqual(format_countdown(0), '00:00:00')
        with self.assertRaises(ValueError):
            next_quota_reset_utc(datetime(2026, 11, 22))

    def test_storage_budget_uses_same_pacific_day(self):
        # DST-aware helper and existing State reset at 00:00 LA must align.
        self.assertEqual(PACIFIC.key, 'America/Los_Angeles')
        from unittest.mock import patch
        import tempfile
        from ytcomment.storage import EncryptedFiles
        from helpers import TestProtector
        with tempfile.TemporaryDirectory() as directory:
            state = State(EncryptedFiles(Path(directory), TestProtector()))
            now = datetime(2026, 11, 22, 7, 59, 59, tzinfo=timezone.utc)
            state.spend('p', 100, 10000, now)
            self.assertEqual(state.remaining('p', 10000, now), 9900)
            self.assertEqual(state.remaining('p', 10000, now + timedelta(seconds=2)), 10000)


class DeferredPostChecks(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.flow = CommentWorkflow(self.files, self.state)
        self.flow.replace_plan([Job(A, 'Hello')])
        self.flow.engine = Engine(self.state, self.api, delay=0)
        self.sent_id = 'POSTED.' + A
        self.state.record(CHANNEL, A, 'sent', self.sent_id, comment_text='Hello')
        self.state.record(CHANNEL, B, 'sent', 'OLDER_B', comment_text='Old')
        self.stop = threading.Event()

    def probe(self):
        return self.flow.verify_published([A], 'unused.json', 10000, 0,
                                          self.stop, lambda *args: None,
                                          defer_missing=True, expected_ids={A: self.sent_id})

    def test_missing_after_success_does_not_change_sent_status_or_id(self):
        old_row = dict(self.state.get(CHANNEL, A))
        result = self.probe()
        self.assertEqual(result['outcomes'], {A: 'missing'})
        self.assertEqual(result['checked'], 1)
        self.assertEqual(self.api.calls.count(('comment_by_id', self.sent_id)), 1)
        self.assertEqual(self.state.get(CHANNEL, A), old_row)
        self.assertEqual(self.flow.retry_candidates(), [])
        self.assertEqual(self.api.sent, [])

    def test_negative_checks_followed_by_found(self):
        self.assertEqual(self.probe()['outcomes'], {A: 'missing'})
        self.api.saved_comments[self.sent_id] = {
            'id': self.sent_id, 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        self.assertEqual(self.probe()['outcomes'], {A: 'found'})
        row = self.state.get(CHANNEL, A)
        self.assertEqual(row['status'], 'sent')
        self.assertEqual(row['comment_id'], self.sent_id)
        self.assertEqual(row['last_check_status'], 'found')
        self.assertEqual(self.api.sent, [])

    def test_api_error_does_not_mark_comment_unknown(self):
        self.api.saved_comments[self.sent_id] = ApiTransportError('Offline')
        self.assertEqual(self.probe()['outcomes'], {A: 'error'})
        self.assertEqual(self.state.get(CHANNEL, A)['status'], 'sent')
        self.assertIsNone(self.state.get(CHANNEL, A).get('last_check_status'))
        self.assertEqual(self.api.sent, [])

    def test_wrong_saved_id_cannot_be_verified(self):
        with self.assertRaisesRegex(ValueError, 'ID изменился'):
            self.flow.verify_published([A], 'unused.json', 10000, 0,
                                       self.stop, lambda *_: None,
                                       defer_missing=True, expected_ids={A: 'WRONG'})

    def test_only_new_id_is_checked(self):
        self.probe()
        self.assertNotIn(('comment_by_id', 'OLDER_B'), self.api.calls)

    def test_full_new_send_then_delayed_api_visibility(self):
        # This is the user's real failure: INSERT succeeded, GET(id) misses,
        # and a subsequent GET succeeds without a second INSERT.
        self.flow.replace_plan([Job(C, 'New comment')])
        self.flow.inspect_plan('unused.json', 10000, 0, self.stop, lambda *_: None)
        self.assertEqual(self.flow.approved_send_counts(), (1, 0))
        result = self.flow.publish_approved(self.stop, lambda *_: None)
        self.assertEqual(result['new_attempted'], 1)
        cid = 'POSTED.' + C
        self.assertEqual(self.state.get(CHANNEL, C)['status'], 'sent')
        first = self.flow.verify_published([C], 'unused.json', 10000, 0,
                                            self.stop, lambda *_: None,
                                            defer_missing=True, expected_ids={C: cid})
        self.assertEqual(first['outcomes'], {C: 'missing'})
        self.assertEqual(self.flow.plan_metrics()['sent'], 1)
        self.assertEqual(self.state.get(CHANNEL, C)['comment_id'], cid)
        self.api.saved_comments[cid] = {
            'id': cid, 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        second = self.flow.verify_published([C], 'unused.json', 10000, 0,
                                             self.stop, lambda *_: None,
                                             defer_missing=True, expected_ids={C: cid})
        self.assertEqual(second['outcomes'], {C: 'found'})
        self.assertEqual(self.state.get(CHANNEL, C)['last_check_status'], 'found')
        self.assertEqual(self.api.sent, [(C, 'New comment', OWNER)])


class ScheduleTests(unittest.TestCase):
    def test_bounded_read_only_schedule(self):
        schedule = PostPublicationSchedule({'v': 'cid'}, now=100)
        self.assertEqual(POSTCHECK_SECONDS, (5, 15, 45, 120))
        self.assertFalse(schedule.due(now=104))
        self.assertTrue(schedule.due(now=105))
        for instant in (105, 115, 145):
            targets = schedule.begin_round(now=instant)
            self.assertEqual(targets, {'v': 'cid'})
            self.assertFalse(schedule.due(now=instant))
            schedule.complete_round({'v': 'missing'})
            self.assertFalse(schedule.finished)
        schedule.begin_round(now=220)
        schedule.complete_round({'v': 'missing'})
        self.assertTrue(schedule.finished)
        self.assertEqual(schedule.counts['sent'], 1)
        self.assertEqual(schedule.counts['confirmed'], 0)
        self.assertEqual(schedule.counts['unconfirmed'], 1)
        self.assertEqual(schedule.counts['pending'], 0)

    def test_confirmation_stops_future_probes(self):
        schedule = PostPublicationSchedule({'v': 'cid'}, now=0)
        schedule.begin_round(now=5)
        schedule.complete_round({'v': 'found'})
        self.assertTrue(schedule.finished)
        self.assertEqual(schedule.counts['confirmed'], 1)
        self.assertFalse(schedule.due(now=120))

    def test_network_errors_retried_and_counted(self):
        schedule = PostPublicationSchedule({'v': 'cid'}, now=0, delays=(1,2))
        schedule.begin_round(now=1)
        schedule.fail_round()
        self.assertFalse(schedule.finished)
        schedule.begin_round(now=2)
        schedule.fail_round()
        self.assertTrue(schedule.finished)
        self.assertEqual(schedule.counts['errors'], 1)

    def test_late_checks_are_not_duplicated(self):
        schedule = PostPublicationSchedule({'v': 'cid'}, now=0, delays=(5,10))
        schedule.begin_round(now=20)
        self.assertIsNone(schedule.seconds_until_next(now=20))
        schedule.complete_round({'v': 'missing'})
        self.assertTrue(schedule.due(now=20))
        schedule.begin_round(now=20)
        schedule.complete_round({'v': 'found'})
        self.assertTrue(schedule.finished)
        self.assertEqual(schedule.counts['confirmed'], 1)


class UiWiring(unittest.TestCase):
    def test_ui_is_timer_driven_and_does_not_auto_post(self):
        source = __import__('ui_source').sources()
        self.assertIn('self.clock_timer.start(1000)', source)
        self.assertIn('self.quota_reset_label', source)
        self.assertIn('self._post_session.due()', source)
        self.assertIn('not (self._post_session and not self._post_session.finished)', source)
        self.assertIn('self.verify_btn.setEnabled(active and not post_pending)', source)
        self.assertIn('defer_missing=True', source)
        self.assertIn('expected_ids=target_ids', source)
        self.assertIn('def show_postcheck_summary', source)
        self.assertNotIn("lambda: self.guard(self.check_history)", source)
        self.assertNotIn("QTimer.singleShot(300, lambda: self.guard(self.start_postcheck))", source)


if __name__ == '__main__':
    unittest.main()
