import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

_SEPARATOR = re.compile(r'[\\/:*?"<>|\x00]')
MISSED_SOURCE_PREFIX = 'manual-missed:'


class MediaRef(BaseModel):
    """A strict reference to one locally stored image; resolved only at read time."""
    kind: Literal['image'] = 'image'
    platform: Literal['qq', 'wechat']
    md5: str = Field(pattern=r'^[0-9a-f]{32}$')
    container: str = Field(default='', pattern=r'^(?:[0-9a-f]{32})?$')
    length: int | None = Field(default=None, ge=0, le=64 * 1024 * 1024)
    file_name: str = Field(default='', max_length=120)

    @field_validator('md5', mode='before')
    @classmethod
    def _lower_md5(cls, value):
        return value.lower() if isinstance(value, str) else value

    @field_validator('file_name')
    @classmethod
    def _plain_file_name(cls, value):
        if not value:
            return value
        if (value in ('.', '..') or not re.fullmatch(r'[0-9A-Za-z_.-]{1,120}', value)
                or _SEPARATOR.search(value)):
            raise ValueError('file_name 必须是单个文件名')
        return value


class Attachment(BaseModel):
    kind: Literal['image', 'file', 'video', 'audio', 'forward', 'other'] = 'file'
    name: str = Field(default='未命名附件', max_length=240)
    status: Literal['card_only', 'available', 'unparsed'] = 'card_only'
    media: MediaRef | None = None


class IncomingEvent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    platform: Literal['wechat', 'qq', 'dingtalk', 'manual']
    source_id: str = Field(min_length=1, max_length=200)
    source_name: str = Field(min_length=1, max_length=120)
    message_id: str | None = Field(default=None, min_length=1, max_length=200)
    sender: str = Field(default='未知发送人', max_length=120)
    content: str = Field(default='', max_length=20000)
    original_timestamp: AwareDatetime | None = None
    observed_at: AwareDatetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    capture_method: Literal['manual', 'onebot', 'wechat_ui', 'wechat_ocr', 'wechat_db', 'qq_db', 'qq_ui', 'notification', 'demo'] = 'manual'
    completeness: Literal['full', 'partial', 'notification_only', 'unknown'] = 'unknown'
    attachments: list[Attachment] = Field(default_factory=list, max_length=30)
    reply_to: str | None = Field(default=None, max_length=200)
    raw: dict[str, Any] = Field(default_factory=dict)

    @field_validator('source_id', 'source_name')
    @classmethod
    def trim_required(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('来源不能为空')
        return value


class Candidate(BaseModel):
    fingerprint: str = ''
    title: str
    summary: str
    priority: Literal['immediate', 'digest']
    deadline: str | None = None
    deadline_note: str = ''
    uncertainties: list[str] = Field(default_factory=list)
    evidence: str
