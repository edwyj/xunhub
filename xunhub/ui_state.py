"""Small, per-data-directory UI state shared by the desktop and web layers."""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path

_DEFAULT = {
    'version': 1,
    'sources_intro_shown': True,
    'onboarding': {'status': 'done', 'step': 0},
}
_STATUSES = ('pending', 'paused', 'skipped', 'done')


def _valid_int(value, minimum, maximum):
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum


class UiStateStore:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / 'ui-state.json'
        # FastAPI runs sync endpoints in a thread pool: two requests can load the
        # same snapshot and replace the file with different halves merged in.
        # The re-entrant lock also keeps a GET from reading while a replace is
        # in progress on Windows.
        self._lock = threading.RLock()

    def load(self):
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError):
                return copy.deepcopy(_DEFAULT)
            return self._normalise(data)

    def update(self, patch):
        if not isinstance(patch, dict):
            raise ValueError('ui_state_invalid')
        # Hold the lock across read, merge and write so a concurrent update of
        # the other field cannot be overwritten by an older snapshot.
        with self._lock:
            state = self.load()
            if 'sources_intro_shown' in patch:
                value = patch['sources_intro_shown']
                if not isinstance(value, bool):
                    raise ValueError('ui_state_invalid')
                state['sources_intro_shown'] = value
            if 'onboarding' in patch:
                state['onboarding'] = self._normalise_onboarding(patch['onboarding'])
            self._write(state)
            return state

    def _normalise(self, data):
        state = copy.deepcopy(_DEFAULT)
        if not isinstance(data, dict):
            return state
        shown = data.get('sources_intro_shown')
        if isinstance(shown, bool):
            state['sources_intro_shown'] = shown
        try:
            state['onboarding'] = self._normalise_onboarding(data.get('onboarding'))
        except ValueError:
            pass
        return state

    @staticmethod
    def _normalise_onboarding(value):
        if not isinstance(value, dict):
            raise ValueError('ui_state_invalid')
        status = value.get('status')
        step = value.get('step')
        if status not in _STATUSES or not _valid_int(step, 0, 5):
            raise ValueError('ui_state_invalid')
        return {'status': status, 'step': step}

    def _write(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix='ui-state-', suffix='.tmp', dir=self.path.parent)
        os.close(descriptor)
        temporary = Path(name)
        try:
            temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
