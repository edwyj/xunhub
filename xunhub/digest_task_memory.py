"""A bounded view of named assignments, rebuilt from retained local evidence."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import json
import re

from .analysis import CLOCK, analyze
from .models import IncomingEvent
from .notice_validity import CHINA


LOOKBACK_DAYS = 14
_TITLE_LIMIT = 16
_DATE = r'(?:(?:20\d{2}年)?\d{1,2}月\d{1,2}[日号]|今天|今日|今晚|明天|明日|后天)'
_FLEX_DATE = r'(?:(?:20\d{2}年)?(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12]\d|3[01])[日号]|今天|今日|今晚|明天|明日|后天|(?:本|下)?(?:周|星期)[一二三四五六日天]|本?周末)'
_CUTOFF = re.compile(_DATE + r'\s*(?:上午|中午|下午|晚上|晚间)?\s*' + CLOCK.pattern)
_FLEX_CUTOFF = re.compile(_FLEX_DATE + r'(?:\s*(?:上午|中午|下午|晚上|晚间)?\s*' + CLOCK.pattern + r')?')
_BEFORE_CUTOFF = re.compile(_CUTOFF.pattern + r'\s*(?:之前|前(?!往))')
_BEFORE_FLEX_CUTOFF = re.compile(_FLEX_CUTOFF.pattern + r'\s*(?:之前|(?<!之)前(?!往)|截止|最晚)')
_SUBMISSION_CUTOFF = re.compile(r'[于在]?' + _BEFORE_FLEX_CUTOFF.pattern
                                + r'\s*(?=把|将|提交|上交|交到|交至|上传)')
_CALENDAR_DATE = re.compile(r'(?:(?P<year>20\d{2})年)?(?P<month>0?[1-9]|1[0-2])月(?P<day>0?[1-9]|[12]\d|3[01])[日号]')
_WEEKDAY_MAP = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6}
_WEEKDAY_DATE = re.compile(r'(?P<mod>本|下)?(?:周|星期)(?P<wd>[一二三四五六日天])')
_DAY_OFFSET = re.compile(r'(今[天日晚]|明[天日早晚]|后天|本?周末)')
_DEADLINE_ACTION_CUE = re.compile(r'截止|最晚|之前|(?<!之)前(?!往)|提交|上交|上传|报名|填写|打卡|签到|参加|领取|修改')
_CANCELLED_CUES = re.compile(r'已取消|取消[了。！!\s]*$|暂停举办|停止举办')
_CHANGE_CUES = re.compile(r'更正|改[为到至]|调整[为到至]|推迟|延[长后]|提前|顺延|补充|重新(?:上传|提交|上交)|重传|重交|补交|取消|地点|时间')
_FORMAT_TOKEN = re.compile(r'(?:只|仅|统一|要求)?(?:接受|接收|收|允许|能用|提交|用)\s*(pdf|word|docx?|zip|rar)(?![A-Za-z0-9])', re.IGNORECASE)
_TOKEN_RE = re.compile(r'[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2,8}')
_ENTITY_RE = re.compile(
    r'[A-Za-z0-9\u4e00-\u9fff]{2,14}?(?:实验报告|大作业|课程设计|实践报告|实验|作业|习题|报告|讲座|比赛|考试|答辩|培训|纳新|招新|班会|活动)|'
    r'第[0-9一二三四五六七八九十两]+[次章讲周节期组批]|[A-Za-z0-9]{2,}[0-9]+|[0-9]+号楼|[A-Za-z][0-9]{2,}-[0-9]{2,}'
)
_STOPWORDS = frozenset((
    '同学', '同学们', '各位', '各位同学', '大家', '老师', '群里', '通知', '公告', '提醒', '消息', '请问',
    '收到', '今天', '今日', '明天', '明日', '后天', '本周', '下周', '周一', '周二', '周三', '周四', '周五',
    '周六', '周日', '时间', '地点', '上午', '中午', '下午', '晚上', '晚间', '之前', '截止', '可以', '需要',
    '请大家', '一下', '已经', '还是', '这个', '那个', '什么', '怎么', '微信', '群聊', '大家注意', '谢谢',
    '辛苦', '转发', '互相转告', '相互转告', '原通知', '补充', '更正', '不变', '其他', '要求', '安排',
))

MEMORY_STATE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS local_digest_memory_state (
    memory_key TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
'''


def _china_dt(value):
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        return dt.replace(tzinfo=CHINA)
    return dt.astimezone(CHINA)


def _resolve_date_fragment(fragment, anchor_dt):
    base_date = anchor_dt.date()
    if m := _CALENDAR_DATE.search(fragment):
        month, day = int(m['month']), int(m['day'])
        year = int(m['year']) if m['year'] else base_date.year
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        if not m['year'] and (base_date - candidate).days > 60:
            try:
                candidate = date(year + 1, month, day)
            except ValueError:
                return None
        return candidate
    if m := _DAY_OFFSET.search(fragment):
        tok = m.group(1)
        if tok.startswith('今'):
            return base_date
        if tok.startswith('明'):
            return base_date + timedelta(days=1)
        if tok == '后天':
            return base_date + timedelta(days=2)
        return base_date + timedelta(days=max(0, 6 - base_date.weekday()))
    if m := _WEEKDAY_DATE.search(fragment):
        wd = _WEEKDAY_MAP[m['wd']]
        mod = m['mod']
        if mod == '下':
            days_to_mon = 7 - base_date.weekday()
            return base_date + timedelta(days=days_to_mon + wd)
        delta = wd - base_date.weekday()
        if mod == '本':
            return base_date + timedelta(days=delta)
        if delta < 0:
            delta += 7
        return base_date + timedelta(days=delta)
    return None


def _parse_clock_hm(clock_str):
    cleaned = clock_str.strip()
    m = re.match(r'^(\d{1,2})(?:[:：](\d{2})|点(?:(\d{1,2})分?)?)$', cleaned)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or m.group(3) or 0)
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def extract_event_deadline(text, sent_at):
    """Parse calendar/relative date + optional clock into ISO-8601 China datetime."""
    if not text or not sent_at:
        return None
    anchor_dt = _china_dt(sent_at)
    fragment = text.strip()
    target_date = _resolve_date_fragment(fragment, anchor_dt)
    if target_date is None:
        return None
    clocks = [m.group(0) for m in CLOCK.finditer(fragment)]
    if clocks:
        # Delegate standard expressions like 5月10日20:00 or 明天下午5点 to analyze() when possible.
        if _CALENDAR_DATE.search(fragment) or _DAY_OFFSET.search(fragment):
            event = IncomingEvent(platform='manual', source_id='task-memory', source_name='本地事项',
                                  content='提交截止' + fragment, original_timestamp=sent_at,
                                  observed_at=sent_at, completeness='full')
            if parsed := analyze(event).deadline:
                return parsed
        hm = _parse_clock_hm(clocks[0])
        if hm is not None:
            hour, minute = hm
            if hour < 12 and re.search(r'下午|晚上|晚间', fragment):
                hour += 12
            return datetime.combine(target_date, time(hour, minute, 0), tzinfo=CHINA).isoformat()
    # Sentinel second=59 denotes a date-only deadline without an explicit clock time.
    return datetime.combine(target_date, time(23, 59, 59), tzinfo=CHINA).isoformat()


def explicit_cutoff(text, sent_at):
    cleaned = text.removesuffix('之前').removesuffix('前').strip()
    if not cleaned:
        return None
    if _CUTOFF.fullmatch(cleaned):
        event = IncomingEvent(platform='manual', source_id='task-memory', source_name='本地事项',
                              content='提交截止' + cleaned, original_timestamp=sent_at,
                              observed_at=sent_at, completeness='full')
        return analyze(event).deadline
    if _FLEX_CUTOFF.fullmatch(cleaned):
        return extract_event_deadline(cleaned, sent_at)
    return None


def _original_cutoff(message):
    match = _BEFORE_CUTOFF.search(message.text)
    if match and len(CLOCK.findall(message.text)) == 1:
        return explicit_cutoff(match[0], message.sent_at)
    matches = list(_BEFORE_FLEX_CUTOFF.finditer(message.text))
    if len(matches) == 1 and not CLOCK.search(message.text):
        frag = re.sub(r'(?:之前|前|截止|最晚)$', '', matches[0][0]).strip()
        return explicit_cutoff(frag, message.sent_at)
    return None


def task_history_titles(messages):
    titles = defaultdict(set)
    for message in reversed(messages):
        update = message.assignment_change or message.assignment_addendum
        if update and len(titles[message.source_id]) < _TITLE_LIMIT:
            titles[message.source_id].add(update[0])
    return titles


def wechat_addendum_heading(original, supplement):
    if not original.actor or not supplement.actor:
        return '群内补充（发件人未核实）'
    if original.actor == supplement.actor:
        return '原发件人补充'
    return '群内补充（来自另一发件人）'


@dataclass(frozen=True)
class AssignmentMemory:
    original: object
    changes: tuple
    supplements: tuple
    deadline: str
    expired: bool

    @property
    def evidence(self):
        return (self.original, *self.changes[-1:], *self.supplements[-2:])

    @property
    def related(self):
        return (self.original, *self.changes, *self.supplements)

    def _deadline_text(self):
        deadline = datetime.fromisoformat(self.deadline).astimezone(CHINA)
        original_year = datetime.fromisoformat(self.original.sent_at).astimezone(CHINA).year
        year = f'{deadline.year}年' if deadline.year != original_year else ''
        if deadline.hour == 23 and deadline.minute == 59 and deadline.second == 59:
            return f'{year}{deadline.month}月{deadline.day}日'
        return f'{year}{deadline.month}月{deadline.day}日 {deadline:%H:%M}'

    def overview_change(self, day):
        if not self.changes:
            return None
        original_day = datetime.fromisoformat(self.original.sent_at).astimezone(CHINA).date()
        changed_day = datetime.fromisoformat(self.changes[-1].sent_at).astimezone(CHINA).date()
        if original_day == changed_day or changed_day.isoformat() != day:
            return None
        title = re.search(re.escape(self.original.assignment_title), self.original.text, re.IGNORECASE)
        heading = f'{title[0] if title else self.original.assignment_title}改到 {self._deadline_text()} 截止。'
        if self.expired:
            heading = '已截止。' + heading
        detail = self.topic()['text'].removeprefix('已截止。').removeprefix('截止已更新。')
        # Remove the repeated date only when it directly modifies the act of submitting.
        return heading + '\n' + _SUBMISSION_CUTOFF.sub('', detail, count=1)

    def topic(self):
        date_text = self._deadline_text()
        # The original has one explicit cutoff. Replace just that fragment, so
        # its audience, submission destination and other wording are retained.
        text, count = _CUTOFF.subn(lambda _: date_text, self.original.text, count=1)
        if not count:
            text, count = _FLEX_CUTOFF.subn(lambda _: date_text, self.original.text, count=1)
        if not count:
            text = f'《{self.original.assignment_title}》{date_text} 截止，提交要求见原通知。'
        if self.changes:
            text = '截止已更新。' + text
        if self.expired:
            text = '已截止。' + text
        for supplement in self.supplements[-2:]:
            heading = wechat_addendum_heading(self.original, supplement) if self.original.platform == 'wechat' else '补充要求'
            text += '\n' + heading + ' ' + supplement.assignment_addendum[1]
        kind = 'update' if self.changes else 'info' if self.expired else self.original.rule_kind or 'info'
        return dict(kind=kind, text=text,
                    evidence_ids=[message.id for message in self.evidence])


def _supplements_conflict(original, supplements):
    if len({item.assignment_addendum[1] for item in supplements}) > 1:
        verified_same_sender = (
            original.actor not in (None, '', '0')
            and all(item.actor == original.actor for item in supplements)
        )
        if original.platform == 'wechat' and not verified_same_sender:
            return True
    formats = set()
    for supplement in supplements:
        for match in _FORMAT_TOKEN.finditer(supplement.assignment_addendum[1]):
            token = match.group(1).lower()
            norm = 'word' if token.startswith('doc') else token
            formats.add(norm)
    return len(formats) > 1


def assignment_memories(today, history, now):
    """Reconcile exact same-source titles using claims backed by original messages."""
    now = now.astimezone(CHINA)
    touched = {message.id for message in today}
    by_title = defaultdict(list)
    seen_ids = set()
    for message in (*today, *history):
        if message.id in seen_ids:
            continue
        seen_ids.add(message.id)
        update = message.assignment_change or message.assignment_addendum
        title = message.assignment_title or (update[0] if update else None)
        if title:
            by_title[message.source_id, title].append(message)

    records = []
    for messages in by_title.values():
        messages.sort(key=lambda message: (datetime.fromisoformat(message.sent_at), message.id))
        roots = [message for message in messages if message.assignment_title]
        if not roots:
            continue
        root_cutoffs = {_original_cutoff(root) for root in roots}
        if len(root_cutoffs) != 1 or None in root_cutoffs:
            continue
        original = roots[0]
        deadline, = root_cutoffs
        start = datetime.fromisoformat(original.sent_at)
        chain = {original.external_id} if original.external_id else set()
        anchor = start
        changes, supplements = [], []
        for message in messages:
            if message is original or message.assignment_title:
                continue
            when = datetime.fromisoformat(message.sent_at)
            if not start < when <= min(anchor + timedelta(days=LOOKBACK_DAYS), now):
                continue
            same_actor = (original.actor not in (None, '', '0') and message.actor == original.actor)
            trusted_reply = (original.platform == 'qq' and same_actor
                             and message.reply_to and message.reply_to in chain and when > anchor)
            direct_same_actor = (same_actor and when > anchor and (
                original.platform == 'wechat' or (original.platform == 'qq' and not message.reply_to)
            ))
            if message.assignment_change and (trusted_reply or direct_same_actor):
                target = message.assignment_change[1]
                if datetime.fromisoformat(target) > when:
                    deadline = target
                    changes.append(message)
                    if message.external_id:
                        chain.add(message.external_id)
                    anchor = when
            elif message.assignment_addendum and (original.platform == 'wechat' or trusted_reply or direct_same_actor):
                if when < datetime.fromisoformat(deadline):
                    supplements.append(message)
        if _supplements_conflict(original, supplements):
            supplements = []
        elif supplements:
            deduped = {}
            for item in supplements:
                deduped[item.assignment_addendum[1]] = item
            supplements = list(deduped.values())[-2:]
        if not any(message.id in touched for message in (*changes, *supplements)):
            continue
        records.append(AssignmentMemory(original, tuple(changes), tuple(supplements), deadline,
                                        datetime.fromisoformat(deadline) <= now))
    return records


@dataclass(frozen=True)
class PriorSummaryItem:
    day: str
    kind: str
    text: str
    evidence_ids: tuple[str, ...]
    source_id: str
    source_name: str
    sent_at: str
    deadline: str | None
    entities: frozenset[str]
    tokens: frozenset[str]
    evidence: tuple[dict, ...]


def _extract_entities_and_tokens(text):
    cleaned = re.sub(r'^(?:已截止。|截止已更新。)', '', text or '')
    entities = frozenset(m.group(0).casefold() for m in _ENTITY_RE.finditer(cleaned)
                         if m.group(0) not in _STOPWORDS)
    raw_tokens = set()
    for match in _TOKEN_RE.finditer(cleaned):
        word = match.group(0).casefold()
        if word in _STOPWORDS or re.fullmatch(r'\d{1,2}', word):
            continue
        raw_tokens.add(word)
        if len(word) >= 4 and re.fullmatch(r'[\u4e00-\u9fff]+', word):
            for idx in range(len(word) - 1):
                bg = word[idx:idx + 2]
                if bg not in _STOPWORDS:
                    raw_tokens.add(bg)
    return entities, frozenset(raw_tokens)


def _core_signature_text(text):
    stripped = re.sub(r'^(?:已截止。|截止已更新。|群友经验[：:]\s*)', '', (text or '').strip())
    stripped = _CALENDAR_DATE.sub('', stripped)
    stripped = CLOCK.sub('', stripped)
    stripped = re.sub(r'[\s，,。；;：:！!？?（）()【】《》"\'“”]+', '', stripped)
    return stripped[:48].casefold()


def memory_key_for(source_id, text, origin_day='', *, assignment_title=''):
    if assignment_title:
        raw = f'assign|{source_id}|{assignment_title.casefold()}'
    else:
        raw = f'item|{source_id}|{origin_day}|{_core_signature_text(text)}'
    return 'mem:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]


def _pick_item_deadline(text, sent_at):
    if not text or not sent_at:
        return None
    if not _DEADLINE_ACTION_CUE.search(text) and not _CALENDAR_DATE.search(text):
        return None
    for match in _FLEX_CUTOFF.finditer(text):
        frag = match.group(0).strip()
        parsed = extract_event_deadline(frag, sent_at)
        if parsed:
            return parsed
    return None


def load_prior_summary_items(db, day, known_sources=None, *, lookback_days=LOOKBACK_DAYS):
    """Load retained window summaries from the past lookback_days strictly before `day`."""
    try:
        current_date = date.fromisoformat(day)
    except ValueError:
        return ()
    min_day = (current_date - timedelta(days=lookback_days)).isoformat()
    rows = db.execute(
        '''SELECT day, job_key, result, generated_at FROM local_digest_summaries
           WHERE day < ? AND day >= ? AND job_key LIKE 'window:%'
           ORDER BY day DESC, job_key''',
        (day, min_day),
    ).fetchall()
    if not rows:
        return ()

    candidates = []
    needed_ids = set()
    seen_entry = set()
    for row in rows:
        try:
            payload = json.loads(row['result'])
        except (TypeError, ValueError):
            continue
        for entry in payload.get('entries') or ():
            kind = entry.get('kind', 'info')
            text = (entry.get('text') or '').strip()
            eids = tuple(str(eid) for eid in (entry.get('evidence_ids') or ()) if eid)
            if not text or not eids or kind == 'skip':
                continue
            dedup_key = (row['day'], kind, text[:60], eids[0])
            if dedup_key in seen_entry:
                continue
            seen_entry.add(dedup_key)
            candidates.append((row['day'], kind, text, eids, row['generated_at']))
            needed_ids.update(eids)

    if not needed_ids:
        return ()

    msg_rows = {}
    id_list = list(needed_ids)
    for offset in range(0, len(id_list), 200):
        chunk = id_list[offset:offset + 200]
        placeholders = ','.join('?' * len(chunk))
        for mrow in db.execute(
            f'''SELECT m.id, m.source_id, s.name AS source_name, s.platform AS platform,
                       coalesce(json_extract(m.event_json,'$.original_timestamp'),
                                json_extract(m.event_json,'$.observed_at')) AS sent_at,
                       json_extract(m.event_json,'$.content') AS body
                FROM messages m LEFT JOIN sources s ON s.id = m.source_id
                WHERE m.id IN ({placeholders})''',
            chunk,
        ):
            msg_rows[mrow['id']] = mrow

    items = []
    for item_day, kind, text, eids, generated_at in candidates:
        ev_list = []
        primary_source_id = ''
        primary_source_name = ''
        primary_sent_at = ''
        for eid in eids:
            mrow = msg_rows.get(eid)
            if mrow is None:
                continue
            src_id = mrow['source_id'] or ''
            src_name = (known_sources.get(src_id, {}).get('name') if known_sources else None) or mrow['source_name'] or ''
            sent_at = mrow['sent_at'] or (item_day + 'T12:00:00+08:00')
            body = (mrow['body'] or '').strip()
            if not primary_source_id:
                primary_source_id = src_id
                primary_source_name = src_name
                primary_sent_at = sent_at
            ev_list.append(dict(
                id=eid,
                source=src_name,
                platform=mrow['platform'] or '',
                sent_at=sent_at,
                text=body,
                origin_day=item_day,
                memory_stage='原通知',
            ))
        if not ev_list:
            continue
        entities, tokens = _extract_entities_and_tokens(text + '\n' + ev_list[0]['text'])
        deadline = _pick_item_deadline(text + '\n' + ev_list[0]['text'], primary_sent_at)
        items.append(PriorSummaryItem(
            day=item_day,
            kind=kind,
            text=text,
            evidence_ids=eids,
            source_id=primary_source_id,
            source_name=primary_source_name,
            sent_at=primary_sent_at,
            deadline=deadline,
            entities=entities,
            tokens=tokens,
            evidence=tuple(ev_list),
        ))
    return tuple(items)


def _format_month_day(day_str):
    try:
        d = date.fromisoformat(day_str)
        return f'{d.month}月{d.day}日'
    except ValueError:
        return day_str


def match_cross_day_links(window_messages, prior_items):
    """Find prior summary items referenced or updated by messages in the current window."""
    if not window_messages or not prior_items:
        return (), {}
    notes = []
    seen_notes = set()
    links = defaultdict(list)

    for message in window_messages:
        if not getattr(message, 'text', None) or getattr(message, 'rule_kind', None) == 'skip':
            continue
        msg_entities, msg_tokens = _extract_entities_and_tokens(message.text)
        has_change_cue = bool(_CHANGE_CUES.search(message.text) or getattr(message, 'assignment_change', None)
                              or getattr(message, 'assignment_addendum', None))
        if not msg_entities and len(msg_tokens) < 2:
            continue
        scored = []
        for prior in prior_items:
            if prior.day >= (message.sent_at or '')[:10]:
                continue
            same_source = (prior.source_id and prior.source_id == message.source_id)
            shared_entities = msg_entities.intersection(prior.entities)
            shared_tokens = msg_tokens.intersection(prior.tokens)
            score = len(shared_entities) * 4 + len(shared_tokens)
            if not same_source and len(shared_entities) == 0:
                continue
            matched = False
            if shared_entities and (same_source or len(shared_tokens) >= 1):
                matched = True
            elif same_source and has_change_cue and len(shared_tokens) >= 2:
                matched = True
            elif same_source and len(shared_tokens) >= 3:
                matched = True
            if matched:
                scored.append((score, prior.day, prior))
        scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        for _, _, prior in scored[:2]:
            links[message.id].append(prior)
            note = f'{_format_month_day(prior.day)}原通知：{prior.text}'
            if note not in seen_notes:
                seen_notes.add(note)
                notes.append(note)
    return tuple(notes[:3]), dict(links)


def _deadline_badge(deadline_dt, now_dt):
    day_diff = (deadline_dt.date() - now_dt.date()).days
    if day_diff < 0:
        return '已截止'
    has_clock = not (deadline_dt.hour == 23 and deadline_dt.minute == 59 and deadline_dt.second == 59)
    clock_part = f' {deadline_dt:%H:%M}' if has_clock else ''
    if day_diff == 0:
        return f'今天{clock_part} 截止'
    if day_diff == 1:
        return f'明天{clock_part} 截止'
    if day_diff <= 7:
        return f'还剩 {day_diff} 天（{deadline_dt.month}月{deadline_dt.day}日{clock_part}）'
    return f'{deadline_dt.month}月{deadline_dt.day}日{clock_part} 截止'


def build_ongoing_tasks(today, prior_items, today_entries, memory_states, now):
    """Collect active unexpired items from past 14 days for the Layer 2 carry-over section."""
    now_dt = _china_dt(now)
    today_infos = []
    for entry in today_entries or ():
        e_text = entry.get('text') or ''
        entities, tokens = _extract_entities_and_tokens(e_text)
        today_infos.append((entry, entities, tokens, _pick_item_deadline(e_text, now_dt.isoformat())))

    tasks_by_key = {}
    for item in prior_items:
        if item.day >= today or not item.deadline:
            continue
        if item.kind not in ('action', 'update') and not _DEADLINE_ACTION_CUE.search(item.text):
            continue
        if _CANCELLED_CUES.search(item.text):
            continue
        deadline_dt = _china_dt(item.deadline)
        if deadline_dt < now_dt:
            continue
        updated_evidence = list(item.evidence)
        display_text = item.text
        latest_day = item.day
        canceled_today = False
        for t_entry, t_entities, t_tokens, t_deadline in today_infos:
            same_source = any(ev.get('source') == item.source_name for ev in (t_entry.get('evidence') or ())) if item.source_name else False
            if not same_source:
                continue
            if item.entities.intersection(t_entities) or len(item.tokens.intersection(t_tokens)) >= 3:
                if _CANCELLED_CUES.search(t_entry.get('text') or ''):
                    canceled_today = True
                    break
                if t_deadline:
                    t_dt = _china_dt(t_deadline)
                    if t_dt >= now_dt:
                        deadline_dt = t_dt
                        display_text = t_entry.get('text') or display_text
                        latest_day = today
                        for ev in (t_entry.get('evidence') or ()):
                            if all(existing['id'] != ev['id'] for existing in updated_evidence):
                                stage = '后续变动' if t_entry.get('kind') == 'update' else '后续补充'
                                updated_evidence.append(dict(ev, origin_day=today, memory_stage=stage))
        if canceled_today:
            continue

        mkey = memory_key_for(item.source_id, item.text, item.day)
        if memory_states.get(mkey) in ('done', 'dismissed'):
            continue

        origin_label = f'{_format_month_day(item.day)} 原通知' + (f' · {item.source_name}' if item.source_name else '')
        if latest_day != item.day:
            origin_label += f'（{_format_month_day(latest_day)}更新）'
        existing = tasks_by_key.get(mkey)
        if existing is not None and _china_dt(existing['deadline']) >= deadline_dt:
            continue
        tasks_by_key[mkey] = {
            'memory_key': mkey,
            'origin_day': item.day,
            'source_id': item.source_id,
            'source_name': item.source_name,
            'kind': item.kind,
            'text': display_text,
            'deadline': deadline_dt.isoformat(),
            'deadline_label': _deadline_badge(deadline_dt, now_dt),
            'memory_origin': origin_label,
            'evidence': updated_evidence,
        }

    ordered = sorted(tasks_by_key.values(), key=lambda row: (row['deadline'], row['origin_day']))
    return ordered
