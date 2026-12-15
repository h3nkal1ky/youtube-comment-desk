"""Atomic encrypted storage, compatible with version 2.1, and OS process lock."""
import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from .models import Job, CHANNEL_ID, VIDEO_ID, validate_jobs, validate_result, comment_url

MAGIC = b'YTCD-DPAPI-2\x00'


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def default_data_dir():
    if os.name != 'nt':
        return Path.home() / '.config' / 'YouTubeCommentDesk'
    return Path(os.environ['LOCALAPPDATA']) / 'YouTubeCommentDesk'


class InstanceLock:
    def __init__(self, directory):
        self.path, self.file = Path(directory) / 'app.lock', None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            self.file = None
            raise OSError('Программа уже запущена. Закройте другое окно GUI/CLI.') from exc
        return self

    def __exit__(self, *args):
        if self.file:
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.file.close()
            self.file = None


class EncryptedFiles:
    def __init__(self, directory, protector):
        self.directory, self.protector = Path(directory), protector
        self.directory.mkdir(parents=True, exist_ok=True)

    def read(self, name, default=None):
        path = self.directory / name
        if not path.exists():
            return copy.deepcopy(default)
        try:
            raw = path.read_bytes()
            if not raw.startswith(MAGIC):
                raise ValueError('header')
            return json.loads(self.protector.unprotect(raw[len(MAGIC):]))
        except (OSError, ValueError, UnicodeError) as exc:
            raise ValueError(f'Не удалось открыть {name}. Нужен исходный профиль Windows и неповреждённый файл. Автоматический сброс отключён.') from exc

    def write(self, name, data):
        raw = MAGIC + self.protector.protect(json.dumps(data, ensure_ascii=False).encode('utf-8'))
        fd, temp = tempfile.mkstemp(prefix='.encrypted-', dir=self.directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.directory / name)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def load_plan(self):
        data = self.read('plan.dpapi')
        if data is None:
            return []
        try:
            if data['version'] != 1 or not isinstance(data['jobs'], list):
                raise ValueError()
            jobs = [Job(**row) for row in data['jobs']]
            return validate_jobs(jobs) if jobs else []
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('Повреждён plan.dpapi') from exc

    def save_plan(self, jobs):
        self.write('plan.dpapi', {'version': 1, 'jobs': [job.to_dict() for job in jobs]})


class QuotaExceeded(ValueError):
    pass


