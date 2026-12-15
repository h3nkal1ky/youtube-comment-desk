"""Release 2.6.0: a single approved batch, fail-closed retries and profile isolation."""
import threading
from pathlib import Path
from helpers import *
from ytcomment.accounts import ProfileStore, ProfileFiles
from ytcomment.api import ApiTransportError
from ytcomment.engine import Engine
from ytcomment.models import Job
from ytcomment.storage import State
from ytcomment.workflow import CommentWorkflow


class BatchRecovery260(TempCase):
    def setUp(self):
        super().setUp()
        self.state = State(self.files)
        self.api = FakeAPI()
        self.stop = threading.Event()
        self.progress = []
        self.flow = CommentWorkflow(self.files, self.state)
        self.flow.replace_plan([Job(A, 'Restore A'), Job(B, 'Fresh B')])
        self.state.record(CHANNEL, A, 'sent', 'PREVIOUS_A', comment_text='Old A')
        self.flow.engine = Engine(self.state, self.api, delay=0)
        self.flow.inspect_plan('not-used.json', 10000, 0, self.stop, self.emit)

    def emit(self, *args):
        self.progress.append(args)

    def test_one_confirmation_handles_new_and_recovered(self):
        self.assertEqual(self.flow.approved_send_counts(), (1, 1))
        self.assertEqual(self.api.sent, [])
        result = self.flow.publish_approved(self.stop, self.emit)
        self.assertEqual(result, {'new_attempted': 1, 'recovered_attempted': 1, 'held': 0})
        self.assertEqual([r[0] for r in self.api.sent], [B, A])
        self.assertEqual(self.state.get(CHANNEL, A)['comment_id'], 'POSTED.' + A)
        self.assertEqual(len(self.state.archived_records), 1)
        self.assertEqual(self.state.archived_records[0]['comment_id'], 'PREVIOUS_A')
        self.assertEqual(self.flow.retry_candidates(), [])
        self.assertEqual(sum(x == ('comment_by_id', 'PREVIOUS_A') for x in self.api.calls), 4)
        self.assertEqual(self.state.get(CHANNEL, B)['status'], 'sent')

    def test_found_on_last_check_prevents_duplicate(self):
        actual = {'id': 'PREVIOUS_A', 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        seen = []
        def lookup(cid):
            seen.append(cid)
            return actual  # preflight was already missing; now it's found
        self.api.comment_by_id = lookup
        result = self.flow.publish_approved(self.stop, self.emit)
        self.assertEqual(result['recovered_attempted'], 0)
        self.assertEqual([r[0] for r in self.api.sent], [B])
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'found')
        self.assertEqual(self.state.archived_records, [])

    def test_transient_error_blocks_recovery(self):
        self.api.comment_by_id = lambda cid: (_ for _ in ()).throw(ApiTransportError('temporary'))
        result = self.flow.publish_approved(self.stop, self.emit)
        self.assertEqual(result['recovered_attempted'], 0)
        self.assertEqual(self.state.get(CHANNEL, A)['last_check_status'], 'error')
        self.assertEqual(self.state.archived_records, [])
        self.assertEqual([r[0] for r in self.api.sent], [B])

    def test_crash_after_archive_is_not_treated_as_new_video(self):
        original = self.state.authorize_limited_retries
        def terminate_after_archive(entries):
            count = original(entries)
            self.stop.set()
            return count
        self.state.authorize_limited_retries = terminate_after_archive
        result = self.flow.publish_approved(self.stop, self.emit)
        self.assertEqual(result['recovered_attempted'], 0)
        self.assertEqual([r[0] for r in self.api.sent], [B])
        restarted = Engine(State(self.files), self.api, delay=0)
        batch = restarted.preflight([Job(A, 'Unwanted duplicate')])
        self.assertEqual(batch.items[0].status, 'recovery_hold')
        self.assertFalse(batch.ready)

    def test_ambiguous_new_write_halts_restoration(self):
        self.api.insert_response = {'malformed': True}
        result = self.flow.publish_approved(self.stop, self.emit)
        self.assertEqual(result['recovered_attempted'], 0)
        self.assertEqual(result['held'], 1)
        self.assertEqual([r[0] for r in self.api.sent], [B])
        self.assertEqual(self.state.get(CHANNEL, B)['status'], 'unknown')
        self.assertIsNotNone(self.state.get(CHANNEL, A))
        self.assertEqual(self.state.archived_records, [])

    def test_second_recovery_of_new_saved_id_in_separately_imported_batch(self):
        self.flow.publish_approved(self.stop, self.emit)
        first_id = self.state.get(CHANNEL, A)['comment_id']
        self.assertEqual(first_id, 'POSTED.' + A)
        self.assertEqual(len(self.state.archived_records), 1)

        # Restart and an explicit NEW package. The first recovered comment has
        # now itself disappeared. Old archives do not permanently ban the video.
        new_state = State(self.files)
        flow2 = CommentWorkflow(self.files, new_state)
        self.assertFalse(flow2.plan_activated)
        flow2.replace_plan([Job(A, 'Restore A again')])
        self.api.insert_response = {'snippet': {'topLevelComment': {'id': 'POSTED2.' + A}}}
        flow2.engine = Engine(new_state, self.api, delay=0)
        flow2.inspect_plan('not-used.json', 10000, 0, self.stop, self.emit)
        self.assertEqual(flow2.approved_send_counts(), (0, 1))
        self.assertEqual([r['comment_id'] for r in flow2.retry_candidates()], [first_id])
        self.assertEqual(len(self.api.sent), 2)  # B + first restoration; no new writes yet
        result = flow2.publish_approved(self.stop, self.emit)
        self.assertEqual(result, {'new_attempted': 0, 'recovered_attempted': 1, 'held': 0})
        self.assertEqual([c[0] for c in self.api.sent], [B, A, A])
        self.assertEqual(new_state.get(CHANNEL, A)['comment_id'], 'POSTED2.' + A)
        self.assertEqual([r['comment_id'] for r in new_state.archived_records], ['PREVIOUS_A', first_id])
        self.assertEqual(flow2.retry_candidates(), [])
        # Cannot reuse the confirmation without another preflight.
        with self.assertRaisesRegex(ValueError, 'Сначала проверьте план'):
            flow2.publish_approved(self.stop, self.emit)

    def test_an_archived_id_reintroduced_from_a_stale_backup_is_not_eligible(self):
        self.flow.publish_approved(self.stop, self.emit)
        self.state.record(CHANNEL, A, 'sent', 'PREVIOUS_A')
        self.flow.engine = Engine(self.state, self.api, delay=0)
        self.flow.inspect_plan('not-used.json', 10000, 0, self.stop, self.emit)
        self.assertNotIn(A, [r['video_id'] for r in self.flow.retry_candidates()])
        self.assertIn(B, [r['video_id'] for r in self.flow.retry_candidates()])

    def test_newer_id_found_at_final_check_cancels_second_recovery(self):
        self.flow.publish_approved(self.stop, self.emit)
        new_state = State(self.files)
        flow2 = CommentWorkflow(self.files, new_state)
        flow2.replace_plan([Job(A, 'Restore A again')])
        flow2.engine = Engine(new_state, self.api, delay=0)
        flow2.inspect_plan('not-used.json', 10000, 0, self.stop, self.emit)
        self.assertEqual(flow2.approved_send_counts(), (0, 1))
        saved_id = new_state.get(CHANNEL, A)['comment_id']
        self.api.saved_comments[saved_id] = {'id': saved_id, 'snippet': {'authorChannelId': {'value': CHANNEL}}}
        result = flow2.publish_approved(self.stop, self.emit)
        self.assertEqual(result['recovered_attempted'], 0)
        self.assertEqual(new_state.get(CHANNEL, A)['last_check_status'], 'found')
        self.assertEqual(len(new_state.archived_records), 1)
        self.assertEqual([c[0] for c in self.api.sent], [B, A])

    def test_publish_cannot_run_twice_after_same_confirmation(self):
        self.flow.publish_approved(self.stop, self.emit)
        with self.assertRaises(ValueError):
            self.flow.publish_approved(self.stop, self.emit)


