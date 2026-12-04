"""Conservative rule baseline. No external requests or inferred completion."""
import hashlib
import re
from datetime import datetime, timedelta, timezone

from .models import Candidate, IncomingEvent, MISSED_SOURCE_PREFIX
from .notice_intent import classify_notice
from .notice_validity import (
    LOCAL_DATABASE_METHODS, NATIVE_METHODS, qq_automatic_text, temporal_validity, wechat_automatic_text,
)
from .wechat_display import wechat_non_attachment_type

CHINA = timezone(timedelta(hours=8))
SIGNAL = re.compile(r'通知|签到|打卡|截止|提交|报名|缴费|考试|调课|停课|变更|更正|取消|上交|填报|材料|务必|讲座')
CLOCK = re.compile(r'(?<!\d)([01]?\d|2[0-3])(?:[:：]([0-5]\d)|点(?:([0-5]?\d)分?)?)(?!\d)')
DATE = re.compile(r'(?:(20\d{2})[年/\-])?(\d{1,2})[月/\-](\d{1,2})日?')


def analyze(event: IncomingEvent) -> Candidate | None:
    if event.capture_method == 'manual' and event.source_id.startswith(MISSED_SOURCE_PREFIX):
        return None  # A report about a missed message is separate from live reminders.
    if (event.capture_method == 'wechat_db'
            and wechat_non_attachment_type(event.raw.get('local_type'), event.content)):
        # Sticker/pat/system metadata is not a task instruction.
        return None
    text = event.content.strip()
    window_observation = event.capture_method in ('qq_ui', 'wechat_ui', 'wechat_ocr')
    if not SIGNAL.search(text) and not event.attachments:
        return None
    intent = classify_notice(text)
    if intent.kind == 'feedback' and intent.reason == 'completed':
        return None
    issues = ['规则识别的候选，请核对原文和适用人群']
    if event.completeness != 'full':
        issues.append('当前消息可能不完整，需核对原文')
    if event.attachments:
        issues.append('附件尚未解析，要求和截止时间可能藏在附件中')
    if intent.kind == 'change' or re.search(r'取消|更正|改为|改到|延长|延期|可能|待定', text):
        issues.append('通知可能涉及取消或变更，需核对有效要求')
    clocks = list(CLOCK.finditer(text))
    deadline = None
    note = ''
    if len(clocks) > 1:
        issues.append('原文有多个时间，未自动确定截止时间')
    elif clocks:
        clock = clocks[0]
        hour = int(clock[1])
        minute = int(clock[2] or clock[3] or 0)
        if re.search(r'下午|晚上|今晚|晚间', text[:clock.start()]) and 1 <= hour <= 11:
            hour += 12
        original = event.original_timestamp.astimezone(CHINA) if event.original_timestamp else None
        # Bind date and role to the clock's own clause, not the first date in a notice.
        before = re.split(r'[，,。;；!！?？\n]', text[:clock.start()])[-1]
        after = re.split(r'[，,。;；!！?？\n]', text[clock.end():])[0]
        dates = list(DATE.finditer(before))
        relatives = list(re.finditer(r'今天|今日|今晚|明天|明日|后天', before))
        match = dates[-1] if dates else None
        relative = relatives[-1] if relatives else None
        is_cutoff = bool(re.match(r'\s*(?:之?前|截止|结束|关闭)', after) or re.search(r'截止|截至|最晚', before))
        try:
            if match and (match[1] or original):
                anchor = datetime(int(match[1]) if match[1] else original.year,
                                  int(match[2]), int(match[3]), tzinfo=CHINA)
            elif original and relative:
                days = 2 if relative[0] == '后天' else 1 if relative[0] in ('明天', '明日') else 0
                anchor = original + timedelta(days=days)
            else:
                anchor = None
                issues.append('缺少明确日期或原消息时间，未推断截止日期')
            if anchor and is_cutoff:
                value = anchor.replace(hour=hour, minute=minute, second=0, microsecond=0)
                deadline = value.isoformat()
                note = f'依据原文“{clock[0]}”，日期以原消息时间为锚'
            elif anchor:
                issues.append('原文时间可能是活动开始时间，未认定为截止时间')
        except ValueError:
            issues.append('原文日期无效，需人工核对')
    elif re.search(r'截止|之前|今晚|明天|明日|后天', text):
        issues.append('缺少可确定的具体截止时间')
    if event.capture_method == 'wechat_ocr':
        issues.append('窗口局部截图经OCR识别，可能漏字或错字；发送者、日期和要求必须对照截图核对')
    if window_observation:
        deadline, note = None, ''
    if (event.capture_method == 'wechat_db' and isinstance(event.raw.get('local_type'), int)
            and event.raw['local_type'] & 0xffffffff == 49):
        deadline, note = None, ''
        issues.append('卡片的标题或说明不等于完整要求，截止时间需到微信核对')
    priority = ('immediate' if intent.kind == 'change'
                or re.search(r'签到|打卡|临时|调课|停课|取消|紧急|更正', text) else 'digest')
    if deadline:
        remaining = datetime.fromisoformat(deadline) - event.observed_at.astimezone(CHINA)
        if remaining.total_seconds() < 0:
            priority = 'digest'
            issues.append('收到时原文所述截止时间已过，保留记录供核对')
        elif remaining <= timedelta(hours=24):
            priority = 'immediate'
    if event.capture_method in NATIVE_METHODS:
        current, review_note = temporal_validity(
            text, event.original_timestamp, event.observed_at, deadline,
            limit_undated_age=event.capture_method in LOCAL_DATABASE_METHODS,
        )
        if not current:
            priority = 'digest'
            issues.append(review_note)
    if event.capture_method == 'wechat_db' and not wechat_automatic_text(event.raw):
        priority, deadline, note = 'digest', None, ''
        issues.append('微信正文或消息类型尚未可靠解析，需核对原文，不自动提醒')
    if event.capture_method == 'qq_db' and not qq_automatic_text(event.raw, event.completeness):
        priority, deadline, note = 'digest', None, ''
        issues.append('QQ内容尚未完整解析，需核对原文，不自动提醒')
    if (event.capture_method == 'qq_db' and event.original_timestamp is not None
            and event.original_timestamp > event.observed_at + timedelta(seconds=5)):
        priority, deadline, note = 'digest', None, ''
        issues.append('QQ原消息时间晚于本机观测，需核对时钟，不自动提醒')
    if event.raw.get('historical_sample') is True:
        priority = 'digest'
        issues.append('当前为可见历史样本，无法据此判断事项当前有效或验证实时提醒')
    if window_observation:
        priority = 'digest'
        issues.append('窗口新观察不等于平台新到消息，可能来自翻历史或控件重建；日期和要求需核对，不发送即时提醒')
    if intent.kind == 'question' or (intent.kind == 'feedback' and intent.reason == 'failed_or_incomplete'):
        priority, deadline, note = 'digest', None, ''
        issues.append('当前为询问，未识别到独立的新要求，保留供核对' if intent.kind == 'question'
                      else '当前为失败或未完成反馈，保留供核对，不认定为新的通知要求')
    title = re.sub(r'\s+', ' ', text).strip()[:60] or '需要核对的新通知'
    fingerprint = hashlib.sha256((text + '\0' + '|'.join(a.kind + ':' + a.name for a in event.attachments)).encode()).hexdigest()
    return Candidate(fingerprint=fingerprint, title=title, summary=text[:500], priority=priority, deadline=deadline,
                     deadline_note=note, uncertainties=issues, evidence=text[:2000])
