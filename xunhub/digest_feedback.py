"""Explicit feedback on saved digest entries and user-approved, source-local guidance."""

from collections import defaultdict
import hashlib
import json


FEEDBACK_SCHEMA = '''
CREATE TABLE IF NOT EXISTS digest_feedback_votes (
    entry_key TEXT PRIMARY KEY, day TEXT NOT NULL, scope TEXT, topic TEXT,
    vote TEXT NOT NULL CHECK(vote IN ('useful','irrelevant')),
    summary TEXT NOT NULL, evidence TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS digest_feedback_day ON digest_feedback_votes(day);
CREATE INDEX IF NOT EXISTS digest_feedback_scope ON digest_feedback_votes(scope, topic);
CREATE TABLE IF NOT EXISTS digest_feedback_decisions (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, topic TEXT NOT NULL, vote TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('applied','dismissed','undone')), support TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS digest_feedback_active
    ON digest_feedback_decisions(scope, topic) WHERE state='applied';
'''

# Only this vocabulary can become model instructions. Evidence and generated
# summaries are retained as examples for the user, never appended as guidance.
_TOPICS = {
    '二手买卖': ('二手', '闲置', '转卖', '求购', '收购', '出手', '出售', '转让'),
    '志愿服务': ('志愿者', '志愿服务', '志愿活动', '志愿招募', '义工'),
    '讲座': ('讲座', '讲坛'),
    '比赛': ('竞赛', '比赛'),
    '考试': ('考试', '考场', '补考', '期末考'),
    '作业': ('作业', '课后练习', '实验报告'),
    '校园活动': ('校园活动', '社团活动', '校园开放日', '艺术节', '运动会'),
}


