import re
from typing import Literal

from .notice_intent import classify_notice


AttachmentPolicy = Literal['context', 'text_only', 'watch']
_IMPORTANT = re.compile(r'签到|打卡|考试|考核|作业|实验|报名|通知|停课|上课|讲座|志愿')
_ATTACHMENT_POINTER = re.compile(r'详情|详见|见图|如图|上图|截图|附件|文件|链接|小程序|扫码')
_CAMPUS_HEADER = re.compile(
    r'^(?:(?:帮忙?|代)?转发?\s*)?(?:学校(?:后勤)?|校方|后勤(?:处|部)?|宿管(?:处)?|图书馆|食堂)'
    r'(?:的)?(?:通知|公告|提醒)[：:]')
_CAMPUS_PLACE = re.compile(r'宿舍|公寓|校区|校园|教学楼|实验楼|图书馆|食堂|[东南西北]区')
_SERVICE_CHANGE = re.compile(r'停水|停电|闭馆|暂停供[水电]|暂停开放|停止开放')
_CARD_SERVICE = re.compile(r'补办校园卡|校园卡补办')
_TEMPORARY_WINDOW = re.compile(r'窗口(?:临时)?(?:移到|移至|改到|改为|改至)\s*[^，。；;\n]{0,16}'
                               r'(?:综合楼|教学楼|实验楼|行政楼|服务大厅|学生事务中心|校园卡服务中心)')
_ORIGINAL_WINDOW = re.compile(r'恢复(?:到|至)?(?:原窗口|原办理点)')
_CLOCK = re.compile(r'(?<!\d)(?:[01]?\d|2[0-3])(?:[:：][0-5]\d|点(?:[0-5]?\d分?)?)(?!\d)')
_UNCERTAIN = re.compile(r'[?？]|听说|据说|不确定|待定|可能|真的假的|求证')
_SENTENCE = re.compile(r'[^。！？!?；;\r\n]+[！？!?]?')
_HEARSAY = re.compile(
    r'^(?:我没(?:有)?(?:去过|见过|看过|问过|收到)[^，,]{0,24}[，,]\s*)?'
    r'(?:(?:我)?(?:也|刚)?听(?:(?:朋友|同学|室友|别人|人|网友)?说|到有人说)|据说|网传|听闻|'
    r'好像|貌似|猜测|我猜|我估计|群里有人说)')
_UNCERTAINTY_FOLLOWUP = re.compile(r'^(?:不确定|不知道|还没看到|未经证实|仅供参考|以正式通知为准)')
_NEW_INSTRUCTION = re.compile(r'[，,]\s*(?:请(?!问)|务必|必须)')
_ACTIVITY_DAY = re.compile(
    r'今[天日晚]|明[天日早晚]|后天|(?:周|星期)[一二三四五六日天]|'
    r'(?<!\d)(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12]\d|3[01])[日号]')
_ACTIVITY_PLACE = re.compile(
    r'(?:在|于|地点[：:])[^，。；;\n]{0,28}'
    r'(?:图书馆|文化馆|博物馆|体育馆|活动中心|教学楼|实验楼|综合楼|报告厅|教室|展厅|礼堂|服务台)')
_ORGANIZED_ACTIVITY = re.compile(
    r'(?:举办|举行|组织|开展|开放|安排)[^，。；;\n]{0,24}'
    r'(?:讲座|工作坊|展览|演示|分享会|公开课|开放日|志愿服务|体验活动)')
_VOLUNTARY_ATTENDANCE = re.compile(
    r'自愿(?:参加|参与|到场|观看|报名)|自由(?:入场|参观|旁听)|'
    r'(?:想看|感兴趣|有兴趣)的(?:同学|成员|人)(?:可|可以)(?:参加|入场|旁听|观看)|'
    r'无需报名[^，。；;\n]{0,14}(?:可|即可|直接)(?:到场|入场|参加|参观|旁听|观看)')
_ANNOUNCED_OPTIONAL = re.compile(r'(?:^|[。；;\n])\s*另有[^，。；;\n]{0,18}(?:演示|讲座|展览|公开课|分享会)')
_SCOPED_ATTENDANCE = re.compile(
    r'(?:仅限?|只(?:限|有))[^，。；;\n]{2,42}(?:同学|成员|人员|学生|者)(?:才|方)?'
    r'(?:必须|务必|要|须|需要?)(?:参加|到场|出席)')
