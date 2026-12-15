import os
import unittest

if os.environ.get("DATABASE_URL") != "sqlite://":
    raise RuntimeError("Run these tests with DATABASE_URL=sqlite://")

from app import app
from auth import create_token
from database import Dataset, Project, Report, SessionLocal, User
from init_db import initialize_empty_database


class ReportSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        initialize_empty_database()
        with SessionLocal() as db:
            user = User(login="report-search-test", first_name="Test", password_hash="unused")
            project = Project(name="Проверка поиска", owner=user)
            db.add_all([user, project])
            db.flush()
            for filename in ("Выручка.csv", "orders.csv", "discount_100%.csv"):
                dataset = Dataset(
                    project_id=project.id,
                    user_id=user.id,
                    filename=filename,
                    file_path=filename,
                )
                db.add(dataset)
                db.flush()
                db.add(Report(project_id=project.id, dataset_id=dataset.id, metrics=["revenue"]))
            db.commit()
            cls.path = f"/projects/{project.id}/reports"
            cls.client = app.test_client()
            cls.client.set_cookie("access_token", create_token({"sub": user.id, "role": user.role}))

    def test_partial_case_insensitive_search(self):
        response = self.client.get(self.path, query_string={"q": "  ВЫРУЧ  "})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Выручка.csv", response.text)
        self.assertNotIn("orders.csv", response.text)

    def test_blank_search_lists_all_reports(self):
        response = self.client.get(self.path, query_string={"q": "  "})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Выручка.csv", response.text)
        self.assertIn("orders.csv", response.text)

    def test_percent_is_a_literal(self):
        response = self.client.get(self.path, query_string={"q": "%"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("discount_100%.csv", response.text)
        self.assertNotIn("orders.csv", response.text)

    def test_no_matches_displays_search_message(self):
        response = self.client.get(self.path, query_string={"q": "missing"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("отчёты не найдены", response.text)
        self.assertNotIn("orders.csv", response.text)