def _hash(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _scopes(targets):
    from .local_digest import _scope
    return {source_id: _scope(target) for source_id, target in targets.items()}


def _entry_key(day, kind, text, evidence, scopes):
    # Cite both the original identity and its exact revision. A corrected chat
    # or a newly written point must never inherit a click on the old wording.
    refs = sorted((scopes[msg.source_id], msg.id, msg.evidence_revision) for msg in evidence)
    return _hash([day, kind, text, refs])


def annotate_entries(db, day, entries, messages, targets):
    votes = dict(db.execute('SELECT entry_key,vote FROM digest_feedback_votes WHERE day=?', (day,)))
    by_id = {message.id: message for message in messages}
    scopes = _scopes(targets)
    for entry in entries:
        cited = [by_id[ref['id']] for ref in entry['evidence']]
        key = _entry_key(day, entry['kind'], entry['text'], cited, scopes)
        entry.update(feedback_key=key, feedback_vote=votes.get(key))


def _topic(text, evidence):
    originals = '\n'.join(msg.text for msg in evidence)
    matches = [topic for topic, words in _TOPICS.items()
               if any(word in text for word in words) and any(word in originals for word in words)]
    return matches[0] if len(matches) == 1 else None


def set_feedback(digest, day, key, vote):
    if vote not in (None, 'useful', 'irrelevant'):
        raise ValueError('请选择有效的反馈。')
    with digest.store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        snapshot = digest._day_summary(db, day, digest.clock())
        scopes = _scopes(digest._targets(db))
        messages = {msg.id: msg for msg in snapshot.messages}
        for entry in snapshot.topics:
            evidence = [messages[mid] for mid in entry['evidence_ids']]
            if _entry_key(day, entry['kind'], entry['text'], evidence, scopes) != key:
                continue
            if vote is None:
                db.execute('DELETE FROM digest_feedback_votes WHERE entry_key=?', (key,))
            else:
                sources = {scopes[msg.source_id] for msg in evidence}
                scope = next(iter(sources)) if len(sources) == 1 else None
                topic = _topic(entry['text'], evidence) if scope else None
                db.execute('''INSERT INTO digest_feedback_votes(entry_key,day,scope,topic,vote,summary,evidence)
                              VALUES(?,?,?,?,?,?,?) ON CONFLICT(entry_key) DO UPDATE SET vote=excluded.vote''',
                           (key, day, scope, topic, vote, entry['text'], json.dumps(sorted(set(entry['evidence_ids'])))))
            return {'feedback_key': key, 'feedback_vote': vote}
    raise ValueError('这条摘要已经更新，请刷新后再标记。')


def _guideline(topic, vote):
    return ('优先保留' + topic + '类资讯' if vote == 'useful' else '减少' + topic + '类普通资讯')


LESS_SECONDHAND_SALES = _guideline('二手买卖', 'irrelevant')


def matches_useful_guideline(text, evidence, guidelines):
    topic = _topic(text, evidence)
    return topic is not None and _guideline(topic, 'useful') in guidelines


def approved_guidelines(db, scope):
    return tuple(_guideline(row['topic'], row['vote']) for row in db.execute(
        "SELECT topic,vote FROM digest_feedback_decisions WHERE scope=? AND state='applied' ORDER BY topic",
        (scope,)) if row['topic'] in _TOPICS)


def _public(row, name, support):
    useful = row['vote'] == 'useful'
    examples = [{'day': item['day'], 'text': item['summary']} for item in support[:3]]
    return dict(id=row['id'], state=row['state'], source_name=name,
                text=_guideline(row['topic'], row['vote']),
                reason=f"你将这个会话的 {len(support)} 条{row['topic']}摘要标为「{'有用' if useful else '无关'}」。",
                examples=examples)


def _pending(votes, excluded):
    # Rewordings, cross-window replays, and repeated clicks on overlapping
    # evidence may only count once. Conflicting ratings need further feedback.
    if len({row['vote'] for row in votes}) != 1:
        return []
    support = []
    seen = set(excluded)
    for row in votes:
        evidence = set(json.loads(row['evidence']))
        if evidence.isdisjoint(seen):
            support.append(dict(key=row['entry_key'], day=row['day'],
                                summary=row['summary'], evidence=sorted(evidence)))
            seen.update(evidence)
    return support if len(support) >= 2 else []


def _suggestions(db, targets):
    """Yield (display fields, scope/topic/direction, review-time support)."""
    scopes = _scopes(targets)
    for source_id, scope in scopes.items():
        name = targets[source_id].name
        active, excluded = set(), defaultdict(set)
        for decision in db.execute('SELECT * FROM digest_feedback_decisions WHERE scope=?', (scope,)):
            support = json.loads(decision['support'])
            if decision['state'] == 'applied':
                active.add(decision['topic'])
                yield _public(decision, name, support), decision, support
            else:
                for item in support:
                    excluded[(decision['topic'], decision['vote'])].update(item['evidence'])

        groups = defaultdict(list)
        for row in db.execute('''SELECT * FROM digest_feedback_votes WHERE scope=? AND topic IS NOT NULL
                                 ORDER BY day DESC, entry_key''', (scope,)):
            if row['topic'] not in active:
                groups[row['topic']].append(row)
        for topic, rows in groups.items():
            direction = rows[0]['vote']
            support = _pending(rows, excluded[topic, direction])
            if support:
                identifier = _hash([scope, topic, direction, sorted(item['key'] for item in support)])
                proposal = dict(id=identifier, scope=scope, topic=topic, vote=direction, state='pending')
                yield _public(proposal, name, support), proposal, support


def suggestions(digest):
    with digest.store.connection() as db:
        db.execute('BEGIN')
        return [public for public, _, _ in _suggestions(db, digest._targets(db))]


def decide(digest, suggestion_id, action):
    states = {'apply': 'applied', 'dismiss': 'dismissed', 'undo': 'undone'}
    if action not in states:
        raise ValueError('未知的偏好操作。')
    requested = states[action]
    with digest.store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        targets = digest._targets(db)
        row = db.execute('SELECT scope,state FROM digest_feedback_decisions WHERE id=?', (suggestion_id,)).fetchone()
        if row and row['scope'] in _scopes(targets).values():
            if row['state'] == requested:
                return {'id': suggestion_id, 'state': requested}
            if row['state'] == 'applied' and action == 'undo':
                db.execute("UPDATE digest_feedback_decisions SET state='undone' WHERE id=?", (suggestion_id,))
                return {'id': suggestion_id, 'state': requested}
        elif row is None and action != 'undo':
            for _, proposal, support in _suggestions(db, targets):
                if proposal['id'] == suggestion_id and proposal['state'] == 'pending':
                    db.execute('''INSERT INTO digest_feedback_decisions(id,scope,topic,vote,state,support)
                                  VALUES(?,?,?,?,?,?)''',
                               (suggestion_id, proposal['scope'], proposal['topic'], proposal['vote'], requested,
                                json.dumps(support, ensure_ascii=False)))
                    return {'id': suggestion_id, 'state': requested}
    raise ValueError('偏好建议已经更新，请刷新后再操作。')