_SCHEDULED_SESSION = re.compile(r'培训|讲座|说明会|见面会|会议|演练|考试|测验|考核|活动')
_INACTIVE_ACTIVITY = re.compile(
    r'取消|延期|暂停|改期|另行通知|已(?:经)?结束|昨天|上(?:个)?(?:周|星期)|'
    r'暂定|拟[于在]|能否|是否|要不要|[吗么呢][。！!\s]*$')
_SALE = re.compile(r'^(?:出二手|出闲置|求购二手|收二手|转让(?:二手|闲置)|二手[^，。\n]{1,18}还在)')
_MAY_BE_IMPORTANT = re.compile(
    r'报名|活动|志愿|讲座|比赛|招聘|考试|作业|签到|打卡|通知|公告|停[水电]|校园|学校|后勤|宿管|'
    r'图书馆|失物|寻物|紧急|取消|更正|截止|暂停开放|停止开放|[\r\n]')
_CLASS_COLLECTION = re.compile(r'(?:领(?:取|用)?|补领)[^，。；;\n]{0,12}(?:教材|课本|学生证|实验材料)')
_COURSE_SUBMISSION = re.compile(
    r'(?:实验报告|大作业|课程设计|实践报告|实验|作业|习题|报告)[^。；;\n]{0,32}(?:提交|上交|交到|交至|上传)|'
    r'(?:提交|上交|上传)[^。；;\n]{0,22}(?:实验报告|大作业|课程设计|实践报告|实验|作业|习题|报告)')
_CLASS_AUDIENCE = re.compile(r'全班|全体同学|同学们|同学请|的同学|各位同学')
_FOLLOWUP_DETAIL = re.compile(
    r'(?:[无不]需|不用|免)(?:报名|预约|领票|出示)|免费|'
    r'(?:可以|也能)(?:参加|报名|入场)|(?:也需要|也需|也要)(?:签到|提交|报名|领取)|'
    r'(?:持|携带|凭)(?:有效)?(?:学生证|校园卡|身份证)|'
    r'(?:校[内园]活动平台|课程平台|报名入口|搜索|扫码|重[新传]|从[^，。；;\n]{0,24}门)')
_UNCONFIRMED_FOLLOWUP = re.compile(r'取消|改期|更正|改到|改为|延期|转告|帮转|'
                                  r'听[^，。]{0,10}说|好像|大概|貌似|估计|我(?:不去|去不了|已|想)|私聊')
_ASSIGNMENT_TITLE = r'(?P<title>[A-Za-z0-9\u4e00-\u9fff]{2,18}?(?:实验报告|大作业|课程设计|实践报告|实验|作业|习题|报告))'
_ASSIGNMENT_START = re.compile(r'^' + _ASSIGNMENT_TITLE + r'(?=的|今|明|本|下|周|星|请|须|需|限|最|截|统一|将于|[0-9，,。；;：:\s]|$)')
_ASSIGNMENT_OBJECT = re.compile(r'(?:把|将|提交|上交|上传)' + _ASSIGNMENT_TITLE
                                + r'(?=的|交|提交|上传|[，,。；;：:\s]|$)')
_LEADING_NOTICE_PREFIX = re.compile(
    r'^(?:@(?:全体成员|所有人)\s*)?'
    r'(?:(?:补充(?:说明|通知)?|更正|通知|提醒)[：:\s]*)?'
    r'(?:(?:各位|全体)?同学们?(?:好|注意)?[，,：:\s]*)?')
_ADDENDUM_START = re.compile(r'^' + _ASSIGNMENT_TITLE + r'(?=只|仅|请|须|需|统一|已|之前|不|免|附|[，,。；;：:\s]|$)')
_SUBMISSION_DETAIL = re.compile(
    r'(?:只|仅)(?:接受|接收|收|允许|能用|限)(?:提交|上传)?\s*(?:PDF|Word|DOCX?|[A-Za-z0-9]{2,8})|'
    r'(?:请|须|需要?|务必)\s*(?:重新(?:上传|提交|上交)|重传|重交|补交)|'
    r'统一(?:提交|上交|上传|交到|交至|发至|使用)|(?:交到|交至|提交到|提交至|上传到|上传至)|'
    r'(?:命名格式|文件名(?:格式|改为|为)|附(?:上|带)?(?:代码|源码|截图)|(?:不用|无需|免)交?纸质版)',
    re.IGNORECASE)
_GENERIC_TITLE = re.compile(r'^(?:这次|本次|这份|今天|明天|本周|课堂|课程|课后|所有|这门|实验|实践)'
                            r'(?:实验报告|大作业|课程设计|实践报告|实验|作业|习题|报告)$')
