import unittest
from app import seed, leave, reply, coverage, hours, parse_message


class StaffingTests(unittest.TestCase):
    def test_normal_and_duplicate(self):
        s = seed()
        self.assertEqual(coverage(s), [])
        leave(s, 'E1', '2026-11-29', 7, 11)
        self.assertEqual(s['events'][0]['candidate'], 'E2')
        reply(s, 'EV1', 'E2', 'yes')
        self.assertEqual(coverage(s), [])
        self.assertEqual(hours(s, 'E2'), 36)
        with self.assertRaises(ValueError):
            reply(s, 'EV1', 'E2', 'yes')

    def test_refusal_and_limit(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 7, 11)
        self.assertTrue(any('周工时' in ' '.join(x['reasons']) for x in s['events'][0]['excluded'] if x['employee'] == 'E4'))
        reply(s, 'EV1', 'E2', 'no', '有课')
        self.assertEqual(s['events'][0]['candidate'], 'E3')
        reply(s, 'EV1', 'E3', 'no')
        self.assertEqual(s['events'][0]['status'], '待店长审批')
        self.assertEqual(len(coverage(s)), 4)

    def test_partial_leave(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 8, 10)
        self.assertEqual(len(coverage(s)), 2)
        reply(s, 'EV1', 'E2', 'yes')
        self.assertEqual(coverage(s), [])
        self.assertEqual(hours(s, 'E1'), 34)

    def test_revalidate(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 7, 11)
        s['employees'][1]['other_hours'] = 39
        reply(s, 'EV1', 'E2', 'yes')
        self.assertEqual(s['events'][0]['candidate'], 'E3')
        self.assertFalse(any(x['employee'] == 'E2' for x in s['shifts']))

    def test_new_leave_invalidates_invitation(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 7, 11)
        leave(s, 'E2', '2026-11-29', 7, 11)
        self.assertEqual(s['events'][0]['candidate'], 'E3')
        with self.assertRaises(ValueError):
            reply(s, 'EV1', 'E2', 'yes')

    def test_parse(self):
        self.assertEqual(parse_message(seed(), '小李 2026-11-29 7到11点请假', '2026-11-28'), ('E1', '2026-11-29', 7, 11))
        self.assertEqual(parse_message(seed(), '小李明天7到11点请假', '2026-11-28'), ('E1', '2026-11-29', 7, 11))
        with self.assertRaises(ValueError):
            parse_message(seed(), '明天来不了', '2026-11-28')


if __name__ == '__main__':
    unittest.main()
