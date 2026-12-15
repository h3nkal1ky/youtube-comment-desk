"""2.6.1: saved encrypted plans are not implicit publishing instructions."""
import threading
from helpers import A, B, CHANNEL, OTHER, FakeAPI, TempCase
from ytcomment.accounts import ProfileFiles, ProfileStore
from ytcomment.engine import Engine
from ytcomment.models import Job, pair_text_lists, read_text_list
from ytcomment.storage import State
from ytcomment.workflow import CommentWorkflow


class SavedPlanActivation261(TempCase):
    def setUp(self):
        super().setUp()
        self.stop = threading.Event()
        self.progress = lambda *x: None
        self.api = FakeAPI()
        self.state = State(self.files)
        self.files.save_plan([Job(A, 'Old comment')])
        self.state.record(CHANNEL, A, 'sent', 'OLD_ID', comment_text='Old comment')
        self.flow = CommentWorkflow(self.files, self.state)
        self.flow.engine = Engine(self.state, self.api, delay=0)

    def test_startup_retains_plan_without_activating_or_touching_api(self):
        self.assertEqual(len(self.flow.jobs), 1)
        self.assertFalse(self.flow.plan_activated)
        self.assertIsNone(self.flow.plan_origin)
        self.assertEqual(self.flow.plan_metrics(), {'total': 0, 'ready': 0, 'sent': 0})
        self.assertEqual(self.flow.approved_send_counts(), (0, 0))
        self.assertEqual(self.flow.recovery_preview(), [])
        self.assertEqual(self.flow.retry_candidates(), [])
        self.assertEqual(self.api.calls, [])

    def test_implicit_preflight_and_both_publish_entrypoints_are_blocked(self):
        for operation in (
                lambda: self.flow.inspect_plan('none', 10000, 0, self.stop, self.progress),
                lambda: self.flow.publish(self.stop, self.progress),
                lambda: self.flow.publish_approved(self.stop, self.progress)):
            with self.assertRaisesRegex(ValueError, 'не активирован'):
                operation()
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.api.sent, [])
        self.assertEqual(self.state.get(CHANNEL, A)['comment_id'], 'OLD_ID')

    def test_even_stale_in_memory_batch_cannot_bypass_gate(self):
        self.flow.restore_saved_plan()
        self.flow.inspect_plan('none', 10000, 0, self.stop, self.progress)
        self.flow.deactivate_plan()
        with self.assertRaisesRegex(ValueError, 'не активирован'):
            self.flow.publish_approved(self.stop, self.progress)
        self.assertIsNone(self.flow.batch)
        self.assertFalse(self.flow.plan_activated)
        self.assertEqual(self.api.sent, [])

    def test_explicit_restore_requires_fresh_preflight_and_preserves_history(self):
        self.assertEqual(self.flow.restore_saved_plan(), 1)
        self.assertTrue(self.flow.plan_activated)
        self.assertEqual(self.flow.plan_origin, 'restored')
        self.assertIsNone(self.flow.batch)
        with self.assertRaisesRegex(ValueError, 'Сначала проверьте план'):
            self.flow.publish_approved(self.stop, self.progress)
        self.flow.inspect_plan('none', 10000, 0, self.stop, self.progress)
        # A previously sent comment is checked rather than blindly reposted.
        self.assertEqual(len(self.flow.retry_candidates()), 1)
        self.assertEqual(self.api.sent, [])
        self.assertEqual(self.state.get(CHANNEL, A)['comment_id'], 'OLD_ID')

    def test_new_explicit_import_and_restart_are_separate_sessions(self):
        self.flow.replace_plan([Job(B, 'New comment')])
        self.assertTrue(self.flow.plan_activated)
        self.assertEqual(self.flow.plan_origin, 'imported')
        self.assertEqual(self.flow.plan_metrics()['total'], 1)
        self.flow.inspect_plan('none', 10000, 0, self.stop, self.progress)
        self.assertEqual(self.flow.approved_send_counts(), (1, 0))
        self.assertEqual(self.api.sent, [])
        after_restart = CommentWorkflow(self.files, State(self.files))
        self.assertEqual([j.video_id for j in after_restart.jobs], [B])
        self.assertFalse(after_restart.plan_activated)
        self.assertEqual(after_restart.approved_send_counts(), (0, 0))
        with self.assertRaisesRegex(ValueError, 'не активирован'):
            after_restart.publish_approved(self.stop, self.progress)

    def test_clearing_files_never_deletes_history_or_saved_plan(self):
        original = list(self.flow.jobs)
        self.flow.restore_saved_plan()
        self.flow.deactivate_plan()
        self.assertEqual(self.flow.jobs, original)
        self.assertEqual(self.files.load_plan(), original)
        self.assertIsNotNone(State(self.files).get(CHANNEL, A))
        self.assertEqual(self.api.sent, [])

    def test_undone_pair_selection_cannot_activate(self):
        comments = read_text_list(self.file('First comment\nSecond comment\n', 'comments_input.txt'))
        links = read_text_list(self.file('https://youtu.be/' + A + '\n', 'video_links.txt'))
        with self.assertRaises(ValueError):
            pair_text_lists(comments, links)
        self.assertFalse(self.flow.plan_activated)
        self.assertEqual(self.api.calls, [])

    def test_switching_profile_cannot_resume_old_active_plan(self):
        profiles = ProfileStore(self.files)
        p2 = profiles.new_id()
        profiles.register(p2, OTHER, 'Other', '')
        p2files = ProfileFiles(self.files, p2)
        other = CommentWorkflow(p2files, self.state, profile_id=p2, expected_channel_id=OTHER)
        other.replace_plan([Job(B, 'Other account message')])
        self.assertTrue(other.plan_activated)
        switched_back = CommentWorkflow(ProfileFiles(self.files, 'legacy'), self.state,
                                        profile_id='legacy', expected_channel_id=CHANNEL)
        self.assertFalse(switched_back.plan_activated)
        self.assertEqual(switched_back.approved_send_counts(), (0, 0))
        self.assertEqual(self.api.sent, [])


class QtSafeGateStructure261(TempCase):
    def test_explicit_restore_and_safe_buttons_exist(self):
        from pathlib import Path
        source = __import__('ui_source').sources()
        self.assertIn('def restore_previous_plan(self):', source)
        self.assertIn('self.flow.restore_saved_plan()', source)
        self.assertIn('self.flow.deactivate_plan()', source)
        self.assertIn('self.flow.require_activated_plan()', source)
        self.assertIn('self.flow.plan_activated and bool(new or recovery)', source)
        self.assertIn('visible_jobs = self.flow.jobs if self.flow.plan_activated else []', source)
        self.assertIn('self.clear_pair_selection(deactivate=False)', source)
        self.assertIn("self.history_filter.setCurrentIndex(1)", source)
