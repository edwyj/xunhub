import json
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator


ROOT = Path(__file__).resolve().parent.parent


class OCRRegion(BaseModel):
    crop: tuple[float, float, float, float]
    window_size: tuple[int, int]

    @model_validator(mode='after')
    def validate_region(self):
        left, top, right, bottom = self.crop
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError('截图区域必须位于窗口内且宽高为正')
        if min(self.window_size) < 100:
            raise ValueError('截图校准窗口尺寸无效')
        return self


class QQBackgroundSettings(BaseModel):
    enabled: bool = False
    url: str = 'ws://127.0.0.1:3101'
    token_file: str = ''
    ssh_destination: str = ''
    ssh_local_port: int = Field(default=3101, ge=1, le=65535)
    ssh_remote_port: int = Field(default=3101, ge=1, le=65535)
    poll_seconds: float = Field(default=30, gt=0, le=300)

    @model_validator(mode='after')
    def validate_endpoint(self):
        endpoint = urlsplit(self.url)
        if (endpoint.scheme not in ('ws', 'wss') or endpoint.hostname not in ('127.0.0.1', 'localhost', '::1')
                or endpoint.query or endpoint.fragment or endpoint.username or endpoint.password):
            raise ValueError('QQ后台仅允许本机回环WS地址')
        if self.ssh_destination and (endpoint.hostname != '127.0.0.1'
                or endpoint.port != self.ssh_local_port):
            raise ValueError('受管隧道须与QQ回环地址端口一致')
        return self


class WechatDatabaseSettings(BaseModel):
    enabled: bool = False
    binding_file: str = ''


class QQDatabaseSettings(BaseModel):
    enabled: bool = False
    account_dir: str = ''
    poll_seconds: float = Field(default=5, ge=1, le=300)


class LocalDigestSettings(BaseModel):
    enabled: bool = False
    urgent_mode: Literal['off', 'observe', 'notify'] = 'off'
    battery_policy: Literal['defer_scheduled', 'keep_running'] = 'keep_running'
    endpoint: str = 'http://127.0.0.1:8146'
    model: str = 'xunhub-qwen-digest'
    refresh_hours: int = Field(default=5, ge=1, le=24, strict=True)
    server_file: str = ''
    model_file: str = ''
    threads: int = Field(default=6, ge=1, le=16, strict=True)
    idle_seconds: int = Field(default=15, ge=5, le=120, strict=True)

    @model_validator(mode='after')
    def validate_endpoint(self):
        from .local_model_transport import LocalModelTransport
        LocalModelTransport(self.endpoint, self.model)
        if bool(self.server_file) != bool(self.model_file):
            raise ValueError('请同时指定 CPU 推理程序和本地模型')
        return self


class MediaSettings(BaseModel):
    enabled: bool = True
    auto_ocr: bool = True
    include_ocr_in_digest: bool = True
    batch_limit: int = Field(default=20, ge=1, le=100)
    interval_seconds: int = Field(default=60, ge=15, le=600)


class ShadowSettings(BaseModel):
    # This optional development feature must never silently coerce 'yes' into enabled.
    enabled: bool = Field(default=False, strict=True)


class Settings(BaseModel):
    qq_account_id: str = ''
    qq_groups: dict[str, str] = Field(default_factory=dict)
    qq_group_names: list[str] = Field(default_factory=list)
    wechat_chats: list[str] = Field(default_factory=list)
    window_titles: dict[str, dict[str, str]] = Field(default_factory=dict)
    wechat_ocr_regions: dict[str, OCRRegion] = Field(default_factory=dict)
    onebot_secret: str = ''
    qq_background: QQBackgroundSettings = Field(default_factory=QQBackgroundSettings)
    qq_database: QQDatabaseSettings = Field(default_factory=QQDatabaseSettings)
    wechat_database: WechatDatabaseSettings = Field(default_factory=WechatDatabaseSettings)
    local_digest: LocalDigestSettings = Field(default_factory=LocalDigestSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)
    shadow: ShadowSettings = Field(default_factory=ShadowSettings)

    @model_validator(mode='after')
    def validate_background(self):
        if self.qq_database.enabled:
            if self.qq_background.enabled:
                raise ValueError('QQ数据库与旧后台不能同时启用')
            if (not self.qq_account_id.isdecimal()
                    or any(not key.isdecimal() for key in self.qq_groups)):
                raise ValueError('QQ数据库需要明确账号，有预设群时须使用群号')
            if (not self.qq_database.account_dir.strip()
                    or Path(self.qq_database.account_dir).name != self.qq_account_id):
                raise ValueError('QQ数据库目录必须绑定明确账号')
        if self.qq_background.enabled and (not self.qq_account_id.isdecimal()
                or not (self.qq_groups or self.qq_group_names)):
            raise ValueError('启用QQ后台需要明确账号与选定群')
        if self.wechat_database.enabled and not self.wechat_database.binding_file.strip():
            raise ValueError('启用微信后台需要本地绑定文件')
        return self

    @classmethod
    def load(cls, path=None):
        file = Path(path) if path else ROOT / 'config' / 'local.json'
        data = json.loads(file.read_text(encoding='utf-8-sig')) if file.exists() else {}
        data['onebot_secret'] = os.environ.get('XUNHUB_ONEBOT_SECRET', '')
        for section, field in [('qq_background', 'token_file'), ('wechat_database', 'binding_file'),
                               ('local_digest', 'server_file'), ('local_digest', 'model_file')]:
            if isinstance(data.get(section), dict) and data[section].get(field):
                private = Path(data[section][field]).expanduser()
                data[section][field] = str((file.resolve().parent / private).resolve())
        if isinstance(data.get('qq_database'), dict) and data['qq_database'].get('account_dir'):
            private = Path(data['qq_database']['account_dir']).expanduser()
            data['qq_database']['account_dir'] = str((file.resolve().parent / private).resolve())
        return cls.model_validate(data)
