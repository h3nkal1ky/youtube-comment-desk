"""Fast preflight and direct-ID verification of comments created by the app."""
import math
import threading
import time
from dataclasses import dataclass
from .api import ApiError, ApiProtocolError, ApiTransportError, Channel
from .models import CHANNEL_ID, COMMENT_ID, Job, validate_jobs
from .scanner import ScanIncomplete, StopRequested
from .storage import QuotaExceeded

from .limits import QUOTA_ERRORS, GLOBAL_ERRORS
from .verification import Verification
UNAVAILABLE = {'videoNotFound', 'channelNotFound', 'commentsDisabled'}
FOUND_CODES = {'foundOnYouTube', 'foundReplyOnYouTube', 'commentVerified'}
STATUS_LABELS = {'pending': 'Ожидает проверки', 'checking': 'Проверяется', 'ready': 'Готов к отправке',
                'existing': 'Найден на YouTube по ID', 'sent': 'Отправлен · в истории',
                'unknown': 'Требуется проверка', 'inflight': 'Отправляется', 'unavailable': 'Видео недоступно',
                'restricted': 'Ограничения видео', 'unchecked': 'Не удалось проверить',
                'blocked': 'В чёрном списке', 'failed': 'Ошибка отправки', 'cancelled': 'Остановлено', 'recovery_hold': 'Требуется ручная сверка'}
REASONS = {
    'noLocalHistory': 'В истории нет отправок под этим видео (внешние комментарии не проверяются)',
    'commentVerified': 'YouTube вернул сохранённый комментарий по ID; публичная видимость не гарантирована',
    'commentNotFound': 'YouTube не нашёл сохранённый ID; повтор возможен только после проверок и подтверждения пакета',
    'commentIdentityMismatch': 'Ответ YouTube не совпал с сохранённым ID / видео / каналом',
    'commentDetailMissing': 'YouTube не вернул достаточных данных о комментарии',
    'invalidCommentResponse': 'YouTube вернул некорректный ответ для ID комментария',
    'foundOnYouTube': 'Найден ваш комментарий на YouTube', 'foundReplyOnYouTube': 'Найден ваш ответ на YouTube',
    'videoUnavailable': 'Видео удалено, скрыто или недоступно через API', 'channelUnavailable': 'Канал владельца не найден',
    'commentsDisabled': 'Комментарии отключены', 'videoNotFound': 'Видео не найдено', 'channelNotFound': 'Канал не найден',
    'privateVideo': 'Видео закрытое', 'uploadUnavailable': 'Видео удалено или не обработано',
    'madeForKids': 'Видео отмечено «для детей»', 'ageRestricted': 'Возрастное ограничение',
    'regionalRestriction': 'Есть региональные ограничения; доступность для вашего региона не подтверждена',
    'forbidden': 'Недостаточно прав доступа', 'pageLimit': 'Достигнут лимит страниц: поиск не окончен',
    'quotaBudget': 'Не хватило локального бюджета API', 'quotaExceeded': 'Google сообщил об исчерпании квоты',
    'authorUnknown': 'API не сообщил ID автора одного из комментариев', 'networkError': 'Ошибка сети во время проверки',
    'incompleteReplies': 'Не удалось получить все заявленные ответы', 'incompletePages': 'API вернул неполную выдачу',
    'paginationLoop': 'Некорректная последовательность страниц', 'cancelled': 'Проверка остановлена пользователем',
    'batchStopped': 'Пакет остановлен: видео не проверено', 'localHistory': 'Уже отмечено в истории этого канала',
    'networkOrResponseError': 'Результат отправки неизвестен', 'accountChanged': 'Изменился канал авторизации',
    'interrupted': 'Предыдущая отправка прервана; сначала нужна ручная сверка',
    'processingFailure': 'YouTube не подтвердил обработку отправки; сначала нужна ручная сверка',
    'postcheckPending': 'Отправка сохранена. Подтверждение ID через API ещё не получено; повторной публикации не было',
    'missingVideoMetadata': 'API не вернул все данные для проверки видео',
    'invalidVideo': 'Некорректные данные видео в ответе API', 'invalidOwner': 'Не удалось подтвердить канал владельца',
    'recoveryInterrupted': 'Предыдущий допуск к восстановлению уже использован; нужна ручная сверка после прерывания',
    'malformedPage': 'Некорректная страница комментариев', 'invalidPageToken': 'Некорректный указатель следующей страницы',
    'malformedComment': 'API вернул неполный комментарий', 'invalidCommentId': 'API не сообщил корректный ID комментария',
    'duplicatePageItem': 'Комментарии повторяются на страницах; полнота поиска не подтверждена',
    'inconsistentRescan': 'Повторная проверка не подтвердила ранее найденные ветки комментариев',
    'malformedThread': 'API вернул неполную ветку комментариев', 'duplicateThread': 'Повторяющиеся ветки комментариев даже после повторной проверки',
    'wrongVideo': 'В ответе API указано другое видео', 'wrongReplyParent': 'Ответ относится к другой ветке комментариев',
    'unknownReplyCount': 'API не сообщил число ответов', 'missingItems': 'API не вернул список результатов',
    'invalidResponse': 'Некорректный ответ API', 'missingCommentId': 'YouTube не подтвердил ID опубликованного комментария',
    'rateLimitExceeded': 'Google ограничил частоту запросов', 'userRateLimitExceeded': 'Google ограничил частоту запросов аккаунта',
    'authError': 'Нужно заново войти в Google', 'ineligibleAccount': 'Этот аккаунт не может публиковать комментарии через API',
    'dailyLimitExceeded': 'Исчерпан дневной лимит Google', 'dailyLimitExceededUnreg': 'Исчерпан дневной лимит Google',
    'backendError': 'Ошибка сервера YouTube', 'commentTextRequired': 'YouTube отклонил пустой текст',
    'commentTextTooLong': 'YouTube отклонил слишком длинный текст', 'commentTextInvalid': 'YouTube отклонил текст комментария',
}


