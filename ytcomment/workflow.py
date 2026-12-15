"""Qt-independent application coordinator. The Engine, State and API remain untouched.

This module is the boundary between the presentation layer and the original core.
No UI objects or Qt imports are allowed here.
"""
from pathlib import Path
from .api import authorize
from .engine import Engine
from .models import Job, validate_jobs, comment_url


class CommentWorkflow:
    def __init__(self, files, state, profile_id='legacy', expected_channel_id=''):
        self.files, self.state = files, state
        self.profile_id = profile_id
        self.expected_channel_id = expected_channel_id
        # Previous plan is retained for explicit restoration, never activated
        # solely because it was found in encrypted storage at startup.
        self.jobs = files.load_plan() if files else []
        self.plan_activated = False
        self.plan_origin = None
        self.engine = None
        self.batch = None
        self.statuses = {}

    @property
    def channel_id(self):
        if self.engine and self.engine.channel:
            return self.engine.channel.id
        return self.expected_channel_id or None

    def invalidate(self, disconnect=False):
        self.batch = None
        self.statuses = {}
        if disconnect:
            self.engine = None

    def deactivate_plan(self):
        """Keep the encrypted saved plan, but disable every publication route."""
        self.plan_activated = False
        self.plan_origin = None
        self.invalidate()

    def restore_saved_plan(self):
        """Explicitly activate a saved plan for a new preflight, not for posting."""
        if not self.jobs:
            raise ValueError('Нет сохранённого пакета для восстановления')
        validate_jobs(self.jobs)
        self.invalidate()
        self.plan_activated = True
        self.plan_origin = 'restored'
        return len(self.jobs)

    def require_activated_plan(self):
        if not self.plan_activated:
            raise ValueError('Пакет не активирован. Загрузите два TXT-файла или явно восстановите предыдущий пакет.')

    def replace_plan(self, jobs):
        validate_jobs(jobs)
        self.files.save_plan(jobs)
        self.jobs = list(jobs)
        self.invalidate()
        self.plan_activated = True
        self.plan_origin = 'imported'

    def upsert_job(self, video_id, comment, selected_video=None):
        job = Job(video_id, comment)
        jobs = [job if item.video_id == selected_video else item for item in self.jobs]
        if selected_video is None:
            jobs.append(job)
        validate_jobs(jobs)
        self.replace_plan(jobs)
        return job

    def remove_job(self, video_id):
        jobs = [j for j in self.jobs if j.video_id != video_id]
        if jobs:
            validate_jobs(jobs)
        self.files.save_plan(jobs)
        self.jobs = jobs
        self.invalidate()
        if not jobs:
            self.plan_activated = False
            self.plan_origin = None

    def _authorize(self, credentials, cancel_event=None):
        if self.profile_id == 'legacy':
            return authorize(Path(credentials), cancel_event=cancel_event)
        return authorize(Path(credentials), profile_id=self.profile_id, cancel_event=cancel_event)

    def _check_channel(self, engine):
        if engine.channel is None:
            engine.connect()
        if self.expected_channel_id and engine.channel.id != self.expected_channel_id:
            raise ValueError('Вход выполнен под другим YouTube-каналом. Проверьте активный профиль.')

    def inspect_plan(self, credentials, limit, delay, stop, emit):
        self.require_activated_plan()
        validate_jobs(self.jobs)
        Engine(self.state, None, limit, delay)  # validate settings without API call
        api = self.engine.api if self.engine else self._authorize(credentials, stop)
        engine = Engine(self.state, api, limit, delay, stop=stop, emit=emit)
        engine.profile_id = self.profile_id
        self._check_channel(engine)
        batch = engine.preflight(tuple(self.jobs))
        self.engine, self.batch = engine, batch
        self.statuses = {item.job.video_id: (item.status, item.code) for item in batch.items}
        return batch

    def publish(self, stop, emit):
        self.require_activated_plan()
        if not self.batch or not self.batch.ready or not self.engine:
            raise ValueError('Сначала проверьте план; нет готовых комментариев')
        batch = self.batch
        self.batch = None  # avoid another send without fresh preflight
        self.engine.stop, self.engine.emit = stop, emit
        return self.engine.publish(batch)

    def verify_history(self, credentials, limit, delay, stop, emit):
        self.batch = None
        rows = [r for r in self.state.records.values() if r['status'] in {'sent', 'unknown'} and r.get('comment_id')]
        if not rows:
            raise ValueError('В истории нет комментариев с сохранёнными ID')
        api = self.engine.api if self.engine else self._authorize(credentials, stop)
        engine = Engine(self.state, api, limit, delay, stop=stop, emit=emit)
        engine.profile_id = self.profile_id
        self._check_channel(engine)
        result = engine.verify_history(attempts=3, retry_delay=0.5)
        self.engine = engine
        return result

    def verify_published(self, video_ids, credentials, limit, delay, stop, emit, *, defer_missing=False, expected_ids=None):
        """Verify only new comment IDs published in the current explicit plan.

        No publishing, no restoration, no implicit activation. The GUI invokes
        this automatically after the user-approved batch finishes.
        """
        self.require_activated_plan()
        targets = set(video_ids)
        if not targets or not targets.issubset({job.video_id for job in self.jobs}):
            raise ValueError('Нет отправленных комментариев текущего пакета для проверки')
        api = self.engine.api if self.engine else self._authorize(credentials, stop)
        engine = Engine(self.state, api, limit, delay, stop=stop, emit=emit)
        engine.profile_id = self.profile_id
        self._check_channel(engine)
        if expected_ids is not None:
            if set(expected_ids) != targets or any(
                not (row := self.state.get(engine.channel.id, vid))
                or row['status'] != 'sent' or row.get('comment_id') != cid
                for vid, cid in expected_ids.items()
            ):
                raise ValueError('ID изменился после публикации; старая проверка отменена')
        result = engine.verify_history(attempts=1 if defer_missing else 3,
                                       retry_delay=0 if defer_missing else 0.5,
                                       video_ids=targets,
                                       preserve_sent_on_missing=defer_missing)
        self.engine = engine
        if defer_missing:
            return dict(result, outcomes=dict(engine.history_outcomes))
        return result

    def retry_candidates(self):
        """Active plan only: latest missing ID, never the same archived ID twice."""
        if not self.plan_activated:
            return []
        ids = {job.video_id for job in self.jobs}
        result = []
        for row in self.state.records.values():
            if row['video_id'] not in ids or (self.channel_id and row['channel_id'] != self.channel_id):
                continue
            if (row['status'] not in {'sent', 'unknown'} or not row.get('comment_id')
                    or row.get('last_check_status') != 'missing'
                    or row.get('missing_confirmations', 0) < 2):
                continue
            # Lifetime restriction is per *comment ID*, not per video.
            # A confirmed newer publication can be recovered again in a new
            # explicitly approved batch, even if this video has older archives.
            if self.state.was_retried_comment_id(row['channel_id'], row['video_id'], row['comment_id']):
                continue
            result.append(row)
        return result

    def approve_retries(self, entries):
        allowed = {(r['channel_id'], r['video_id'], r['comment_id']) for r in self.retry_candidates()}
        entries = list(entries)
        if not entries or any(entry not in allowed for entry in entries):
            raise ValueError('Разрешены только подтверждённые отсутствующие комментарии текущего пакета')
        n = self.state.authorize_limited_retries(entries)
        self.invalidate()
        return n

    def recovery_preview(self):
        """List eligible not-found saved IDs from the approved current plan."""
        if not self.plan_activated or not self.batch or self.batch.interrupted or not self.engine:
            return []
        return self.retry_candidates()

    def approved_send_counts(self):
        if not self.plan_activated:
            return 0, 0
        return len(self.batch.ready) if self.batch else 0, len(self.recovery_preview())

    def publish_approved(self, stop, emit):
        """One explicit batch approval: new comments, then controlled recoveries.

        Never retries an unknown write and never releases a missing ID without
        two *fresh* successful API not-found observations immediately before
        that video's attempt. Archives are written only after these checks.
        """
        self.require_activated_plan()
        import time
        if not self.batch or not self.engine or self.batch.interrupted:
            raise ValueError('Сначала проверьте план и подтвердите пакет')
        batch, engine = self.batch, self.engine
        self.batch = None  # consume the one-time confirmation
        if time.monotonic() - batch.checked_at > 600:
            raise ValueError('Пакет проверен более 10 минут назад; обновите проверку')
        self._check_channel(engine)
        engine.stop, engine.emit = stop, emit
        snapshot = [(r['channel_id'], r['video_id'], r['comment_id']) for r in self.retry_candidates()]
        new_count = engine.publish(batch) if batch.ready else 0
        recovered, held = 0, 0
        # A write whose outcome is ambiguous (or which failed) must halt
        # further automatic recovery in the same approved batch.
        if any((r := self.state.get(engine.channel.id, item.job.video_id))
               and r['status'] in {'unknown', 'failed', 'inflight'} for item in batch.ready):
            self.statuses = {}
            return {'new_attempted': new_count, 'recovered_attempted': 0, 'held': len(snapshot)}
        jobs_by_id = {j.video_id: j for j in self.jobs}
        for channel_id, video_id, saved_id in snapshot:
            if stop.is_set():
                break
            row = self.state.get(channel_id, video_id)
            if not row or row.get('comment_id') != saved_id or channel_id != engine.channel.id:
                held += 1
                continue
            responses = []
            for _ in range(2):
                if stop.is_set():
                    break
                status, code, fatal = engine._verify_saved_id(row, persist=False)
                responses.append((status, code, fatal))
                if (status, code, fatal) != ('unknown', 'commentNotFound', False):
                    break
            if stop.is_set():
                break
            if len(responses) != 2 or any(r != ('unknown', 'commentNotFound', False) for r in responses):
                last = responses[-1] if responses else ('unchecked', 'cancelled', True)
                engine._verification_result(row, *last, confirmed_missing=False)
                held += 1
                emit(video_id, last[0], 'Повторная проверка не разрешила восстановление')
                if last[2]:
                    break
                continue
            self.state.note_verification(channel_id, video_id, 'missing', 'commentNotFound', confirmed_missing=True)
            # Only one attempt for this video in the approved batch. This
            # archived ID cannot be reused; a later, newly published ID can.
            self.state.authorize_limited_retries([(channel_id, video_id, saved_id)])
            engine.allowed_retries.add((channel_id, video_id))
            try:
                fresh = engine.preflight((jobs_by_id[video_id],))
                if fresh.ready and not stop.is_set():
                    recovered += engine.publish(fresh)
                else:
                    held += 1
            finally:
                engine.allowed_retries.discard((channel_id, video_id))
            # If interrupted between archive and posting, future preflights
            # remain blocked by recovery_hold. Never silently release again.
        self.statuses = {}  # force re-read from persisted history on refresh
        return {'new_attempted': new_count, 'recovered_attempted': recovered, 'held': held}

    def verified_links(self):
        return [comment_url(row['video_id'], row['comment_id']) for row in self.state.records.values()
                if self.channel_id and row['channel_id'] == self.channel_id
                and row.get('comment_id') and row.get('last_check_status') == 'found'
                and row['status'] == 'sent']

    def plan_metrics(self):
        if not self.plan_activated:
            return {'total': 0, 'ready': 0, 'sent': 0}
        ready = len(self.batch.ready) if self.batch else 0
        sent = sum(bool((row := self.state.get(self.channel_id, job.video_id)) and row['status'] == 'sent')
                   for job in self.jobs) if self.channel_id else 0
        return {'total': len(self.jobs), 'ready': ready, 'sent': sent}
