import codecs
import csv
import io
import os
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from sqlalchemy.engine import make_url


# The isolated container runner sets these before any application imports.
database_url = make_url(os.environ["DATABASE_URL"])
if database_url.get_backend_name() != "postgresql" or database_url.database != "lr7_test":
    raise RuntimeError("Integration tests require the dedicated PostgreSQL database lr7_test")
uploads = Path(os.environ["UPLOAD_DIR"])
if not uploads.is_dir() or uploads.resolve() != Path("/tmp/lr7-uploads"):
    raise RuntimeError("Integration tests require the disposable /tmp/lr7-uploads directory")

from app import app
from auth import hash_password
from database import Dataset, Project, Report, SessionLocal, User
from init_db import initialize_empty_database


CSV_DATA = (
    b"user_id,date,revenue,status\n"
    b"u1,2026-01-01,100.25,1\n"
    b"u2,2026-01-02,249.75,0\n"
    b"u1,2026-02-01,450.00,1\n"
)
TEST_PASSWORD = "Synthetic test passphrase 2026"


class MetricsWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        initialize_empty_database()

    def setUp(self):
        self.client = app.test_client()
        self.login = f"analyst-{uuid4().hex}"
        with SessionLocal() as db:
            db.add(User(login=self.login, role="analyst", first_name="LR7",
                        password_hash=hash_password(TEST_PASSWORD)))
            db.commit()
        reply = self.client.post("/login", data={"login": self.login, "password": TEST_PASSWORD})
        self.assertEqual(reply.location, "/projects/")
        name = f"LR7 {uuid4().hex}"
        reply = self.client.post("/projects/create", data={"name": name})
        self.assertEqual(reply.location, "/projects/")
        with SessionLocal() as db:
            self.project_id = db.query(Project).filter_by(name=name).one().id
        self.project_url = f"/projects/{self.project_id}"

    def upload(self, filename="sample.csv", payload=CSV_DATA):
        return self.client.post(
            f"{self.project_url}/upload",
            data={"file": (io.BytesIO(payload), filename)},
        )

    def calculate(self, *metrics):
        upload = self.upload()
        self.assertEqual(upload.status_code, 302)
        reply = self.client.post(upload.location, data={"metrics": list(metrics)})
        self.assertEqual(reply.status_code, 302)
        report_id = reply.location.rsplit("/", 1)[-1]
        with SessionLocal() as db:
            report = db.get(Report, report_id)
            self.assertEqual(report.metrics, list(metrics))
            return reply.location, report.result_json

    def test_report_note_persists_after_create_edit_and_clear(self):
        selection = self.upload()
        reply = self.client.post(selection.location, data={"metrics": ["revenue"], "note": "Первая заметка"})
        path = reply.location
        self.assertIn("Первая заметка", self.client.get(path).text)

        with self.client.session_transaction() as session:
            token = session["report_note_csrf"]
        self.assertEqual(self.client.post(path, data={"note": "Без токена"}).status_code, 400)

        reply = self.client.post(path, data={"note": "Новая заметка", "csrf_token": token})
        self.assertEqual(reply.status_code, 302)
        self.assertIn("Новая заметка", self.client.get(path).text)
        report_id = path.rsplit("/", 1)[-1]
        with SessionLocal() as db:
            self.assertEqual(db.get(Report, report_id).note, "Новая заметка")

        too_long = {"note": "a" * 501, "csrf_token": token}
        self.assertEqual(self.client.post(path, data=too_long).status_code, 422)
        self.client.post(path, data={"note": "   ", "csrf_token": token})
        with SessionLocal() as db:
            self.assertIsNone(db.get(Report, report_id).note)

    def test_other_analyst_cannot_edit_existing_report(self):
        path, _ = self.calculate("revenue")
        other = app.test_client()
        login = f"other-{uuid4().hex}"
        with SessionLocal.begin() as db:
            db.add(User(login=login, role="analyst", first_name="LR8",
                        password_hash=hash_password(TEST_PASSWORD)))
        other.post("/login", data={"login": login, "password": TEST_PASSWORD})
        read = other.get(path)
        self.assertEqual(read.status_code, 200)
        self.assertNotIn('name="note"', read.text)
        self.assertEqual(other.post(path, data={"note": "Чужая заметка"}).status_code, 403)

    def test_old_report_can_be_pinned_and_unpinned(self):
        old, _ = self.calculate("revenue")
        new, _ = self.calculate("arpu")
        self.client.get(old)
        with self.client.session_transaction() as session:
            token = session["report_note_csrf"]
        url = f"{self.project_url}/reports"
        page = self.client.get(url).text
        self.assertLess(page.index(new), page.index(old))
        reply = self.client.post(old, data={"action": "pin", "csrf_token": token})
        self.assertEqual(reply.status_code, 302)
        page = self.client.get(url).text
        self.assertLess(page.index(old), page.index(new))
        self.assertIn("Закреплён", page)
        reply = self.client.post(old, data={"action": "unpin", "csrf_token": token})
        self.assertEqual(reply.status_code, 302)
        page = self.client.get(url).text
        self.assertLess(page.index(new), page.index(old))

    def test_csv_upload_saves_original_content_and_metadata(self):
        reply = self.upload()
        self.assertEqual(reply.status_code, 302)
        with SessionLocal() as db:
            dataset = db.query(Dataset).filter_by(project_id=self.project_id).one()
            self.assertEqual(dataset.filename, "sample.csv")
            self.assertEqual(dataset.row_count, 3)
            self.assertEqual(dataset.columns, "user_id,date,revenue,status")
            self.assertEqual(Path(dataset.file_path).read_bytes(), CSV_DATA)
            self.assertEqual(reply.location, f"{self.project_url}/datasets/{dataset.id}/metrics")
        selection = self.client.get(reply.location)
        self.assertIn("revenue", selection.text)
        self.assertIn("user_id", selection.text)

    def test_empty_csv_does_not_leave_dataset_or_file(self):
        before = set(uploads.iterdir())
        reply = self.upload("empty.csv", b"")
        self.assertIn("Ошибка чтения файла", reply.text)
        with SessionLocal() as db:
            self.assertEqual(db.query(Dataset).filter_by(project_id=self.project_id).count(), 0)
        self.assertEqual(set(uploads.iterdir()), before)

    def test_revenue_total_and_monthly_sums(self):
        _, results = self.calculate("revenue")
        self.assertEqual(results["revenue"]["total"], 800.0)
        self.assertEqual(results["revenue"]["monthly"], {"2026-01": 350.0, "2026-02": 450.0})

    def test_report_displays_saved_metrics(self):
        path, results = self.calculate("revenue", "arpu")
        self.assertEqual(results["arpu"]["value"], 400.0)
        report = self.client.get(path)
        self.assertIn("sample.csv", report.text)
        self.assertIn('id="chart-revenue"', report.text)
        self.assertIn(f'>{results["revenue"]["total"]}</div>', report.text)
        self.assertIn(">400.0</div>", report.text)
        report_list = self.client.get(f"{self.project_url}/reports")
        self.assertIn(path, report_list.text)
        self.assertIn("sample.csv", report_list.text)

    def test_csv_export_matches_saved_values_and_has_bom(self):
        path, results = self.calculate("revenue", "arpu")
        report_id = path.rsplit("/", 1)[-1]
        reply = self.client.get(f"{path}/export/csv")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.mimetype, "text/csv")
        self.assertTrue(reply.data.startswith(codecs.BOM_UTF8))
        self.assertIn(f"report_{report_id[:8]}.csv", reply.headers["Content-Disposition"])
        header, *rows = csv.reader(io.StringIO(reply.data.decode("utf-8-sig")))
        self.assertEqual(header, ["Metric", "Value"])
        self.assertEqual([metric for metric, _ in rows], ["revenue", "arpu"])
        expected = {"revenue": results["revenue"]["total"], "arpu": results["arpu"]["value"]}
        for metric, value in rows:
            with self.subTest(metric=metric):
                self.assertEqual(Decimal(value), Decimal(str(expected[metric])))
