"""Small, deterministic wording distinctions; no sender or task inference.

Commands are considered per clause before completion/feedback filtering. A
question in one clause cannot suppress a separate explicit new requirement.
Unclassified wording keeps the existing conservative analysis baseline.
"""
from dataclasses import dataclass
import re
from typing import Literal


@dataclass(frozen=True)
class NoticeIntent:
    kind: Literal['request', 'feedback', 'question', 'change', 'ambiguous']
    reason: str


_CLAUSES = re.compile(r'[^，,。;；!！?？\n]+[，,。;；!！?？\n]?')
_DIRECT_QUESTION = re.compile(
    r'请问|想问|问一下|问下|询问|是不是|要不要|[?？]|'
    r'(?:[吗么]|(?:了|过)没(?:有)?)\s*[，,。;；!！]?\s*$')
_QUESTION_CONTENT = re.compile(r'哪里|在哪|怎么|如何|是否|能否')
_ACTION = r'(?:签到|打卡|提交|上交|填报|报名|缴费|核对|完成)'
_COMMAND_MARKER = r'(?:请(?!问|教)|务必|必须|记得|抓紧|赶紧|尽快|及时|勿|不要|不得)'
_COMMAND = re.compile(_COMMAND_MARKER)
_REQUEST = re.compile(
    r'(?:' + _COMMAND_MARKER + r'|(?<![无不])(?:还|仍)?需(?:要)?)'
    r'.{0,100}' + _ACTION + r'|'
    + _ACTION + r'.{0,30}(?:抓紧|赶紧|尽快|及时|务必)|'
    r'(?:通知|要求)[：:].{0,80}(?:之前|前|截止|最晚).{0,16}' + _ACTION + r'|'
    r'(?:全体|同学|大家|通知).{0,80}(?:完成|成功).{0,8}后.{0,16}(?:提交|上交|填报|报名|缴费)')
_CHANGE = re.compile(r'取消|更正|改期|改为|改到|延长|延期|停课|(?:不用|无需|不必)(?:再)?(?:签到|打卡)')
_FAILED = re.compile(
    r'(?:没(?:有)?|未|无法|不能|失败).{0,20}(?:签到|打卡)|'
    r'(?:签到|打卡).{0,12}(?:失败|未(?:能)?成功|没(?:有)?成功|(?:未(?:能)?|没(?:有)?)完成)')
_COMPLETED = re.compile(
    r'(?:已经|已)(?:完成了?)?(?:签到|打卡)|'
    r'(?:签到|打卡)(?:(?:已经|已)?完成|成功)|'
    r'(?:我|本人).{0,24}(?:签到|打卡)(?:了|啦|完)')


def _question_clause(clause: str) -> bool:
    if _DIRECT_QUESTION.search(clause):
        return True
    question = _QUESTION_CONTENT.search(clause)
    if question:
        command = _COMMAND.search(clause)
        # "Please check whether ..." has an imperative main clause. The
        # embedded information question is the object of that instruction.
        return command is None or command.start() > question.start()
    return False


def classify_notice(text: str) -> NoticeIntent:
    clauses = [match[0].strip() for match in _CLAUSES.finditer(text)]
    statements = [clause for clause in clauses if not _question_clause(clause)]
    if any(_CHANGE.search(clause) for clause in statements):
        return NoticeIntent('change', 'explicit_change')
    if any(_REQUEST.search(clause) for clause in statements):
        return NoticeIntent('request', 'explicit_request')
    if any(_question_clause(clause) for clause in clauses):
        return NoticeIntent('question', 'question_without_new_request')
    if _FAILED.search(text):
        return NoticeIntent('feedback', 'failed_or_incomplete')
    if _COMPLETED.search(text):
        return NoticeIntent('feedback', 'completed')
    return NoticeIntent('ambiguous', 'no_explicit_intent')
