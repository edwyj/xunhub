"""Fictional bounded QQ card inputs; no client access or URL fetches."""
import json
import unittest

from xunhub.qq_cards import parse_qq_json_card


def payload(app='com.tencent.structmsg', view='news', **changes):
    value = {'app': app, 'view': view,
             'meta': {'news': {'title': '虚构通知', 'desc': '请查看原消息',
                               'jumpUrl': 'https://example.invalid/notice'}}}
    value.update(changes)
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


class QQCardTests(unittest.TestCase):
    def test_link_exposes_only_fixed_visible_fields(self):
        result = parse_qq_json_card(payload(prompt='秘密提示',
                                           config={'token': '秘密令牌', 'ctime': 1}))
        self.assertEqual(result, {'kind': 'link', 'title': '虚构通知',
                                  'description': '请查看原消息',
                                  'url': 'https://example.invalid/notice'})

    def test_miniapp_uses_share_description_as_title_and_brand_as_optional_name(self):
        value = payload(app='com.tencent.miniapp_01',
                        view='view_8C8E89B49BE609866298ADDFF2DBABA4',
                        meta={'detail_1': {'desc': '虚构分享标题', 'title': '虚构应用',
                                           'qqdocurl': 'https://example.invalid/miniapp',
                                           'appid': '秘密标识'}}, prompt='不要展示的提示')
        self.assertEqual(parse_qq_json_card(value),
                         {'kind': 'miniapp', 'title': '虚构分享标题',
                          'description': '', 'app_name': '虚构应用',
                          'url': 'https://example.invalid/miniapp'})
        value = payload(app='com.tencent.miniapp_01',
                        view='view_8C8E89B49BE609866298ADDFF2DBABA4',
                        meta={'detail_1': {'desc': '独立分享标题'}})
        self.assertEqual(parse_qq_json_card(value),
                         {'kind': 'miniapp', 'title': '独立分享标题', 'description': ''})

    def test_feed_uses_only_visible_fields_and_first_safe_destination(self):
        value = payload(app='com.tencent.feed.lua', view='feed',
                        meta={'feed': {'title': '虚构动态', 'forwardMessage': '动态简介',
                                       'jumpUrl': 'javascript:alert(1)',
                                       'pcJumpUrl': 'https://example.invalid/pc',
                                       'legacyUrl': 'https://example.invalid/legacy',
                                       'token': '秘密令牌'}})
        self.assertEqual(parse_qq_json_card(value),
                         {'kind': 'feed', 'title': '虚构动态', 'description': '动态简介',
                          'url': 'https://example.invalid/pc'})
        value = payload(app='com.tencent.feed.lua', view='feed',
                        meta={'feed': {'title': '无描述动态', 'jumpUrl': None,
                                       'pcJumpUrl': 'ftp://example.invalid/file',
                                       'legacyUrl': 'http://example.invalid/legacy'}})
        self.assertEqual(parse_qq_json_card(value),
                         {'kind': 'feed', 'title': '无描述动态', 'description': '',
                          'url': 'http://example.invalid/legacy'})

    def test_unsupported_app_view_or_schema_never_searches_arbitrary_strings(self):
        values = [payload(app='com.tencent.multimsg'), payload(app='unknown'),
                  payload(view='forward'), payload(view=None), payload(view='NEWS'),
                  payload(meta={'other': {'title': '不可递归拾取'}}),
                  payload(meta=[]), payload(meta={'news': []}),
                  payload(meta={'news': {'desc': '描述不能代替标题'}}),
                  payload(meta={'news': {'title': ' \n\t '}}),
                  payload(meta={'news': {'title': 123}}),
                  payload(meta={'news': {'title': '标题', 'desc': {'nested': '伪正文'}}}),
                  b'{"app":"com.tencent.structmsg","meta":{"news":{"title":"x"}}}',
                  b'[]', b'null', b'"not an object"']
        for value in values:
            with self.subTest(value=value[:70]):
                self.assertIsNone(parse_qq_json_card(value))

    def test_strict_literal_utf8_json_rejects_other_representations_and_bad_values(self):
        values = [None, 'not bytes', b'', b'\xff\xfe', b'\xef\xbb\xbf' + payload(),
                  b'{&quot;app&quot;:&quot;com.tencent.structmsg&quot;}',
                  b'\x78\x9ccompressed', b'{} trailing', payload() + b'{}',
                  b'{"app":"com.tencent.structmsg","app":"com.tencent.structmsg"}',
                  b'{"app":"com.tencent.structmsg","view":"news","meta":{"news":'
                  b'{"title":"first","title":"second"}}}',
                  payload(extra=float('nan')), payload(extra=float('inf')),
                  payload().replace(b'"view": "news"', b'"extra": 1e999, "view": "news"')]
        for value in values:
            with self.subTest(value=str(value)[:80]):
                self.assertIsNone(parse_qq_json_card(value))

    def test_invalid_unicode_and_non_whitespace_controls_reject_whole_card(self):
        for text in ('\ud800', '\udfff', 'bad\x00text', 'bad\x1ftext', 'bad\x7ftext',
                     'bad\x85text'):
            with self.subTest(text=repr(text)):
                value = json.dumps({'app': 'com.tencent.structmsg', 'view': 'news',
                                    'meta': {'news': {'title': '正常标题'}},
                                    'ignored': text}).encode('utf-8')
                self.assertIsNone(parse_qq_json_card(value))
        invalid_key = payload().replace(b'"app"', b'"\\ud800"')
        self.assertIsNone(parse_qq_json_card(invalid_key))

    def test_whitespace_is_readable_and_truncation_is_explicit_within_field_limits(self):
        value = payload(meta={'news': {'title': ' \n  虚构\t 标题 \r\n',
                                      'desc': ' 首行\r\n\t次行 \r\n\r\n 尾行 '}})
        self.assertEqual(parse_qq_json_card(value),
                         {'kind': 'link', 'title': '虚构 标题',
                          'description': '首行\n次行\n\n尾行'})
        result = parse_qq_json_card(payload(meta={'news': {'title': '题' * 500,
                                                         'desc': '文' * 3000}}))
        self.assertEqual(len(result['title']), 240)
        self.assertEqual(len(result['description']), 2000)
        self.assertIn('截断', result['title'])
        self.assertIn('截断', result['description'])
        result = parse_qq_json_card(payload(app='com.tencent.miniapp_01',
                       view='view_8C8E89B49BE609866298ADDFF2DBABA4',
                       meta={'detail_1': {'desc': '标题', 'title': '牌' * 500}}))
        self.assertEqual(len(result['app_name']), 240)
        self.assertIn('截断', result['app_name'])

    def test_unsafe_or_oversized_url_is_omitted_without_losing_visible_title(self):
        for url in ('javascript:alert(1)', 'ftp://example.invalid/x', '//example.invalid',
                    'https:///missing-host', 'https://user:password@example.invalid',
                    'https://example.invalid/\nsecret', ' https://example.invalid',
                    'https://example.invalid/path with space',
                    'https://example.invalid:bad/path',
                    'https://example.invalid\\path',
                    'https://example.invalid/' + 'a' * 4096):
            with self.subTest(url=url[:70]):
                result = parse_qq_json_card(payload(meta={'news': {'title': '安全标题',
                                                                  'jumpUrl': url}}))
                self.assertEqual(result, {'kind': 'link', 'title': '安全标题',
                                          'description': ''})

    def test_size_depth_and_node_exhaustion_fail_closed(self):
        under_limit = payload(padding='a')
        self.assertIsNotNone(parse_qq_json_card(under_limit + b' ' * (65536 - len(under_limit))))
        self.assertIsNone(parse_qq_json_card(under_limit + b' ' * (65537 - len(under_limit))))
        nested = 0
        for _ in range(14):
            nested = [nested]
        self.assertIsNotNone(parse_qq_json_card(payload(padding=nested)))
        self.assertIsNone(parse_qq_json_card(payload(padding=[nested])))
        self.assertIsNone(parse_qq_json_card(payload(padding=[0] * 2048)))
        self.assertIsNone(parse_qq_json_card(b'[' * 5000 + b'0' + b']' * 5000))


if __name__ == '__main__':
    unittest.main()
