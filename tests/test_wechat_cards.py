"""Fictional cards; visible fields never include quotes or hidden metadata."""
import unittest

from xunhub.wechat_cards import parse_card


def card(kind='33', title='课堂打卡', description='请在微信打开并核对要求', extra=''):
    return (f'<msg><appmsg><title><![CDATA[{title}]]></title><des>{description}</des>'
            f'<type>{kind}</type>{extra}</appmsg></msg>')


class WechatCardTests(unittest.TestCase):
    def test_mini_program_keeps_only_visible_title_and_description(self):
        value = parse_card('wxid_fictional:\n' + card(extra=
            '<url>https://fiction.invalid/签到</url><weappinfo><pagepath>旧签到</pagepath></weappinfo>'))
        self.assertEqual(value.text, '课堂打卡\n请在微信打开并核对要求')
        self.assertEqual(value.kind, '33')
        self.assertTrue(value.parsed)
        self.assertNotIn('旧签到', value.text)
        self.assertNotIn('fiction.invalid', value.text)

    def test_quoted_reply_retains_own_title_without_old_requirement(self):
        value = parse_card(card('57', '收到', '引用说明：今晚签到',
                                '<refermsg><content>今晚签到</content></refermsg>'))
        self.assertEqual(value.text, '收到')
        self.assertEqual(value.kind, '57')
        self.assertFalse(value.parsed)

    def test_unknown_card_can_be_read_without_becoming_supported_type(self):
        value = parse_card(card('62', '虚构卡片标题', ''))
        self.assertEqual(value.text, '虚构卡片标题')
        self.assertEqual(value.kind, '62')

    def test_no_hidden_quote_can_enable_a_supported_card(self):
        value = parse_card(card(extra='<refermsg><content>旧签到</content></refermsg>'))
        self.assertFalse(value.parsed)

    def test_unsafe_ambiguous_oversized_and_nested_fields_are_rejected(self):
        for content in (card() + card(), '任意前缀' + card(), card(title='x' * 501),
                        card(description='x' * 2001), card(extra='<title>第二标题</title>'),
                        card().replace('<type>33</type>', '<type>33</type><type>5</type>'),
                        card().replace('<des>', '<des><hidden>').replace('</des>', '</hidden></des>'),
                        '<!DOCTYPE msg [<!ENTITY x "签到">]>' + card(title='&x;'),
                        card(title='<b>签到</b>'), card() * 1000, '<not-xml', '', None):
            with self.subTest(content=str(content)[:40]):
                self.assertIsNone(parse_card(content))


if __name__ == '__main__':
    unittest.main()
