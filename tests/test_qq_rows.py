"""QQ row parsing contracts, using an anonymous UIA-shaped tree.

The fixtures include real observed QQNT container classes, rather than a mock
of the extraction result. No real sender, group, or message text is included.
"""
import unittest
from types import SimpleNamespace

from xunhub.qq_rows import extract_qq_rows


class UiNode:
    def __init__(self, kind='Group', class_name='', text='', children=(), identity=1):
        self.element_info = SimpleNamespace(control_type=kind, runtime_id=(42, identity))
        self._class_name = class_name
        self._text = text
        self._children = list(children)

    def class_name(self):
        return self._class_name

    def window_text(self):
        return self._text

    def children(self, control_type=None):
        return [child for child in self._children
                if control_type is None or child.element_info.control_type == control_type]

    def descendants(self, control_type=None):
        result = []
        for child in self._children:
            if control_type is None or child.element_info.control_type == control_type:
                result.append(child)
            result.extend(child.descendants(control_type))
        return result


def text(value):
    return UiNode(kind='Text', text=value)


def row(identity, body, before=()):
    return UiNode(class_name='message', identity=identity, children=[
        *before, UiNode(class_name='message-container message-container--mix-or-markdown', children=[
            UiNode(class_name='avatar-span', children=[text('发送者甲')]),
            UiNode(class_name='msg-content-container container--others mix-message__container', children=body),
        ]),
    ])


class QqRowsTests(unittest.TestCase):
    def test_body_excludes_sender_and_explicit_timestamp_controls(self):
        root = UiNode(children=[row(7, [text('今晚20:00前请签到')], before=[
            UiNode(class_name='message__timestamp no-copy', children=[text('昨天 19:30')]),
        ])])
        self.assertEqual(extract_qq_rows(root), ([('(42, 7)', '今晚20:00前请签到')], set()))

    def test_gray_tip_is_excluded_even_if_its_text_looks_urgent(self):
        system = UiNode(class_name='message', identity=2, children=[
            UiNode(class_name='gray-tip-message no-copy', children=[text('已撤回一条签到通知')]),
        ])
        root = UiNode(children=[system, row(3, [text('下周安排')])])
        self.assertEqual(extract_qq_rows(root), ([('(42, 3)', '下周安排')], set()))

    def test_picture_without_text_remains_an_unread_attachment(self):
        image = UiNode(kind='Image', class_name='opaque-style pic-element')
        root = UiNode(children=[row(9, [image])])
        self.assertEqual(extract_qq_rows(root), ([('(42, 9)', '')], {'(42, 9)'}))

    def test_emoji_image_is_not_an_attachment(self):
        emoji = UiNode(class_name='face-element', children=[
            UiNode(kind='Image', class_name='face-element__icon'),
        ])
        root = UiNode(children=[row(10, [text('收到'), emoji])])
        self.assertEqual(extract_qq_rows(root), ([('(42, 10)', '收到')], set()))

    def test_explicit_file_and_video_cards_are_retained(self):
        root = UiNode(children=[
            row(11, [UiNode(class_name='file-element', children=[text('通知.pdf')])]),
            row(12, [UiNode(class_name='video-element')]),
        ])
        self.assertEqual(extract_qq_rows(root), (
            [('(42, 11)', '通知.pdf'), ('(42, 12)', '')], {'(42, 11)', '(42, 12)'}))

    def test_quote_evidence_and_time_in_body_are_retained(self):
        quote = UiNode(class_name='reply-element no-copy', children=[text('引用：今天18:00截止')])
        root = UiNode(children=[row(13, [quote, text('延期至明天18:00')])])
        self.assertEqual(extract_qq_rows(root), (
            [('(42, 13)', '引用：今天18:00截止\n延期至明天18:00')], set()))

    def test_distinct_rows_with_identical_text_keep_their_identities(self):
        root = UiNode(children=[row(14, [text('请签到')]), row(15, [text('请签到')])])
        self.assertEqual(extract_qq_rows(root), (
            [('(42, 14)', '请签到'), ('(42, 15)', '请签到')], set()))

    def test_unknown_message_shape_keeps_text_but_explicit_timestamp_does_not(self):
        unknown = UiNode(class_name='message', identity=16, children=[
            UiNode(class_name='message__timestamp no-copy', children=[text('今天 10:00')]),
            UiNode(class_name='future-body', children=[text('新格式的通知')]),
        ])
        root = UiNode(children=[unknown])
        self.assertEqual(extract_qq_rows(root), ([('(42, 16)', '新格式的通知')], set()))


if __name__ == '__main__':
    unittest.main()
