"""Fast preflight and direct-ID verification of comments created by the app."""
from .api import ApiError, ApiProtocolError, ApiTransportError
from .scanner import StopRequested
from .storage import QuotaExceeded

from .limits import GLOBAL_ERRORS

class Verification:
    def _verification_result(self, row, status, code, fatal=False, confirmed_missing=False):
        """Persist a verification result separately from the historic write result."""
        if status == 'existing':
            self.state.mark_verified(row['channel_id'], row['video_id'], 'sent', 'commentVerified')
            self.state.note_verification(row['channel_id'], row['video_id'], 'found', code)
        elif status == 'unknown':
            self.state.mark_verified(row['channel_id'], row['video_id'], 'unknown', code)
            check_status = 'missing' if code == 'commentNotFound' else 'error'
            self.state.note_verification(row['channel_id'], row['video_id'], check_status, code, confirmed_missing=confirmed_missing)
        else:
            # An API/network error must never rewrite a successful publication to "deleted".
            self.state.note_verification(row['channel_id'], row['video_id'], 'error', code)
        return status, code, fatal

    def _verify_saved_id(self, row, persist=True):
        """Look up only the saved ID of a top-level comment made by this program.

        The comments.list resource does NOT have snippet.videoId (as documented
        in the official YouTube API). The video association comes from the
        validated commentThreads.insert response stored when it was published.
        If the server explicitly includes videoId, still validate it.
        """
        result = (lambda status, code, fatal=False: self._verification_result(row, status, code, fatal)) if persist else (lambda status, code, fatal=False: (status, code, fatal))
        try:
            item = self._read(1, self.api.comment_by_id, row['comment_id'])
        except QuotaExceeded:
            return result('unchecked', 'quotaBudget', True)
        except StopRequested:
            return result('unchecked', 'cancelled', True)
        except ApiError as exc:
            if exc.status == 404 and exc.reason == 'commentNotFound':
                return result('unknown', 'commentNotFound')
            return result('unchecked', exc.reason, exc.reason in GLOBAL_ERRORS or exc.status in {401, 429})
        except (ApiTransportError, ApiProtocolError):
            return result('unchecked', 'networkError')
        if item is None:
            return result('unknown', 'commentNotFound')
        if not isinstance(item, dict) or item.get('id') != row['comment_id']:
            return result('unknown', 'commentIdentityMismatch')
        snippet = item.get('snippet')
        if not isinstance(snippet, dict):
            return result('unchecked', 'commentDetailMissing')
        author = snippet.get('authorChannelId')
        author = author.get('value') if isinstance(author, dict) else None
        if not isinstance(author, str) or not author:
            return result('unchecked', 'commentDetailMissing')
        # A stored top-level comment cannot turn into a reply.
        if author != row['channel_id'] or 'parentId' in snippet:
            return result('unknown', 'commentIdentityMismatch')
        # Not a required property of a comment resource; check if supplied only.
        if 'videoId' in snippet and snippet['videoId'] != row['video_id']:
            return result('unknown', 'commentIdentityMismatch')
        return result('existing', 'commentVerified')

    def verify_history(self, attempts=3, retry_delay=0.5, video_ids=None, *, preserve_sent_on_missing=False):
        """Check all saved comment IDs from the authorized channel.

        Missing responses and transient errors are retried, but NEVER cause
        an automatic repost. Persist only the final decision for each row.
        A mix of missing and failed attempts remains inconclusive.
        """
        if type(attempts) is not int or not 1 <= attempts <= 5:
            raise ValueError('Количество попыток: от 1 до 5')
        if not 0 <= retry_delay <= 10:
            raise ValueError('Задержка между проверками: 0–10 секунд')
        if self.channel is None:
            self.connect()
        summary = {'checked': 0, 'found': 0, 'unconfirmed': 0, 'error': 0}
        diagnostics = {'attempts': 0, 'total': 0, 'stopped': False}
        # GUI uses these read-only probe outcomes to schedule delayed checks.
        self.history_outcomes = {}
        target_ids = set(video_ids) if video_ids is not None else None
        rows = [dict(r) for r in self.state.records.values()
                if r['channel_id'] == self.channel.id and r.get('comment_id')
                and r['status'] in {'sent', 'unknown'}
                and (target_ids is None or r['video_id'] in target_ids)]
        diagnostics['total'] = len(rows)
        for row in rows:
            if self.stop.is_set():
                diagnostics['stopped'] = True
                break
            summary['checked'] += 1
            codes, final, final_fatal = [], None, False
            for number in range(1, attempts + 1):
                if self.stop.is_set():
                    diagnostics['stopped'] = True
                    final = ('unchecked', 'cancelled', True)
                    break
                self.emit(row['video_id'], 'checking', f'ID: попытка {number}/{attempts}')
                status, code, fatal = self._verify_saved_id(row, persist=False)
                diagnostics['attempts'] += 1
                codes.append((status, code))
                final = (status, code, fatal)
                final_fatal = fatal
                if status == 'existing' or fatal:
                    break
                if number < attempts and retry_delay:
                    if self.stop.wait(retry_delay):
                        diagnostics['stopped'] = True
                        final = ('unchecked', 'cancelled', True)
                        break
            if not final:
                final = ('unchecked', 'cancelled', True)
            # A failed API request cannot confirm absence of the comment.
            # Identity mismatch is also inconclusive for deletion purposes.
            if final[0] != 'existing':
                observed = {status for status, _ in codes}
                if 'unchecked' in observed or final[1] == 'cancelled':
                    error_code = next((code for status, code in reversed(codes)
                                       if status == 'unchecked'), final[1])
                    final = ('unchecked', error_code, final[2])
                elif any(code != 'commentNotFound' for status, code in codes):
                    final = ('unknown', 'commentIdentityMismatch', final[2])
                # Only repeated, consistent not-found responses are labelled
                # 'not found by API'; this does not prove actual deletion.
            # Two or more independent API not-found responses may be obtained
            # during THIS verification call; no arbitrary 10-minute delay.
            confirmed_missing = (final[0] == 'unknown' and final[1] == 'commentNotFound'
                                 and sum(s == 'unknown' and c == 'commentNotFound'
                                         for s, c in codes) >= 2)
            if preserve_sent_on_missing and final[0] != 'existing':
                # Immediately after a successful INSERT, a missing ID may be
                # a YouTube indexing delay. Preserve the saved successful
                # write and never authorize recovery based on these probes.
                status, code, fatal = final
            else:
                status, code, fatal = self._verification_result(row, *final,
                                                               confirmed_missing=confirmed_missing)
            outcome = ('found' if status == 'existing' else
                       'missing' if status == 'unknown' and code == 'commentNotFound' else 'error')
            self.history_outcomes[row['video_id']] = outcome
            self.emit(row['video_id'], status, code)
            if status == 'existing':
                summary['found'] += 1
            elif status == 'unknown':
                summary['unconfirmed'] += 1
            else:
                summary['error'] += 1
            if fatal or final_fatal:
                diagnostics['stopped'] = True
                break
        self.api.persist_credentials()
        self.history_diagnostics = diagnostics
        return summary

