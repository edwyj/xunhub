"""One local model scheduler for digest batches and optional urgent checks.

Services own durable progress and provider timeouts. This worker serializes
model calls, retries unavailable days and wakes for manual work.
"""
from collections import deque
from datetime import date, datetime, timedelta
import logging
import sqlite3
from threading import Condition, Thread, current_thread
from time import monotonic

from .notice_validity import CHINA
from .local_model_transport import LocalModelTransportError


_POLL_SECONDS = 60
_RETRY_SECONDS = 10 * 60
_URGENT_POLL_SECONDS = 4
_URGENT_RETRY_SECONDS = 30
_URGENT_BURST = 2
_WAIT_HISTORY = timedelta(minutes=10)
_LOGGER = logging.getLogger(__name__)


def _now():
    return datetime.now(CHINA)


def _day(value):
    if type(value) is not str:
        raise ValueError('digest day must be YYYY-MM-DD')
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except ValueError:
        raise ValueError('digest day must be YYYY-MM-DD') from None
    return value


class DigestWorker:
    def __init__(self, digest, *, enabled, hour=None, clock=_now, close_model=None, urgent=None,
                 on_battery=None, refresh_hours=5, battery_policy='keep_running'):
        self.digest, self.enabled, self.hour, self.clock = digest, enabled, hour, clock
        self.close_model = close_model
        self.urgent = urgent if enabled else None
        self._power_check = on_battery
        self._battery_policy = battery_policy
        self._on_battery = on_battery if battery_policy == 'defer_scheduled' else None
        self._battery = False
        self.refresh_hours = refresh_hours
        self._next_due = 0.0
        self._condition = Condition()
        self._pending = deque()
        self._manual_days = set()
        self._states = {}
        self._retry_at = {}
        self._thread = None
        self._stopping = False
        self._recovery_watermark = None
        self._last_wall = self._last_mono = None
        self._digest_spans = deque()
        self.stats = {'digest': {'queue_depth': 0, 'last_queued_at': None, 'last_started_at': None,
                                 'last_finished_at': None, 'last_seconds': None, 'last_outcome': None},
                      'urgent': {'last_started_at': None, 'last_finished_at': None,
                                 'last_seconds': None, 'last_outcome': None},
                      'urgent_wait': {'samples': 0, 'total_seconds': 0.0, 'digest_seconds': 0.0,
                                      'last_total_seconds': None, 'last_digest_seconds': None,
                                      'last_other_seconds': None},
                      'resumed_at': None}

    def _enqueue(self, day):
        if self._states.get(day) == 'running' or monotonic() < self._retry_at.get(day, 0):
            return False
        self.stats['digest']['last_queued_at'] = _now().isoformat()
        self._retry_at.pop(day, None)
        self._states[day] = 'running'
        self._pending.append(day)
        return True

    def request(self, day, *, manual=True):
        """Queue work or make an automatic day waiting for power eligible now."""
        day = _day(day)
        with self._condition:
            if self._stopping or not self.enabled:
                return False
            waiting = manual and self._waiting_for_power(day)
            if not waiting and not self._enqueue(day):
                return False
            if manual:
                self._manual_days.add(day)
            self._condition.notify_all()
            return True

    def set_enabled(self, value):
        """Turn model work on or off; collection and rule reminders are unaffected."""
        with self._condition:
            self.enabled = bool(value)
            if not self.enabled:
                for day in self._pending:
                    self._states.pop(day, None)
                    self._retry_at.pop(day, None)
                self._pending.clear()
                self._manual_days.clear()
            self._condition.notify_all()

    def set_refresh_hours(self, hours):
        """Change how often the current day is refreshed; next run becomes due now."""
        if type(hours) is not int or not 1 <= hours <= 24:
            raise ValueError('refresh_hours')
        with self._condition:
            self.refresh_hours = hours
            self._next_due = 0.0
            self._condition.notify_all()

    def set_battery_policy(self, policy):
        if policy not in ('defer_scheduled', 'keep_running'):
            raise ValueError('battery_policy')
        with self._condition:
            self._battery_policy = policy
            self._on_battery = self._power_check if policy == 'defer_scheduled' else None
            self._battery = False
            self._condition.notify_all()

    def set_urgent(self, value):
        with self._condition:
            self.urgent = value if self.enabled else None
            self._condition.notify_all()

    def _detect_sleep(self, wall=None, mono=None):
        """Record a wall-clock jump (sleep/resume) and drop a dead model child."""
        wall = _now() if wall is None else wall
        mono = monotonic() if mono is None else mono
        previous = (self._last_wall, self._last_mono)
        self._last_wall, self._last_mono = wall, mono
        if previous[0] is None:
            return False
        wall_delta = (wall - previous[0]).total_seconds()
        if wall_delta - (mono - previous[1]) <= 60:
            return False
        with self._condition:
            self.stats['resumed_at'] = wall.isoformat()
        transport = getattr(self.digest, 'transport', None)
        discard = getattr(transport, 'discard_dead_child', None)
        if discard is not None:
            try:
                discard()
            except Exception:
                pass
        return True

    def _waiting_for_power(self, day):
        return self._battery and day not in self._manual_days and day in self._pending

    def status(self, day):
        day = _day(day)
        if not self.enabled:
            return 'disabled'
        with self._condition:
            if self._waiting_for_power(day):
                return 'battery_wait'
            return self._states.get(day)

    def start(self):
        if not self.enabled:
            return
        with self._condition:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._thread = Thread(target=self._run, name='xunhub-local-digest', daemon=True)
            self._thread.start()

    def stop(self):
        """Wake sleepers immediately; an in-flight bounded batch finishes itself.

        A daemon cannot hold up process exit. Keep its thread reference while
        alive so start() cannot create a second caller after this bounded join.
        """
        with self._condition:
            self._stopping = True
            for day in self._pending:
                self._states.pop(day, None)
                self._manual_days.discard(day)
            self._pending.clear()
            self._condition.notify_all()
            thread = self._thread
        if self.close_model is not None:
            self.close_model()
        if thread is not None and thread is not current_thread():
            thread.join(timeout=1)

    def _record(self, kind, started, outcome):
        finished = _now()
        with self._condition:
            entry = self.stats[kind]
            entry['last_started_at'] = started.isoformat()
            entry['last_finished_at'] = finished.isoformat()
            entry['last_seconds'] = round((finished - started).total_seconds(), 3)
            entry['last_outcome'] = outcome
            if kind == 'digest':
                self._digest_spans.append((started, finished))
                while self._digest_spans[0][1] < finished - _WAIT_HISTORY:
                    self._digest_spans.popleft()
                if outcome == 'ok':
                    self.stats['resumed_at'] = None

    def _record_urgent_wait(self, ready_at, started_at):
        total = (started_at - ready_at).total_seconds()
        if total < 0:
            return
        with self._condition:
            overlap = sum(max(0.0, (min(ended, started_at) - max(started, ready_at)).total_seconds())
                          for started, ended in self._digest_spans)
            blocked = min(overlap, total)
            wait = self.stats['urgent_wait']
            wait.update(samples=wait['samples'] + 1,
                        total_seconds=round(wait['total_seconds'] + total, 3),
                        digest_seconds=round(wait['digest_seconds'] + blocked, 3),
                        last_total_seconds=round(total, 3), last_digest_seconds=round(blocked, 3),
                        last_other_seconds=round(total - blocked, 3))

    def _schedule(self, now):
        for day, retry_at in tuple(self._retry_at.items()):
            if now >= retry_at:
                self._enqueue(day)
        local = self.clock().astimezone(CHINA)
        if now >= self._next_due:
            self._enqueue(local.date().isoformat())
        previous = (local.date() - timedelta(days=1)).isoformat()
        marker = self.digest.recovery_marker(previous, local.date().isoformat())
        if marker is not None and (previous, marker) != self._recovery_watermark:
            if self._enqueue(previous):
                self._recovery_watermark = (previous, marker)

    def _ready_day(self):
        if not self._pending:
            return None
        if self._on_battery is not None:
            self._battery = self._on_battery()
        if self._battery:
            return next((day for day in self._pending if day in self._manual_days), None)
        return self._pending[0]

    def _run(self):
        next_poll = next_urgent_poll = urgent_retry_at = 0
        urgent_streak = 0
        while True:
            self._detect_sleep()
            with self._condition:
                if self._stopping:
                    return
                if not self.enabled:
                    next_poll = 0
                    urgent_streak = 0
                    self._condition.wait()
                    continue
                now = monotonic()
                self.stats['digest']['queue_depth'] = len(self._pending)
                if now >= next_poll:
                    next_poll = now + _POLL_SECONDS
                    try:
                        self._schedule(now)
                    except (ValueError, OSError, sqlite3.Error) as error:
                        _LOGGER.warning('Local digest scheduling failed (%s)', type(error).__name__)
                day = self._ready_day()
                urgent_at = max(next_urgent_poll, urgent_retry_at)
                urgent = self.urgent
                if urgent is not None and now >= urgent_at and (urgent_streak < _URGENT_BURST or day is None):
                    day = None
                elif day is not None:
                    self._pending.remove(day)
                else:
                    wake_at = next_poll if self.urgent is None else min(next_poll, urgent_at)
                    self._condition.wait(timeout=max(0, wake_at - monotonic()))
                    continue

            started = _now()
            if day is None:
                try:
                    processed = urgent.run_next()
                    if type(processed) is not bool:
                        raise ValueError('urgent run_next must return bool')
                    if processed and (wait := getattr(urgent, 'last_wait', None)) is not None:
                        self._record_urgent_wait(*wait)
                    self._record('urgent', started, 'ok')
                except Exception as error:
                    code = error.code if isinstance(error, LocalModelTransportError) else type(error).__name__
                    _LOGGER.warning('Local urgent check failed (%s)', code)
                    self._record('urgent', started, code)
                    urgent_streak = 0
                    urgent_retry_at = monotonic() + _URGENT_RETRY_SECONDS
                else:
                    urgent_streak = urgent_streak + 1 if processed else 0
                    next_urgent_poll = 0 if processed else monotonic() + _URGENT_POLL_SECONDS
                continue

            # Check immediately at the next batch boundary unless urgent work is backing off.
            next_urgent_poll = 0
            urgent_streak = 0
            try:
                more = self.digest.run_batch(day)
                if type(more) is not bool:
                    raise ValueError('digest run_batch must return bool')
                self._record('digest', started, 'ok')
            except Exception as error:
                code = error.code if isinstance(error, LocalModelTransportError) else type(error).__name__
                waiting_for_memory = (isinstance(error, LocalModelTransportError)
                                      and error.metadata.get('resource_pressure') is True)
                self._record('digest', started, code)
                if not waiting_for_memory:
                    _LOGGER.warning('Local digest batch failed (%s)', code)
                with self._condition:
                    self._next_due = monotonic() + self.refresh_hours * 3600
                    self._manual_days.discard(day)
                    self._states[day] = 'resource_wait' if waiting_for_memory else 'unavailable'
                    self._retry_at[day] = monotonic() + (_POLL_SECONDS if waiting_for_memory else _RETRY_SECONDS)
            else:
                with self._condition:
                    self._next_due = monotonic() + self.refresh_hours * 3600
                    if more and self.enabled and not self._stopping:
                        # Give another explicitly queued day a turn between
                        # batches while keeping this day's status running.
                        self._pending.append(day)
                    else:
                        self._manual_days.discard(day)
                        self._states.pop(day, None)
