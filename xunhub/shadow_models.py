"""Bounded fictional analysis contracts and mechanical evidence checks.

These checks do not establish that every statement in a model summary is true.
No production notification/state logic or network access belongs here.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Annotated, Literal

from pydantic import (AfterValidator, AwareDatetime, BaseModel, ConfigDict,
                      Field, StrictBool, StrictStr, model_validator)


POLICY_VERSION = 'shadow-v1'
SCHEMA_VERSION = '1'
CHINA = timezone(timedelta(hours=8))
SHADOW_ERROR_CODES = frozenset({
    'invalid_input', 'invalid_model_output', 'invalid_evidence', 'deadline_unverified',
    'model_unavailable', 'model_timeout', 'model_http_error', 'model_response_too_large',
    'model_invalid_json', 'model_incomplete', 'model_endpoint_invalid',
    'queue_error', 'analysis_failed', 'stale_lease', 'unknown_suite', 'unknown_sample',
})


class ShadowError(ValueError):
    def __init__(self, code, *, retryable=False):
        self.code = code if type(code) is str and code in SHADOW_ERROR_CODES else 'analysis_failed'
        self.retryable = retryable is True
        super().__init__(self.code)


def _readable(value):
    if any(0xD800 <= ord(c) <= 0xDFFF or ord(c) < 32 and c not in '\r\n\t'
           or ord(c) == 127 for c in value):
        raise ValueError('invalid text')
    if not value.strip():
        raise ValueError('empty text')
    return value


Text = Annotated[StrictStr, AfterValidator(_readable)]


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class ShadowMessage(Contract):
    id: Text = Field(min_length=1, max_length=120)
    source: Text = Field(min_length=1, max_length=120)
    text: Text = Field(min_length=1, max_length=20000)
    original_at: AwareDatetime
    completeness: Literal['full', 'partial', 'unknown', 'notification_only'] = 'full'
    reply_to: Text | None = Field(default=None, max_length=120)


class ShadowInput(Contract):
    target: ShadowMessage
    context: list[ShadowMessage] = Field(default_factory=list, max_length=8)
    now: AwareDatetime
    context_truncated: StrictBool = False

    @model_validator(mode='after')
    def bounded_context(self):
        ids = [self.target.id]
        length = len(self.target.text)
        for message in self.context:
            if (message.source != self.target.source or
                    message.original_at > self.target.original_at):
                raise ValueError('invalid context boundary')
            ids.append(message.id)
            length += len(message.text)
        if len(set(ids)) != len(ids) or length > 20000:
            raise ValueError('input limit')
        return self


class Evidence(Contract):
    message_id: Text = Field(max_length=120)
    quote: Text = Field(max_length=500)


class DeadlineEvidence(Evidence):
    at: AwareDatetime


class ShadowDraft(Contract):
    kind: Literal['irrelevant', 'information', 'action', 'needs_context']
    title: Text = Field(max_length=160)
    summary: Text = Field(max_length=1000)
    evidence: list[Evidence] = Field(min_length=1, max_length=8)
    deadline: DeadlineEvidence | None = None
    immediate: StrictBool = False
    uncertainties: list[Text] = Field(default_factory=list, max_length=8)

    @model_validator(mode='after')
    def bounded_uncertainties(self):
        if any(len(value) > 240 for value in self.uncertainties):
            raise ValueError('uncertainty limit')
        return self


class ValidatedShadow(Contract):
    decision: Literal['silent', 'digest', 'urgent', 'needs_context']
    draft: ShadowDraft
    deadline_at: AwareDatetime | None = None
    validation_notes: list[str] = Field(default_factory=list)


_CLOCK = re.compile(r'(?<![\d:：])([01]?\d|2[0-3])[:：]([0-5]\d)(?:[:：]([0-5]\d))?(?![\d:：])')
_DATE = re.compile(r'(?<!\d)(?:(\d+)[年/\-])?(\d{1,2})[月/\-](\d{1,2})日?(?!\d)')
_RELATIVE = re.compile(r'今天|今日|今晚|明天|明日|后天')
_IMMEDIATE = re.compile(r'正在|立即|立刻|现在|马上')


def _verified_deadline(evidence, target):
    if evidence.message_id != target.id or evidence.quote not in target.text:
        raise ShadowError('deadline_unverified')
    clocks = list(_CLOCK.finditer(evidence.quote))
    if len(clocks) != 1:
        raise ShadowError('deadline_unverified')
    clock = clocks[0]
    before = re.split(r'[，,。;；!！?？\n]', evidence.quote[:clock.start()])[-1]
    after = re.split(r'[，,。;；!！?？\n]', evidence.quote[clock.end():])[0]
    if not (re.search(r'截止|截至|最晚', before) or re.match(r'\s*(?:之?前|截止|结束|关闭)', after)):
        raise ShadowError('deadline_unverified')
    dates = list(_DATE.finditer(before))
    relatives = list(_RELATIVE.finditer(before))
    if len(dates) + len(relatives) != 1:
        raise ShadowError('deadline_unverified')
    anchor_match = (dates or relatives)[0]
    # Only the supported unambiguous date + clock form is confirmed. Do not
    # silently discard a second day choice or reinterpret an unsupported PM cue.
    if '或' in before or before[anchor_match.end():].strip() not in ('', 'T'):
        raise ShadowError('deadline_unverified')
    original = target.original_at.astimezone(CHINA)
    try:
        if dates:
            date = dates[0]
            anchor = datetime(int(date[1]) if date[1] else original.year,
                              int(date[2]), int(date[3]), tzinfo=CHINA)
        else:
            word = relatives[0][0]
            days = 2 if word == '后天' else 1 if word in ('明天', '明日') else 0
            anchor = original + timedelta(days=days)
        value = anchor.replace(hour=int(clock[1]), minute=int(clock[2]),
                               second=int(clock[3] or 0), microsecond=0)
    except ValueError:
        raise ShadowError('deadline_unverified') from None
    if value != evidence.at:
        raise ShadowError('deadline_unverified')
    return value


def validate_draft(input: ShadowInput, draft: ShadowDraft) -> ValidatedShadow:
    messages = {message.id: message for message in [*input.context, input.target]}
    for evidence in draft.evidence:
        source = messages.get(evidence.message_id)
        if source is None or evidence.quote not in source.text:
            raise ShadowError('invalid_evidence')
    own = [evidence for evidence in draft.evidence if evidence.message_id == input.target.id]
    if not own:
        raise ShadowError('invalid_evidence')
    deadline = _verified_deadline(draft.deadline, input.target) if draft.deadline else None
    notes = []
    incomplete = (any(message.completeness != 'full' for message in messages.values()) or input.context_truncated
                  or input.target.original_at > input.now + timedelta(seconds=5))
    if incomplete or draft.kind == 'needs_context':
        notes.append('可见内容或上下文不足，结论需核对')
        return ValidatedShadow(decision='needs_context',
            draft=draft.model_copy(update={'deadline': None}), validation_notes=notes)
    decision = 'silent' if draft.kind == 'irrelevant' else 'digest'
    if draft.kind == 'action':
        if deadline is not None:
            remaining = (deadline - input.now).total_seconds()
            if 0 < remaining <= 1800:
                decision = 'urgent'
            elif remaining <= 0:
                notes.append('此刻已过所引截止时间，仅保留核对')
        elif draft.immediate:
            if any(_IMMEDIATE.search(evidence.quote) for evidence in own):
                decision = 'urgent'
            else:
                decision = 'needs_context'
                notes.append('缺少可核对的即时要求或截止时间')
    return ValidatedShadow(decision=decision, draft=draft,
                           deadline_at=deadline, validation_notes=notes)


def input_fingerprint(value: ShadowInput) -> str:
    encoded = json.dumps(value.model_dump(mode='json'), ensure_ascii=False,
                         sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()