class Accounts260(TempCase):
    def setUp(self):
        super().setUp()
        self.profiles = ProfileStore(self.files)

    def test_legacy_plan_is_preserved_and_other_plans_separate(self):
        self.files.save_plan([Job(A, 'original')])
        legacy = ProfileFiles(self.files, 'legacy')
        self.assertEqual(legacy.load_plan()[0].video_id, A)
        second_id = self.profiles.new_id()
        other_files = ProfileFiles(self.files, second_id)
        self.assertEqual(other_files.load_plan(), [])
        other_files.save_plan([Job(B, 'second')])
        self.assertEqual(self.files.load_plan()[0].video_id, A)
        self.assertEqual(other_files.load_plan()[0].video_id, B)

    def test_store_register_switch_and_restart(self):
        second = self.profiles.new_id()
        self.profiles.register(second, OTHER, 'Второй канал', 'oauth.json')
        self.assertEqual(self.profiles.active['channel_id'], OTHER)
        self.assertEqual(ProfileStore(self.files).active['title'], 'Второй канал')
        self.profiles.activate('legacy')
        self.profiles.update_channel('legacy', CHANNEL, 'Первый канал')
        self.assertEqual(ProfileStore(self.files).active['id'], 'legacy')
        self.assertEqual(len(ProfileStore(self.files).profiles), 2)

    def test_duplicate_youtube_channel_cannot_be_aliased(self):
        self.profiles.update_channel('legacy', CHANNEL, 'First')
        with self.assertRaises(ValueError):
            self.profiles.register(self.profiles.new_id(), CHANNEL, 'Duplicate', 'oauth.json')

    def test_expected_channel_is_verified_before_preflight(self):
        st = State(self.files)
        files = ProfileFiles(self.files, 'legacy')
        flow = CommentWorkflow(files, st, expected_channel_id=OTHER)
        flow.replace_plan([Job(A, 'A')])
        api = FakeAPI()
        flow.engine = Engine(st, api, delay=0)
        with self.assertRaisesRegex(ValueError, 'другим YouTube-каналом'):
            flow.inspect_plan('unused', 10000, 0, threading.Event(), lambda *a: None)
        self.assertEqual(api.sent, [])
        self.assertFalse(any(c[0] == 'video' for c in api.calls))

    def test_missing_plan_does_not_show_other_account_history(self):
        st = State(self.files)
        st.record(CHANNEL, A, 'sent', 'ID_A')
        flow = CommentWorkflow(ProfileFiles(self.files, self.profiles.new_id()), st,
                               expected_channel_id=OTHER)
        self.assertEqual(flow.channel_id, OTHER)
        self.assertEqual(flow.plan_metrics()['sent'], 0)
        self.assertEqual(flow.verified_links(), [])