def reason_text(code):
    return REASONS.get(code, code)


def history_status(row):
    return 'existing' if row['status'] == 'sent' and row.get('code') in FOUND_CODES else row['status']


@dataclass(frozen=True)
class Prepared:
    job: Job
    status: str
    title: str = ''
    owner: str = ''
    code: str = ''
    pages: int = 0
    fatal: bool = False


@dataclass(frozen=True)
class Batch:
    channel: Channel
    items: tuple
    checked_at: float
    interrupted: bool = False

    @property
    def ready(self):
        return () if self.interrupted else tuple(i for i in self.items if i.status == 'ready')


class Engine(Verification):
    def __init__(self, state, api, limit=10000, delay=5, emit=None, stop=None, max_scan_pages=500):
        if type(limit) is not int or limit < 1:
            raise ValueError('Бюджет должен быть положительным целым числом')
        if not math.isfinite(delay) or not 0 <= delay <= 3600:
            raise ValueError('Пауза: от 0 до 3600 секунд')
        if type(max_scan_pages) is not int or not 1 <= max_scan_pages <= 10000:
            raise ValueError('Лимит поиска: от 1 до 10 000 страниц на видео')
        self.state, self.api, self.limit, self.delay = state, api, limit, delay
        self.emit, self.stop = emit or (lambda *args: None), stop or threading.Event()
        self.max_scan_pages, self.channel, self._batch = max_scan_pages, None, None
        self.allowed_retries = set()  # In-memory only: never persisted across a crash
        self.profile_id = 'legacy'

    def _read(self, cost, method, *args):
        if self.stop.is_set():
            raise StopRequested()
        self.state.spend(self.api.project, cost, self.limit)
        try:
            return method(*args)
        except ApiError as exc:
            self.state.event('api_error', code=exc.reason)
            self.state.save()
            if exc.reason in QUOTA_ERRORS:
                self.state.block_quota(self.api.project)
            raise
        except (ApiTransportError, ApiProtocolError):
            self.state.event('api_error', code='readFailed')
            self.state.save()
            raise

    def connect(self):
        self.channel = self._read(1, self.api.channel)
        self.api.persist_credentials()
        return self.channel

    def _local(self, job):
        row = self.state.get(self.channel.id, job.video_id)
        if row and row['status'] in {'sent', 'unknown', 'inflight'}:
            return Prepared(job, history_status(row), code=row['code'] or 'localHistory')
        # When there is NO active record with a newly confirmed comment ID,
        # any archived retry must keep the video blocked after a crash.
        # A later successful publication is tracked by its NEW active ID and
        # may be considered for another separately approved batch.
        retry_key = (self.channel.id, job.video_id)
        if retry_key not in self.allowed_retries and any(
                a.get('channel_id') == retry_key[0] and a.get('video_id') == retry_key[1]
                and a.get('archive_reason') == 'user_authorized_retry'
                for a in self.state.archived_records):
            return Prepared(job, 'recovery_hold', code='recoveryInterrupted')
        if job.video_id in self.state.blacklist_for(self.channel.id, self.profile_id)['videos']:
            return Prepared(job, 'blocked')
        return None

    @staticmethod
    def _metadata(video, video_id):
        if not isinstance(video, dict) or video.get('id') != video_id:
            raise ScanIncomplete('invalidVideo')
        snippet, status = video.get('snippet'), video.get('status')
        if not isinstance(snippet, dict) or not isinstance(status, dict):
            raise ScanIncomplete('missingVideoMetadata')
        owner, title = snippet.get('channelId'), snippet.get('title')
        if not isinstance(owner, str) or not CHANNEL_ID.fullmatch(owner) or not isinstance(title, str):
            raise ScanIncomplete('missingVideoMetadata')
        details = video.get('contentDetails')
        if (not isinstance(details, dict) or status.get('privacyStatus') not in {'public', 'unlisted', 'private'}
                or ('madeForKids' in status and type(status['madeForKids']) is not bool)):
            raise ScanIncomplete('missingVideoMetadata')
        restrictions, rating = details.get('regionRestriction', {}), details.get('contentRating', {})
        if not isinstance(restrictions, dict) or not isinstance(rating, dict):
            raise ScanIncomplete('missingVideoMetadata')
        code = ''
        if status.get('privacyStatus') == 'private':
            code = 'privateVideo'
        elif status.get('uploadStatus') not in {'processed', 'uploaded'}:
            code = 'uploadUnavailable'
        elif status.get('madeForKids') is True:
            code = 'madeForKids'
        elif rating.get('ytRating') == 'ytAgeRestricted':
            code = 'ageRestricted'
        elif restrictions:  # Do not guess the effective country of the OAuth user.
            code = 'regionalRestriction'
        return owner, title, code

    def inspect(self, job):
        row = self.state.get(self.channel.id, job.video_id)
        # For a previously recorded publication, check only its own comment ID.
        if row and row['status'] in {'sent', 'unknown'} and row.get('comment_id'):
            self.emit(job.video_id, 'checking', 'Проверка сохранённого ID комментария')
            # A missing ID is rechecked immediately, in this preflight.
            # This is the only intentional change to the old checking policy:
            # no 10-minute timer; two consistent API misses, no auto-post.
            status, code, fatal = self._verify_saved_id(row, persist=False)
            confirmed_missing = False
            if status == 'unknown' and code == 'commentNotFound' and not fatal:
                self.emit(job.video_id, 'checking', 'ID не найден; немедленная повторная проверка')
                again_status, again_code, again_fatal = self._verify_saved_id(row, persist=False)
                confirmed_missing = (again_status == 'unknown' and again_code == 'commentNotFound'
                                     and not again_fatal)
                status, code, fatal = again_status, again_code, again_fatal
            status, code, fatal = self._verification_result(row, status, code, fatal,
                                                           confirmed_missing=confirmed_missing)
            return Prepared(job, status, code=code, fatal=fatal)
        local = self._local(job)
        if local:
            return local
        title, owner = '', ''
        self.emit(job.video_id, 'checking', 'Проверка доступности видео')
        try:
            video = self._read(1, self.api.video, job.video_id)
            if video is None:
                return Prepared(job, 'unavailable', code='videoUnavailable')
            owner, title, restriction = self._metadata(video, job.video_id)
            if owner in self.state.blacklist_for(self.channel.id, self.profile_id)['channels']:
                return Prepared(job, 'blocked', title, owner)
            if restriction:
                return Prepared(job, 'restricted', title, owner, restriction)
            exists = self._read(1, self.api.owner_exists, owner)
            if exists is False:
                return Prepared(job, 'unavailable', title, owner, 'channelUnavailable')
            if exists is not True:
                return Prepared(job, 'unchecked', title, owner, 'invalidOwner')
            # The user explicitly confirmed no comments are posted outside this app.
            # Do NOT claim we queried YouTube and proved no old comment exists.
            return Prepared(job, 'ready', title, owner, 'noLocalHistory')
        except StopRequested:
            return Prepared(job, 'unchecked', title, owner, 'cancelled', fatal=True)
        except QuotaExceeded:
            return Prepared(job, 'unchecked', title, owner, 'quotaBudget', fatal=True)
        except ApiError as exc:
            status = 'unavailable' if exc.reason in UNAVAILABLE else 'restricted' if exc.reason == 'forbidden' else 'unchecked'
            return Prepared(job, status, title, owner, exc.reason,
                            fatal=exc.reason in GLOBAL_ERRORS or exc.status in {401, 429})
        except (ScanIncomplete, ApiProtocolError) as exc:
            return Prepared(job, 'unchecked', title, owner, str(exc))
        except ApiTransportError:
            return Prepared(job, 'unchecked', title, owner, 'networkError')

    def _report(self, item):
        self.state.event('check', item.job.video_id, item.code or item.status)
        self.state.save()
        self.emit(item.job.video_id, item.status, item.code)

    def preflight(self, jobs):
        validate_jobs(jobs)
        self._batch = None
        if self.channel is None:
            self.connect()
        items, interrupted = [], False
        for job in jobs:
            item = Prepared(job, 'unchecked', code='batchStopped') if interrupted else self.inspect(job)
            self._report(item)
            items.append(item)
            interrupted = interrupted or item.fatal or self.stop.is_set()
        self.api.persist_credentials()
        self._batch = Batch(self.channel, tuple(items), time.monotonic(), interrupted)
        return self._batch

    def _publish_blocker(self, prepared):
        """Offline fail-closed checks for a previously scanned ready item."""
        local = self._local(prepared.job)
        if local is not None:
            return local
        if prepared.owner in self.state.blacklist_for(self.channel.id, self.profile_id)['channels']:
            return Prepared(prepared.job, 'blocked', prepared.title, prepared.owner)
        return None

    def publish(self, batch):
        if batch is not self._batch or batch.channel != self.channel or batch.interrupted:
            raise ValueError('Нужны новая проверка и подтверждение этого плана')
        self._batch = None
        if time.monotonic() - batch.checked_at > 600:
            raise ValueError('Проверка старше 10 минут; проверьте план заново')
        if self.stop.is_set() or not batch.ready:
            return 0
        # First publication is authorized by absence of this video in local history;
        # known comment IDs were already checked directly in preflight.
        eligible = sum(self._publish_blocker(item) is None for item in batch.ready)
        if eligible and self.state.remaining(self.api.project, self.limit) < eligible * 50 + 1:
            raise QuotaExceeded('Бюджета недостаточно для проверки канала и публикаций пакета')
        if not eligible:
            for item in batch.ready:
                self._report(self._publish_blocker(item))
            return 0
        current = self._read(1, self.api.channel)
        if current.id != batch.channel.id:
            raise ValueError('Изменился канал авторизации. Отправка отменена.')
        attempted = 0
        for prepared in batch.ready:
            if self.stop.is_set():
                break
            if attempted and self.stop.wait(self.delay):
                break
            # Recheck history and blacklist before sending; never retry ambiguous writes.
            blocker = self._publish_blocker(prepared)
            if blocker is not None:
                self._report(blocker)
                continue
            if self.stop.is_set():
                break
            item = prepared
            try:
                self.state.spend(self.api.project, 50, self.limit)
            except QuotaExceeded:
                self._report(Prepared(item.job, 'unchecked', code='quotaBudget', fatal=True))
                break
            self.state.record(self.channel.id, item.job.video_id, 'inflight')
            self.emit(item.job.video_id, 'inflight', '')
            attempted += 1
            try:
                response = self.api.insert(item.job.video_id, item.job.comment, item.owner)
                comment_id = response.get('snippet', {}).get('topLevelComment', {}).get('id')
                if not isinstance(comment_id, str) or not COMMENT_ID.fullmatch(comment_id):
                    raise ApiProtocolError('missingCommentId')
            except ApiError as exc:
                ambiguous = exc.status >= 500 or exc.status == 408 or exc.reason == 'processingFailure'
                status = 'unknown' if ambiguous else 'failed'
                self.state.record(self.channel.id, item.job.video_id, status, code=exc.reason)
                self.emit(item.job.video_id, status, exc.reason)
                if exc.reason in QUOTA_ERRORS:
                    self.state.block_quota(self.api.project)
                if ambiguous or exc.reason in GLOBAL_ERRORS | {'forbidden'} or exc.status in {401, 429}:
                    break
            except Exception:
                self.state.record(self.channel.id, item.job.video_id, 'unknown', code='networkOrResponseError')
                self.emit(item.job.video_id, 'unknown', 'networkOrResponseError')
                break
            else:
                self.state.record(self.channel.id, item.job.video_id, 'sent', comment_id,
                                  comment_text=item.job.comment)
                self.emit(item.job.video_id, 'sent', '')
        self.api.persist_credentials()
        return attempted