_DEADLINE_CHANGE = re.compile(
    r'^' + _ASSIGNMENT_TITLE
    + r'(?:的)?(?:提交|上交|最晚)?(?:截止|结束)?(?:时间|日期)?(?:由[^，。；;\n]+?|从[^，。；;\n]+?)?'
    r'(?:统一)?(?:调整|延长|延后|顺延|改|变更|推迟|提前)(?:为|到|至)\s*'
    r'(?P<cutoff>[^，。；;\n]{2,28}?)(?:提交|上交|上传|完成)?(?P<rest>[，,。；;\n].*)?$')
_SAFE_CHANGE_REST = re.compile(
    r'^(?:(?:其他|其余|地点|方式|格式|提交方式|上交方式|提交地点|要求)?(?:要求|安排)?(?:均)?不变|'
    r'请?(?:互相转告|相互转告|周知|知悉|注意|按时(?:完成|提交)|按新时间提交)|请勿逾期|谢谢(?:配合)?|感谢(?:配合)?)$')
_DATE_CUTOFF_DAY = re.compile(
    r'(?:20\d{2}年)?(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12]\d|3[01])[日号]|'
    r'今[天日晚]|明[天日早晚]|后天|(?:本|下)?(?:周|星期)[一二三四五六日天]|周末')
_DEADLINE_MARKER = re.compile(r'之前|(?<!之)前(?!往)|截止|最晚')

_PUBLIC_NOTICE = re.compile(r'(?:校方|学校|后勤|宿管|课程组|教务处|图书馆|辅导员)(?:的)?(?:通知|公告)|^(?:通知|公告)[：:]')
_COURSE_WORK = re.compile(r'作业|习题|实验报告|教材|课本|签到|打卡|考试|考场|测验|课程材料')
_WORK_DETAIL = re.compile(r'统一交|提交|上交|上传|截止|最晚|领取|补交|重交|改期|取消|集合')
_ACTIONABLE_COURSEWORK = re.compile(
    r'(?:统一)?(?:提交|上交|上传|交|补交|重交)[^。！？\n]{0,24}(?:作业|习题|实验报告|报告|论文|实验记录)|'
    r'(?:作业|习题|实验报告|报告|论文|实验记录)[^。！？\n]{0,24}(?:统一交|提交|上交|上传|截止|最晚|补交|重交)|'
    r'(?:需(?:要)?|须|务必|必须|记得|请(?!问))[^。！？\n]{0,24}(?:报名|签到|打卡|填报|缴费|提交|上交|上传)'
)
_OPTIONAL_OR_EXEMPT = re.compile(r'自愿(?:参加|参与|报名|观看)|无需报名|不用报名|免报名')
_INACTIVE_COURSEWORK = re.compile(
    r'取消|暂停|另行通知|已(?:经)?结束|昨天|上(?:个)?(?:周|星期)|暂定|拟[于在]|要不要|[吗么呢][。！!\s]*$'
)
_PUBLIC_EVENT = re.compile(r'讲座|书展|展览|公益活动|竞赛|比赛|培训|志愿(?:者|服务|活动)|活动相册|活动的相册')
_EVENT_DETAIL = re.compile(r'举行|举办|开放|报名|招募|参加|开始|地点|相册|有(?:个|一场)?(?:旧书展|展览)')
_SERVICE = re.compile(r'校园网|校医院|校园卡|校区|图书馆|宿舍|后勤|自习室|食堂')
_SERVICE_DETAIL = re.compile(r'停水|停电|闭馆|开放|恢复|关闭|检修|暂停|窗口|补办|搬迁')
_PRACTICAL_PLACE = re.compile(r'医院|门诊|服务台|办事大厅|校园卡中心|维修点|挂号|报销')
_PRACTICAL_TIP = re.compile(r'建议|推荐|可以去|记得带|需要带|费用|价格|预约|办理|医生|携带')
_TRADE = re.compile(r'(?:二手|闲置)[^。！？\n]{0,24}(?:出售|转让|求购)|(?:出售|转让|求购)(?:二手|闲置)')
_PLAIN_CHITCHAT = re.compile(r'(?:生日快乐|晚安|睡了睡了|先去吃饭[，,、 ]*晚点聊|在吗|哈哈+)[。！!~～]*')
_REQUIREMENT_OBJECT = re.compile(r'实验报告|实验记录|作业|习题|报告|论文')
_REQUIREMENT_ACTION = re.compile(r'^交|统一交|报名|签到|打卡|填报|缴费|提交|上交|上传|补交|重交')
_UNASSERTED_REQUIREMENT = re.compile(
    r'不用|无需|不必|不需要|免交|不(?:再|用)?提交|不交|并非|不一定|是否|好像|貌似|估计|传闻')


