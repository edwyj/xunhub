"""Screen-to-screen OCR comparison, without a capture device or real chats."""
import unittest

from xunhub.ocr_cursor import OCRCursor


BASE = '\n'.join([
    '班级事务通知测试',
    '本周事务统一安排如下',
    '请全体同学核对登记信息',
    '签到窗口即将开放',
])


class OcrCursorTests(unittest.TestCase):
    def cursor(self):
        return OCRCursor()

    def test_first_frame_is_baseline_not_live_increment(self):
        cursor = self.cursor()
        self.assertEqual(cursor.observe(BASE), {'content': BASE, 'kind': 'baseline'})

    def test_same_normalized_screen_is_unchanged(self):
        cursor = self.cursor()
        cursor.observe(BASE.replace('\n', '\r\n') + '\r\n')
        self.assertEqual(cursor.observe(BASE), {'content': '', 'kind': 'unchanged'})

    def test_stable_full_prefix_detects_new_lines_and_keeps_repeated_text(self):
        cursor = self.cursor()
        cursor.observe(BASE)
        appended = BASE + '\n请及时签到\n请及时签到'
        self.assertEqual(cursor.observe(appended), {
            'content': '请及时签到\n请及时签到', 'kind': 'increment'})

    def test_scroll_overlap_requires_multiple_exact_rich_lines(self):
        cursor = self.cursor()
        cursor.observe('这是将滚动离开的开头\n' + BASE)
        new_screen = BASE + '\n登记入口已开放'
        self.assertEqual(cursor.observe(new_screen), {
            'content': '登记入口已开放', 'kind': 'increment'})

    def test_one_short_shared_line_does_not_prove_new_messages(self):
        cursor = self.cursor()
        cursor.observe('同学甲\n收到')
        current = '收到\n同学乙\n请签到'
        self.assertEqual(cursor.observe(current), {'content': current, 'kind': 'uncertain'})

    def test_repeated_only_overlap_is_ambiguous_even_when_long(self):
        cursor = self.cursor()
        repeated = '\n'.join(['请大家及时核对自己的登记信息'] * 4)
        cursor.observe(repeated)
        current = repeated + '\n入口开放'
        self.assertEqual(cursor.observe(current), {'content': current, 'kind': 'uncertain'})

    def test_changed_old_line_does_not_turn_the_whole_screen_into_new_notice(self):
        cursor = self.cursor()
        cursor.observe(BASE)
        current = BASE.replace('核对登记信息', '核对登汜信息')
        self.assertEqual(cursor.observe(current), {'content': current, 'kind': 'uncertain'})

    def test_truncation_is_uncertain_and_repeated_frame_recovers(self):
        cursor = self.cursor()
        cursor.observe(BASE)
        current = '\n'.join(BASE.splitlines()[1:])
        self.assertEqual(cursor.observe(current), {'content': current, 'kind': 'uncertain'})
        self.assertEqual(cursor.observe(current), {'content': '', 'kind': 'unchanged'})
        self.assertEqual(cursor.observe(current + '\n请及时签到'), {
            'content': '请及时签到', 'kind': 'increment'})

    def test_unrelated_frame_is_uncertain_then_can_anchor_later_increment(self):
        cursor = self.cursor()
        cursor.observe(BASE)
        other = '\n'.join([
            '教务消息识别测试窗口',
            '新的一页内容已经显示',
            '请核对附件中的具体安排',
            '本页旧内容还不能认作实时通知',
        ])
        self.assertEqual(cursor.observe(other), {'content': other, 'kind': 'uncertain'})
        self.assertEqual(cursor.observe(other + '\n刚追加的通知'), {
            'content': '刚追加的通知', 'kind': 'increment'})

    def test_blank_frame_does_not_destroy_last_valid_anchor(self):
        cursor = self.cursor()
        cursor.observe(BASE)
        self.assertEqual(cursor.observe(' \r\n '), {'content': '', 'kind': 'uncertain'})
        self.assertEqual(cursor.observe(BASE + '\n下一条通知'), {
            'content': '下一条通知', 'kind': 'increment'})

    def test_edited_last_line_or_massive_ocr_changes_are_uncertain(self):
        cursor = self.cursor()
        cursor.observe(BASE)
        edited = BASE.replace('即将开放', '已经开放')
        self.assertEqual(cursor.observe(edited), {'content': edited, 'kind': 'uncertain'})
        garbled = '班汲事各遁知\n夲周事劳统—安搏\n请全体同字核対\n兰签窗冂巳井放'
        self.assertEqual(cursor.observe(garbled), {'content': garbled, 'kind': 'uncertain'})

    def test_repeated_rich_overlap_block_is_not_a_unique_scroll_anchor(self):
        cursor = self.cursor()
        block = '\n'.join(BASE.splitlines()[1:])
        cursor.observe(block + '\n' + block)
        current = block + '\n刚追加的通知'
        self.assertEqual(cursor.observe(current), {'content': current, 'kind': 'uncertain'})

    def test_truncated_suffix_is_not_reinterpreted_using_weaker_overlap(self):
        cursor = self.cursor()
        block = '\n'.join(BASE.splitlines()[1:])
        cursor.observe('已滚动离开的第一条\n' + block + '\n' + block)
        self.assertEqual(cursor.observe(block), {'content': block, 'kind': 'uncertain'})


if __name__ == '__main__':
    unittest.main()