class ProfileBlacklist260(TempCase):
    def test_profile_blocks_are_isolated_but_legacy_preserved(self):
        state = State(self.files)
        state.blacklist(A)
        state.blacklist(B, channel_id=OTHER, profile_id='1234567890abcdef1234567890abcdef')
        self.assertEqual(state.blacklist_for(CHANNEL, 'legacy')['videos'], [A])
        self.assertEqual(state.blacklist_for(OTHER, '1234567890abcdef1234567890abcdef')['videos'], [B])
        self.assertEqual(state.blacklist_for(CHANNEL, '1234567890abcdef1234567890abcdef')['videos'], [])
        other = State(self.files)
        self.assertEqual(other.blacklist_for(OTHER, '1234567890abcdef1234567890abcdef')['videos'], [B])

    def test_engine_enforces_profile_specific_blocks(self):
        state = State(self.files)
        state.blacklist(A)
        # One fresh OAuth profile should not inherit legacy account's blacklist.
        engine = Engine(state, FakeAPI(), delay=0)
        engine.profile_id = '1234567890abcdef1234567890abcdef'
        batch = engine.preflight([Job(A, 'Fresh in new account')])
        self.assertEqual(batch.items[0].status, 'ready')
        legacy = Engine(state, FakeAPI(), delay=0)
        self.assertEqual(legacy.preflight([Job(A, 'Blocked in legacy')]).items[0].status, 'blocked')

class PreviouslyRecoveredPlusFreshMissing262(TempCase):
    """Real-world shape: three missing IDs, one video has older retry archives."""

    def test_third_video_is_eligible_despite_an_older_successful_recovery(self):
        state = State(self.files)
        api = FakeAPI()
        stop = threading.Event()
        # A was successfully recovered in an older batch, and the NEW saved
        # comment from that recovery has since disappeared as well.
        state.record(CHANNEL, A, 'sent', 'ORIGINAL_A')
        state.note_verification(CHANNEL, A, 'missing', 'commentNotFound', confirmed_missing=True)
        state.authorize_limited_retries([(CHANNEL, A, 'ORIGINAL_A')])
        state.record(CHANNEL, A, 'sent', 'REPLACEMENT_A')
        # B and C have never been recovered before.
        state.record(CHANNEL, B, 'sent', 'ORIGINAL_B')
        state.record(CHANNEL, C, 'sent', 'ORIGINAL_C')
        flow = CommentWorkflow(self.files, state)
        flow.replace_plan([Job(A, 'Again A'), Job(B, 'Again B'), Job(C, 'Again C')])
        flow.engine = Engine(state, api, delay=0)
        flow.inspect_plan('not-used.json', 10000, 0, stop, lambda *x: None)
        self.assertEqual(flow.approved_send_counts(), (0, 3))
        self.assertCountEqual([r['video_id'] for r in flow.retry_candidates()], [A, B, C])
        self.assertEqual(api.sent, [])
        result = flow.publish_approved(stop, lambda *x: None)
        self.assertEqual(result, {'new_attempted': 0, 'recovered_attempted': 3, 'held': 0})
        self.assertCountEqual([r[0] for r in api.sent], [A, B, C])
        self.assertEqual(len(state.archived_records), 4)
        self.assertEqual(state.get(CHANNEL, A)['comment_id'], 'POSTED.' + A)
        self.assertNotEqual(state.get(CHANNEL, A)['comment_id'], 'REPLACEMENT_A')
        # After restart, each new active ID is preserved and the archives are
        # still present. The previous batch confirmation cannot be reused.
        reloaded = State(self.files)
        self.assertEqual(reloaded.get(CHANNEL, A)['comment_id'], 'POSTED.' + A)
        self.assertEqual(len(reloaded.archived_records), 4)
        with self.assertRaises(ValueError):
            flow.publish_approved(stop, lambda *x: None)