def plain_chitchat(text):
    return bool(_PLAIN_CHITCHAT.fullmatch(text.strip()))


def practical_tip(text):
    return bool(_PRACTICAL_PLACE.search(text) and _PRACTICAL_TIP.search(text) and not _PUBLIC_NOTICE.search(text))


def actionable_coursework(text):
    """Recognize clear student homework or required actions (excluding voluntary/questions/tips)."""
    if not isinstance(text, str) or not text.strip():
        return False
    stripped = text.strip()
    if (stripped.startswith(('群友经验', '群友分享', '已截止'))
            or _UNCERTAIN.search(stripped)
            or _OPTIONAL_OR_EXEMPT.search(stripped)
            or _INACTIVE_COURSEWORK.search(stripped)):
        return False
    intent = classify_notice(stripped).kind
    if intent in ('question', 'feedback'):
        return False
    return bool(_ACTIONABLE_COURSEWORK.search(stripped))


def coursework_requirements(text):
    """Get explicitly required actions without letting a separate uncertain detail cancel them."""
    if (not isinstance(text, str) or _HEARSAY.match(text.strip())
            or _OPTIONAL_OR_EXEMPT.search(text) or _UNASSERTED_REQUIREMENT.search(text)):
        return set()
    requirements = set()
    for clause in re.split(r'[，,。；;\n]', text):
        if not actionable_coursework(clause) or _HEARSAY.match(clause.strip()):
            continue
        for match in _ACTIONABLE_COURSEWORK.finditer(clause):
            phrase = match.group(0)
            actions = _REQUIREMENT_ACTION.findall(phrase)
            if actions:
                requirements.update(_REQUIREMENT_OBJECT.findall(phrase) or actions)
    return requirements


def group_summary_anchor(text, *, topics='', allow_trade=False):
    """Recognize a useful fact before letting a group turn stand on its own."""
    if plain_chitchat(text):
        return False
    if any(len(topic) >= 2 and topic.casefold() in text.casefold()
           for part in re.split(r'[,，、;；\n]+', topics) if (topic := part.strip())):
        return True
    scheduled = _ACTIVITY_DAY.search(text) or _CLOCK.search(text)
    return bool(_PUBLIC_NOTICE.search(text)
                or (_COURSE_WORK.search(text) and (_WORK_DETAIL.search(text) or scheduled))
                or (scheduled and re.search(r'(?:集合|报到|领材料|领取材料)', text))
                or (_PUBLIC_EVENT.search(text) and (_EVENT_DETAIL.search(text) or scheduled))
                or (_SERVICE.search(text) and _SERVICE_DETAIL.search(text))
                or practical_tip(text)
                or (allow_trade and (standalone_secondhand_sale(text) or _TRADE.search(text))))


def attachment_policy(configured=None):
    if configured in ('context', 'text_only', 'watch'):
        return configured
    return 'context'


def is_plain_text(text, *, complete, attachments):
    return complete and not attachments and bool(text.strip())


def important_attachment(text):
    # A collector placeholder such as [文件] is not itself a reference in the chat.
    readable = re.sub(r'\[[^\]\n]{1,60}\]', '', text)
    return bool(_IMPORTANT.search(readable) and _ATTACHMENT_POINTER.search(readable))


def discussion_kind(text, intent):
    """Recognize standalone hearsay or questions without a separate statement."""
    hearsay = _HEARSAY.match(text)
    if intent != 'question' and not hearsay:
        return None
    sentences = [part.strip() for part in _SENTENCE.findall(text) if part.strip()]
    if sentences and all(
        _HEARSAY.match(part) and not _NEW_INSTRUCTION.search(part)
        or _UNCERTAINTY_FOLLOWUP.match(part)
        or classify_notice(part).kind == 'question'
        for part in sentences):
        return 'unverified' if hearsay or any(map(_HEARSAY.match, sentences)) else 'question'
    return None


def campus_service_notice(text):
    """Recognize brief service notices and concrete temporary card windows."""
    if (len(text) > 100 or not _CAMPUS_PLACE.search(text) or not _CLOCK.search(text)
            or _UNCERTAIN.search(text)):
        return False
    return bool((_CAMPUS_HEADER.match(text) and _SERVICE_CHANGE.search(text))
                or (_CARD_SERVICE.search(text) and _TEMPORARY_WINDOW.search(text)
                    and _ORIGINAL_WINDOW.search(text) and _ACTIVITY_DAY.search(text)))


