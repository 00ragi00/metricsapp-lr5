import unittest

from blueprints.metrics_bp import _find_col, calc_arpu, calc_revenue


class MetricsColumnsTest(unittest.TestCase):
    def test_column_matching_uses_first_case_insensitive_match(self):
        cases = (
            (["event_date", "Gross Amount", "Revenue"], ["amount", "revenue"], "Gross Amount"),
            (["User ID", "Цена"], ["user"], "User ID"),
            (["event_date"], ["revenue", "amount"], None),
        )
        for columns, keywords, expected in cases:
            with self.subTest(columns=columns, keywords=keywords):
                self.assertEqual(_find_col(columns, keywords), expected)

    def test_revenue_without_amount_reports_missing_column(self):
        self.assertEqual(
            calc_revenue(None, "unused", ["event_date"]),
            {"error": "Не найден столбец с выручкой (revenue / amount / price)"},
        )

    def test_arpu_without_user_id_reports_missing_column(self):
        self.assertEqual(
            calc_arpu(None, "unused", ["amount"]),
            {"error": "Нужны столбцы с выручкой и user_id"},
        )
