"""Bounded synchronous runner for explicitly selected fictional runs."""
from datetime import datetime, timezone

from pydantic import ValidationError

from .shadow_models import ShadowDraft, ShadowError, ShadowInput, validate_draft


def _utc_now():
    return datetime.now(timezone.utc)


class ShadowWorker:
    def __init__(self, store, analyzer, run_id, clock=_utc_now):
        self.store = store
        self.analyzer = analyzer
        self.run_id = run_id
        self.clock = clock

    def run_once(self):
        job = self.store.claim_job(self.run_id, now=self.clock())
        if job is None:
            return False
        try:
            try:
                source = ShadowInput.model_validate(job['input'])
            except (ValidationError, ValueError, TypeError):
                raise ShadowError('invalid_input') from None
            # claim_job has already closed its connection before this call.
            output = self.analyzer(source)
            if (type(output) is not tuple or len(output) != 2
                    or not isinstance(output[0], ShadowDraft) or type(output[1]) is not dict):
                raise ShadowError('invalid_model_output')
            draft, metadata = output
            # Recheck even instances: frozen models contain mutable nested lists.
            try:
                draft = ShadowDraft.model_validate(draft.model_dump(mode='json'))
            except (ValidationError, ValueError, TypeError):
                raise ShadowError('invalid_model_output') from None
            validated = validate_draft(source, draft)
            self.store.complete_job(job['id'], job['lease_token'], validated,
                                    metadata, now=self.clock())
        except ShadowError as error:
            self.store.fail_job(job['id'], job['lease_token'], error.code,
                                retryable=error.retryable, now=self.clock())
        except Exception:
            # Neither exception text nor a synthetic silent result is persisted.
            self.store.fail_job(job['id'], job['lease_token'], 'analysis_failed',
                                retryable=True, now=self.clock())
        return True

    def run_until_idle(self):
        claimed = 0
        for _ in range(24):
            if not self.run_once():
                break
            claimed += 1
        return claimed
