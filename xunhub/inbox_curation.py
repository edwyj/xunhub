"""Admit source-supported notices to the visible inbox."""
import json
import re

from .digest_policy import attachment_policy, is_plain_text
from .notice_intent import classify_notice
from .notice_validity import wechat_automatic_text


_CAMPUS_SUBJECT = re.compile(
    r'签到|打卡|截止|提交|报名|缴费|考试|调课|停课|上交|填报|作业|补课|课程|教室|讲座|'
    r'集合|答辩|期中|期末|活动|补考|实验|志愿服务|材料|课堂|考场|课表'
)
_NOTICE_OR_AUDIENCE = re.compile(
    r'^(?:(?:学校|学院|教务处|班级|课程|活动|讲座|考试)?(?:通知|公告)|提醒)[：:！!\s]|'
    r'^(?:\[|【)(?:通知|公告)(?:\]|】)|(?:全体|各位|同学们|请大家|请同学|所有同学)'
)
_CAMPUS_NOTICE = re.compile(
    r'^(?:\[|【)?(?:学校|学院|教务处|班委|班级|课程)(?:正式)?(?:通知|公告)(?:\]|】|[：:！!\s])|'
    r'(?:全班|本班|全体同学|各位同学|所有同学)'
)
_MARKET_OPENING = re.compile(r'^(?:[【\[]?(?:求购|出售|转卖|收购)[】\]]?|收|出|求).{0,40}(?:资料|课件|教材|票|二手|作业|答案|PPT)', re.I)
_PLACEHOLDER = re.compile(r'\[(?:图片|语音|视频|文件|合并转发|表情|[^\]\r\n]{0,30}未解析[^\]\r\n]{0,30})\]')
_REVIEWED_CARD_ACTION = re.compile(r'签到|打卡|填报|缴费|提交|报名')


def inbox_supported(event_json, policies):
    """A generic keyword or attachment placeholder does not establish a notice."""
    try:
        event = json.loads(event_json)
    except (TypeError, ValueError):
        return False
    if not isinstance(event, dict):
        return False
    raw, content = event.get('raw', {}), event.get('content')
    if not isinstance(raw, dict) or not isinstance(content, str):
        return False
    method = event.get('capture_method')
    if raw.get('historical_sample') is True or raw.get('sample_only') is True:
        return False
    if method in ('demo', 'qq_ui', 'wechat_ui', 'wechat_ocr'):
        return False
    text = _PLACEHOLDER.sub('', content).strip()
    if not text:
        return False
    if method == 'manual':
        return True
    source_id = event.get('source_id')
    if not isinstance(source_id, str):
        return False
    policy = attachment_policy(policies.get(source_id))
    if policy == 'text_only' and not is_plain_text(content, complete=event.get('completeness') == 'full',
                                                   attachments=event.get('attachments')):
        return False
    if not _CAMPUS_SUBJECT.search(text) or _MARKET_OPENING.match(text):
        return False
    intent = classify_notice(text).kind
    if intent in ('question', 'feedback'):
        return False
    if policy == 'text_only':
        return bool(_CAMPUS_NOTICE.search(text) or
                    (intent in ('request', 'change') and _NOTICE_OR_AUDIENCE.match(text)))
    if intent in ('request', 'change') or _NOTICE_OR_AUDIENCE.search(text):
        return True
    # Attested visible card titles can describe a real action even with no
    # imperative sentence. A card with no readable title cannot enter here.
    return bool(method == 'wechat_db' and wechat_automatic_text(raw) and
                raw['local_type'] & 0xffffffff == 49 and _REVIEWED_CARD_ACTION.search(text))