def scheduled_optional_activity(text):
    """Recognize a brief public activity with explicit voluntary attendance."""
    return bool(len(text) <= 100 and _ACTIVITY_DAY.search(text) and _CLOCK.search(text)
                and _ACTIVITY_PLACE.search(text)
                and (_ORGANIZED_ACTIVITY.search(text) or _ANNOUNCED_OPTIONAL.search(text))
                and _VOLUNTARY_ATTENDANCE.search(text) and not _UNCERTAIN.search(text)
                and not _INACTIVE_ACTIVITY.search(text))


def scheduled_scoped_attendance(text):
    """Recognize a scheduled notice that names who is required to attend."""
    return bool(len(text) <= 100 and _ACTIVITY_DAY.search(text) and _CLOCK.search(text)
                and _ACTIVITY_PLACE.search(text) and _SCHEDULED_SESSION.search(text)
                and _SCOPED_ATTENDANCE.search(text) and not _UNCERTAIN.search(text)
                and not _INACTIVE_ACTIVITY.search(text))


def scheduled_class_notice(text):
    """Recognize concrete announcements in a confirmed class or course."""
    if (len(text) > 100 or not _CLASS_AUDIENCE.search(text) or not _ACTIVITY_DAY.search(text)
            or not _CLOCK.search(text) or _UNCERTAIN.search(text) or _INACTIVE_ACTIVITY.search(text)):
        return False
    return bool((_CLASS_COLLECTION.search(text) and _CAMPUS_PLACE.search(text))
                or (_COURSE_SUBMISSION.search(text) and re.search(r'前|截止|最晚', text)))


def named_class_assignment(text):
    if not _COURSE_SUBMISSION.search(text):
        return ''
    matches = {*_ASSIGNMENT_OBJECT.findall(text), *_ASSIGNMENT_START.findall(text)}
    if len(matches) != 1:
        return ''
    title, = matches
    return '' if _GENERIC_TITLE.fullmatch(title) else title.casefold()


def assignment_notice_title(text):
    """Return normalized coursework title for explicit deadline notices (with or without clock)."""
    if (len(text) > 160 or not _DATE_CUTOFF_DAY.search(text) or not _DEADLINE_MARKER.search(text)
            or _UNCERTAIN.search(text) or _INACTIVE_ACTIVITY.search(text) or _HEARSAY.search(text)):
        return ''
    return named_class_assignment(text)


def named_assignment_addendum(text):
    if (len(text) > 140 or _UNCERTAIN.search(text) or _UNCONFIRMED_FOLLOWUP.search(text)
            or _INACTIVE_ACTIVITY.search(text) or _CLOCK.search(text) or _ACTIVITY_DAY.search(text)
            or not _SUBMISSION_DETAIL.search(text)):
        return None
    stripped = _LEADING_NOTICE_PREFIX.sub('', text.strip(), count=1).lstrip(' ，,。；;：:')
    match = _ADDENDUM_START.match(stripped)
    if match and not _GENERIC_TITLE.fullmatch(match['title']):
        return match['title'].casefold(), stripped[match.end():].lstrip(' ，,。；;：:')
    return None


def named_assignment_deadline_change(text):
    """Extract the explicit new cutoff of a named, deadline-only correction."""
    if len(text) > 160 or _UNCERTAIN.search(text) or _HEARSAY.search(text):
        return None
    stripped = _LEADING_NOTICE_PREFIX.sub('', text.strip(), count=1).lstrip(' ，,。；;：:')
    match = _DEADLINE_CHANGE.fullmatch(stripped)
    if not match or _GENERIC_TITLE.fullmatch(match['title']):
        return None
    rest = (match['rest'] or '').strip(' ，,。；;')
    if rest:
        clauses = [part.strip() for part in re.split(r'[，,。；;\s]+', rest) if part.strip()]
        if not clauses or any(not _SAFE_CHANGE_REST.fullmatch(part) for part in clauses):
            return None
    return match['title'].casefold(), match['cutoff'].strip()


def concrete_followup(text):
    return bool(0 < len(text) <= 100 and _FOLLOWUP_DETAIL.search(text)
                and not _UNCERTAIN.search(text) and not _UNCONFIRMED_FOLLOWUP.search(text))


def standalone_secondhand_sale(text):
    """Match explicit offers; leave mixed, time-sensitive and ambiguous text to the model."""
    return bool(_SALE.match(text) and not _MAY_BE_IMPORTANT.search(text) and not _CLOCK.search(text))
