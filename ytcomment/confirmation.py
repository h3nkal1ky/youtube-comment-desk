"""Post-publication verification scheduling and YouTube quota reset time.

This module has no GUI or API dependencies. A negative ID lookup immediately
following a successful write is INCONCLUSIVE; it never authorizes a repost.
"""
from datetime import datetime, time as clock_time, timedelta, timezone
import math
import time
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo('America/Los_Angeles')
POSTCHECK_SECONDS = (5, 15, 45, 120)


def next_quota_reset_utc(now=None):
    """Next midnight in Los Angeles, converted to UTC (DST-aware)."""
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError('Timestamp must include a timezone')
    local_date = current.astimezone(PACIFIC).date()
    return datetime.combine(local_date + timedelta(days=1), clock_time.min,
                            tzinfo=PACIFIC).astimezone(timezone.utc)


def quota_reset_countdown(now=None):
    """Return whole seconds to the next Pacific midnight, rounded up."""
    current = now if now is not None else datetime.now(timezone.utc)
    seconds = (next_quota_reset_utc(current) - current).total_seconds()
    return max(0, math.ceil(seconds))


def format_countdown(seconds):
    hours, rest = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(rest, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}'


class PostPublicationSchedule:
    """One bounded series of read-only ID lookups after an approved send.

    Deadlines are 5/15/45/120 seconds after batch completion; slow calls may
    cause a late check but no deadline will trigger a second overlapping task.
    """
    def __init__(self, comment_ids, *, now=None, delays=POSTCHECK_SECONDS):
        if not comment_ids or any(not vid or not cid for vid, cid in comment_ids.items()):
            raise ValueError('Only newly issued saved comment IDs may be checked')
        if not delays or any(x <= 0 for x in delays) or tuple(delays) != tuple(sorted(set(delays))):
            raise ValueError('Check delays must be increasing positive seconds')
        self.targets = dict(comment_ids)
        self.pending = dict(comment_ids)
        self.confirmed = set()
        self.outcomes = {}
        self.started_at = time.monotonic() if now is None else now
        self.delays = tuple(delays)
        self.stage = 0
        self.inflight = set()

    @property
    def finished(self):
        return not self.inflight and (not self.pending or self.stage == len(self.delays))

    def seconds_until_next(self, *, now=None):
        if self.finished or self.inflight:
            return None
        current = time.monotonic() if now is None else now
        return max(0.0, self.started_at + self.delays[self.stage] - current)

    def due(self, *, now=None):
        wait = self.seconds_until_next(now=now)
        return wait is not None and wait <= 0 and not self.inflight

    def begin_round(self, *, now=None):
        if not self.due(now=now):
            raise RuntimeError('Round is not due or another round is in progress')
        self.inflight = set(self.pending)
        self.stage += 1
        return dict(self.pending)

    def complete_round(self, outcomes):
        if not self.inflight:
            raise RuntimeError('No round in progress')
        for vid in self.inflight:
            outcome = outcomes.get(vid, 'error')
            if outcome not in {'found', 'missing', 'error'}:
                outcome = 'error'
            self.outcomes[vid] = outcome
            if outcome == 'found':
                self.pending.pop(vid, None)
                self.confirmed.add(vid)
        self.inflight.clear()

    def fail_round(self):
        if not self.inflight:
            return
        self.complete_round({vid: 'error' for vid in self.inflight})

    @property
    def counts(self):
        return {'sent': len(self.targets), 'confirmed': len(self.confirmed),
                'pending': len(self.pending) if not self.finished else 0,
                'unconfirmed': sum(self.outcomes.get(vid) == 'missing' for vid in self.pending)
                               if self.finished else 0,
                'errors': sum(self.outcomes.get(vid) == 'error' for vid in self.pending)
                          if self.finished else 0}
