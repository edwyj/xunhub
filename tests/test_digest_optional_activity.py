import unittest

from xunhub.digest_policy import scheduled_optional_activity, scheduled_scoped_attendance


class ScheduledOptionalActivityTests(unittest.TestCase):
    def test_explicit_public_voluntary_activities(self):
        for text in (
            '周六14:10至15:40在文化馆二楼开放手工修复演示，感兴趣的同学自愿到场观看。',
            '明天19:00在图书馆报告厅举行科普讲座，同学可自愿参加。',
            '11月15日14点地点：学生活动中心。开展无障碍设计工作坊，无需报名可直接入场。',
            '另有仪器演示，周四14:00在实验楼B214，想看的同学可以旁听。',
        ):
            with self.subTest(text=text):
                self.assertTrue(scheduled_optional_activity(text))

    def test_leaves_ambiguous_or_inactive_activities_to_other_rules(self):
        for text in (
            '听说周六14:10在文化馆开放修复演示，可以自愿参加？',
            '周六14:10在文化馆开放修复演示，原可自愿参加，现已取消。',
            '周六14:10在文化馆开放修复演示，可以自愿参加吗',
            '暂定周六14:10在文化馆开放修复演示，可自愿参加。',
            '周六在文化馆开放修复演示，可以自愿参加。',
            '14:10在文化馆开放修复演示，可以自愿参加。',
            '周六14:10举办修复演示，自愿参加。',
            '周六14:10在文化馆附近聚餐，感兴趣就自愿参加。',
            '周六14:10在文化馆举办修复演示，全体到场签到。',
            '无需报名，凭校园卡进南门即可。',
        ):
            with self.subTest(text=text):
                self.assertFalse(scheduled_optional_activity(text))

    def test_scoped_attendance_needs_a_concrete_active_notice(self):
        notice = '周四14:00在综合楼A105做新成员安全培训。仅新加入且线上测验没过的同学需要到场。'
        self.assertTrue(scheduled_scoped_attendance(notice))
        for variant in ('暂定' + notice, notice.replace('综合楼A105', '那里'),
                        notice.replace('仅新加入且线上测验没过的同学需要到场。', '我会到场。')):
            self.assertFalse(scheduled_scoped_attendance(variant))