class State:
    def __init__(self, files):
        self.files = files
        if not (files.directory / 'state.dpapi').exists():
            links = files.read('comment_links.dpapi')
            if links is not None and (not isinstance(links, dict) or links.get('links')):
                raise ValueError('Отсутствует state.dpapi, но найдены прежние ссылки. Восстановите историю из резервной копии.')
        self.data = files.read('state.dpapi', {'version': 2, 'records': {}, 'archived_records': [], 'events': [], 'blacklist': {'videos': [], 'channels': []}, 'quota': {}})
        self._validate()
        changed = False
        for row in self.records.values():
            if row['status'] == 'inflight':
                row['status'], row['code'], changed = 'unknown', 'interrupted', True
        if changed:
            self.save()
        self.sync_links()

    def _validate(self):
        try:
            if self.data['version'] != 2 or not isinstance(self.data['records'], dict):
                raise ValueError()
            for key, row in self.records.items():
                validate_result(dict(row, status='unknown' if row['status'] == 'inflight' else row['status']))
                if key != self.key(row['channel_id'], row['video_id']):
                    raise ValueError()
                if type(row.get('missing_confirmations', 0)) is not int or not 0 <= row.get('missing_confirmations', 0) <= 2:
                    raise ValueError()
                if row.get('last_check_status', '') not in {'', 'found', 'missing', 'error'}:
                    raise ValueError()
                if not isinstance(row.get('comment_text', ''), str) or len(row.get('comment_text', '')) > 10000:
                    raise ValueError()
                for field, max_len in [('last_check_code', 100), ('last_check_at_utc', 64), ('missing_since_at_utc', 64)]:
                    if not isinstance(row.get(field, ''), str) or len(row.get(field, '')) > max_len:
                        raise ValueError()
            archived = self.data.get('archived_records', [])
            if not isinstance(archived, list):
                raise ValueError()
            for row in archived:
                validate_result(row)
                if (row.get('archive_reason') not in {'user_confirmed_deleted', 'user_authorized_retry'} or
                        not isinstance(row.get('archived_at_utc'), str) or
                        not 1 <= len(row['archived_at_utc']) <= 64 or
                        row['status'] not in {'sent', 'unknown'} or not row['comment_id']):
                    raise ValueError()
            for kind, pattern in [('videos', VIDEO_ID), ('channels', CHANNEL_ID)]:
                values = self.data['blacklist'][kind]
                if not isinstance(values, list) or any(not isinstance(v, str) or not pattern.fullmatch(v) for v in values):
                    raise ValueError()
            for channel, groups in self.data.get('blacklist_by_channel', {}).items():
                if not CHANNEL_ID.fullmatch(channel) or not isinstance(groups, dict):
                    raise ValueError()
                for kind, pattern in [('videos', VIDEO_ID), ('channels', CHANNEL_ID)]:
                    if not isinstance(groups.get(kind), list) or any(
                            not isinstance(x, str) or not pattern.fullmatch(x) for x in groups[kind]):
                        raise ValueError()
            if not isinstance(self.data['events'], list) or not isinstance(self.data['quota'], dict):
                raise ValueError()
            for row in self.data['quota'].values():
                if not isinstance(row['day'], str) or type(row['used']) is not int or row['used'] < 0:
                    raise ValueError()
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('Повреждена структура state.dpapi; отправка остановлена') from exc

    @staticmethod
    def key(channel, video):
        return f'{channel}/{video}'

    @property
    def records(self):
        return self.data['records']

    def get(self, channel, video):
        return self.records.get(self.key(channel, video))

    def save(self):
        self.files.write('state.dpapi', self.data)

    def sync_links(self):
        links = [{'channel_id': r['channel_id'], 'video_id': r['video_id'], 'url': comment_url(r['video_id'], r['comment_id'])}
                 for r in self.records.values() if r['status'] == 'sent' and r['comment_id']]
        self.files.write('comment_links.dpapi', {'version': 1, 'links': links})

    def event(self, kind, video_id='', code=''):
        self.data['events'].append({'at': utc_now(), 'event': kind, 'video_id': video_id, 'code': code})
        self.data['events'] = self.data['events'][-5000:]

    def record(self, channel, video, status, comment_id='', code='', published_at=None, comment_text=''):
        self.records[self.key(channel, video)] = {'channel_id': channel, 'video_id': video, 'status': status,
            'comment_id': comment_id, 'published_at_utc': (published_at or utc_now()) if status == 'sent' else '',
            'code': code, 'comment_text': comment_text}
        self.event(status, video, code)
        self.save()
        self.sync_links()

    def note_verification(self, channel, video, result, code, confirmed_missing=False):
        """Persist one verification outcome, with an optional immediate second-ID confirmation.

        The caller sets confirmed_missing only after >=2 explicit not-found API
        responses within one verification workflow. A single ambiguous response
        is never treated as a confirmed deletion. Nothing here republishes.
        """
        if result not in {'found', 'missing', 'error'} or not isinstance(code, str) or len(code) > 100:
            raise ValueError('Некорректные данные проверки')
        if type(confirmed_missing) is not bool:
            raise ValueError('Некорректный признак повторной проверки')
        row = self.get(channel, video)
        if not row or not row.get('comment_id') or row['status'] not in {'sent', 'unknown'}:
            raise ValueError('Проверяемый комментарий не найден в локальной истории')
        now = datetime.now(timezone.utc)
        if result == 'missing':
            prior = row.get('missing_confirmations', 0) if row.get('last_check_status') == 'missing' else 0
            row['missing_confirmations'] = 2 if confirmed_missing else min(2, prior + 1)
            if prior == 0:
                row['missing_since_at_utc'] = now.isoformat()
        else:
            row['missing_confirmations'] = 0
            row.pop('missing_since_at_utc', None)
        row['last_check_status'] = result
        row['last_check_code'] = code
        row['last_check_at_utc'] = now.isoformat()
        self.event('comment_check', video, code)
        self.save()

    def mark_verified(self, channel, video, status, code):
        """Update a known comment's verification status without losing its ID/time."""
        if status not in {'sent', 'unknown'}:
            raise ValueError('Некорректное состояние проверки')
        row = self.get(channel, video)
        if not row or not row.get('comment_id') or row['status'] not in {'sent', 'unknown'}:
            raise ValueError('Для проверки требуется сохранённый ID комментария')
        updated = dict(row, status=status, code=code)
        validate_result(updated)
        self.records[self.key(channel, video)] = updated
        self.event('verify_comment', video, code)
        self.save()
        self.sync_links()

    @property
    def archived_records(self):
        return self.data.get('archived_records', [])

    def confirm_manual_deletion(self, channel, video, expected_comment_id):
        """Human-confirmed deletion: archive the previous write, then release this video.

        Never infer deletion from comments.list missing/failed responses. The call
        cannot publish; a new preflight and a separate confirmation are required.
        """
        row = self.get(channel, video)
        if (not row or row['status'] not in {'sent', 'unknown'} or
                not row.get('comment_id') or row['comment_id'] != expected_comment_id):
            raise ValueError('Запись изменилась или у неё нет сохранённого ID. Обновите историю и повторите выбор.')
        # One atomically saved file contains both the archived audit record and
        # active index. Roll back in-memory changes if the disk write fails.
        before = copy.deepcopy(self.data)
        archived = dict(row, archive_reason='user_confirmed_deleted', archived_at_utc=utc_now())
        try:
            self.data.setdefault('archived_records', []).append(archived)
            del self.records[self.key(channel, video)]
            self.event('manual_comment_deletion_confirmed', video, expected_comment_id)
            self.save()
        except Exception:
            self.data = before
            raise
        self.sync_links()
        return archived

    def confirm_manual_deletions(self, entries):
        """Archive multiple human-confirmed deletions in a single transaction.

        Entries is [(channel_id, video_id, comment_id), ...]. Never infer
        deletion from API absence and never publish as part of this action.
        """
        entries = list(entries)
        if not entries or len(entries) != len(set(entries)):
            raise ValueError('Выбери уникальные записи для подтверждения удаления')
        for channel, video, comment_id in entries:
            row = self.get(channel, video)
            if (not row or row['status'] not in {'sent', 'unknown'} or
                    not comment_id or row.get('comment_id') != comment_id):
                raise ValueError('История изменилась. Обновите список перед подтверждением.')
        before = copy.deepcopy(self.data)
        archived = []
        try:
            for channel, video, comment_id in entries:
                row = self.get(channel, video)
                saved = dict(row, archive_reason='user_confirmed_deleted', archived_at_utc=utc_now())
                archived.append(saved)
                self.data.setdefault('archived_records', []).append(saved)
                del self.records[self.key(channel, video)]
                self.event('manual_comment_deletion_confirmed', video, comment_id)
            self.save()
        except Exception:
            self.data = before
            raise
        self.sync_links()
        return archived

    def was_retried_comment_id(self, channel, video, comment_id):
        """True only if this *exact saved comment ID* was already released.

        A later successfully published comment on the same channel/video has
        a new ID and may be reconsidered in a separately approved batch.
        A retired ID cannot be released twice, even after a restart/import.
        """
        return any(
            old.get('channel_id') == channel
            and old.get('video_id') == video
            and old.get('comment_id') == comment_id
            and old.get('archive_reason') == 'user_authorized_retry'
            for old in self.archived_records
        )

    def authorize_limited_retries(self, entries):
        """One explicit, bulk user approval to release videos missing across checks.

        Absence on API is inconclusive. Never send comments here: only archive
        active records so a fresh preflight and separate send confirmation are needed.
        An exact saved comment ID can only be released once. A subsequent,
        successfully published comment with a different ID may be released by
        a separate explicitly approved batch if it is later missing too.
        """
        entries = list(entries)
        if not entries or len(entries) != len(set(entries)):
            raise ValueError('Выберите уникальные комментарии для повторной проверки')
        for channel, video, comment_id in entries:
            row = self.get(channel, video)
            if not row or row.get('comment_id') != comment_id or row.get('last_check_status') != 'missing' or int(row.get('missing_confirmations', 0)) < 2:
                raise ValueError('Требуются два подтверждённых ответа API об отсутствии комментария')
            if self.was_retried_comment_id(channel, video, comment_id):
                raise ValueError('Этот ID комментария уже был допущен к повтору; нужна новая подтверждённая публикация с другим ID')
        before = copy.deepcopy(self.data)
        try:
            for channel, video, comment_id in entries:
                row = self.get(channel, video)
                self.archived_records.append(dict(row, archive_reason='user_authorized_retry', archived_at_utc=utc_now()))
                del self.records[self.key(channel, video)]
                self.event('retry_approved_by_user', video, comment_id)
            self.save()
        except Exception:
            self.data = before
            raise
        self.sync_links()
        return len(entries)

    def resolve(self, channel, video, resolution, comment_id=''):
        row = self.get(channel, video)
        if not row or row['status'] != 'unknown':
            raise ValueError('Ручная сверка доступна только для неопределённого результата')
        if resolution == 'sent':
            validate_result(dict(row, status='sent', comment_id=comment_id))
            self.record(channel, video, 'sent', comment_id, 'manually_confirmed')
        elif resolution == 'retry':
            self.record(channel, video, 'failed', code='manual_retry_allowed')
        else:
            raise ValueError('Решение: sent или retry')

    def import_results(self, rows):
        rows = [validate_result(row) for row in rows]
        for row in rows:
            old = self.get(row['channel_id'], row['video_id'])
            if old and (old['status'] == 'sent' or old['status'] in {'unknown', 'inflight'} and row['status'] != 'sent'):
                continue
            self.records[self.key(row['channel_id'], row['video_id'])] = dict(row)
        self.event('import_results')
        self.save()
        self.sync_links()

    def blacklist_for(self, channel_id=None, profile_id='legacy'):
        """New OAuth profiles have channel-local blocks; legacy keeps its data."""
        if profile_id == 'legacy':
            return self.data['blacklist']
        if not channel_id or not CHANNEL_ID.fullmatch(channel_id):
            raise ValueError('Необходимо подтвердить YouTube-канал для блокировки')
        return self.data.setdefault('blacklist_by_channel', {}).setdefault(
            channel_id, {'videos': [], 'channels': []})

    def blacklist(self, value, remove=False, channel_id=None, profile_id='legacy'):
        kind = 'channels' if CHANNEL_ID.fullmatch(value) else 'videos'
        if kind == 'videos' and not VIDEO_ID.fullmatch(value):
            raise ValueError('Нужен ID видео или канала UC…')
        values = self.blacklist_for(channel_id, profile_id)[kind]
        if remove and value in values:
            values.remove(value)
        elif not remove and value not in values:
            values.append(value)
        self.event('blacklist_changed')
        self.save()

    def _quota(self, project, now=None):
        day = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat()
        row = self.data['quota'].get(project)
        if row is None or row['day'] != day:
            row = {'day': day, 'used': 0, 'blocked': False}
            self.data['quota'][project] = row
        return row

    def remaining(self, project, limit, now=None):
        row = self._quota(project, now)
        return 0 if row.get('blocked') else max(0, limit - row['used'])

    def spend(self, project, cost, limit, now=None):
        if type(cost) is not int or cost < 1 or type(limit) is not int or limit < 1:
            raise ValueError('Некорректный бюджет')
        if self.remaining(project, limit, now) < cost:
            raise QuotaExceeded('Локальный дневной бюджет исчерпан')
        self._quota(project, now)['used'] += cost
        self.save()

    def block_quota(self, project):
        self._quota(project)['blocked'] = True
        self.save()
