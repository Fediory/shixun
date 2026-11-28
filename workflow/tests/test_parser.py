import unittest
from datetime import date

from workflow.api import parse_leave_message


EMPLOYEES = [
    {"id": "E1", "name": "小李"},
    {"id": "E2", "name": "小王"},
]
CONTEXT = {"employees": EMPLOYEES, "today": "2026-11-28"}


class ParserTests(unittest.TestCase):
    def test_structured_payload_is_normalised(self):
        response = parse_leave_message(
            {
                "employee": "小李",
                "date": "2026-11-29",
                "start": "7点",
                "end": 11,
                "reason": "发烧",
            },
            CONTEXT,
        )
        self.assertTrue(response["ok"])
        self.assertEqual(response["code"], "OK")
        self.assertEqual(
            response["fields"],
            {
                "employee_id": "E1",
                "date": "2026-11-29",
                "start": 7,
                "end": 11,
                "reason": "发烧",
                "source_message": "",
            },
        )

        iso = parse_leave_message(
            {
                "employee_id": "E1",
                "start_at": "2026-11-29T07:00:00+08:00",
                "end_at": "2026-11-29T11:00:00+08:00",
                "role": "senior",
            },
            CONTEXT,
        )
        self.assertTrue(iso["ok"])
        self.assertEqual(iso["fields"]["date"], "2026-11-29")
        self.assertEqual(iso["fields"]["role"], "senior")

    def test_chinese_text_and_relative_date(self):
        response = parse_leave_message(
            "小李明天 7点到11点请假，原因：发烧",
            CONTEXT,
        )
        self.assertTrue(response["ok"])
        self.assertEqual(response["fields"]["employee_id"], "E1")
        self.assertEqual(response["fields"]["date"], "2026-11-29")
        self.assertEqual((response["fields"]["start"], response["fields"]["end"]), (7, 11))
        self.assertEqual(response["fields"]["reason"], "发烧")

    def test_employee_id_and_ascii_time_range_are_supported(self):
        response = parse_leave_message("E2 2026-11-30 07:00-11:00 请假", CONTEXT)
        self.assertTrue(response["ok"])
        self.assertEqual(response["fields"]["employee_id"], "E2")
        self.assertEqual(response["fields"]["start"], 7)
        self.assertEqual(response["fields"]["end"], 11)

        without_directory = parse_leave_message(
            {
                "employee_id": "E2",
                "date": "2026-11-30",
                "start": 7,
                "end": 11,
            },
            {},
        )
        self.assertTrue(without_directory["ok"])
        self.assertEqual(without_directory["fields"]["employee_id"], "E2")

    def test_missing_fields_return_questions(self):
        response = parse_leave_message("小李请假", CONTEXT)
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "NEEDS_INPUT")
        self.assertEqual(response["missing"], ["date", "start", "end"])
        self.assertEqual(len(response["questions"]), 3)

    def test_unknown_or_ambiguous_employee_is_reported(self):
        unknown = parse_leave_message("小陈 2026-11-29 7到11点请假", CONTEXT)
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["code"], "NEEDS_INPUT")
        self.assertIn("employee_id", unknown["missing"])

        ambiguous_context = {
            "employees": [
                {"id": "E1", "name": "小李"},
                {"id": "E2", "name": "小李"},
            ],
            "today": "2026-11-28",
        }
        ambiguous = parse_leave_message("小李 2026-11-29 7到11点请假", ambiguous_context)
        self.assertFalse(ambiguous["ok"])
        self.assertEqual(ambiguous["code"], "INVALID_INPUT")

    def test_invalid_date_and_time_are_rejected(self):
        bad_date = parse_leave_message("E1 2026-02-30 7到11点请假", CONTEXT)
        self.assertFalse(bad_date["ok"])
        self.assertEqual(bad_date["code"], "INVALID_INPUT")

        bad_time = parse_leave_message("E1 2026-11-29 11到7点请假", CONTEXT)
        self.assertFalse(bad_time["ok"])
        self.assertEqual(bad_time["code"], "INVALID_INPUT")

    def test_model_fallback_is_validated_and_timeout_is_safe(self):
        context = dict(CONTEXT)
        context["model_client"] = lambda message, ctx: {
            "employee_id": "E1",
            "date": "2026-11-29",
            "start": 7,
            "end": 11,
        }
        response = parse_leave_message("请假", context)
        self.assertTrue(response["ok"])
        self.assertEqual(response["fields"]["employee_id"], "E1")

        partial_context = dict(CONTEXT)
        partial_context["model_client"] = lambda message, ctx: {"date": "2026-11-29"}
        partial = parse_leave_message("小李 7点到11点请假", partial_context)
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["fields"]["date"], "2026-11-29")

        timeout_context = dict(CONTEXT)
        timeout_context["model_client"] = lambda message, ctx: (_ for _ in ()).throw(TimeoutError())
        timeout_context["model_required"] = True
        timeout = parse_leave_message("请假", timeout_context)
        self.assertFalse(timeout["ok"])
        self.assertEqual(timeout["code"], "MODEL_UNAVAILABLE")

    def test_model_failure_falls_back_to_questions_when_not_required(self):
        context = dict(CONTEXT)
        context["model_client"] = lambda message, ctx: (_ for _ in ()).throw(TimeoutError())
        response = parse_leave_message("请假", context)
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "NEEDS_INPUT")
        self.assertTrue(response["questions"])

    def test_required_model_without_configuration_is_unavailable(self):
        response = parse_leave_message(
            "小李明早请假",
            dict(CONTEXT, model_required=True),
        )
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "MODEL_UNAVAILABLE")
        self.assertTrue(response["questions"])

    def test_non_zero_minutes_are_rejected_in_integer_hour_demo(self):
        response = parse_leave_message("E1 2026-11-29 07:30-11:00 请假", CONTEXT)
        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
