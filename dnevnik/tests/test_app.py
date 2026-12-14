"""Integration tests for the diary app; all writes go to a temporary SQLite DB."""

import os
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))
TEST_STORAGE = tempfile.TemporaryDirectory(prefix="dnevnik-test-")
TEST_DB = Path(TEST_STORAGE.name) / "diary-tests.sqlite"
os.environ["DIARY_DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["ADMIN_PASSWORD"] = "TestOnly-Admin-Password-2026!"

from app import app, db, initialize_database  # noqa: E402
from models import Classroom, Lesson, Student, Teacher  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402


class DiaryWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config.update(TESTING=True, SECRET_KEY="test-session-key-only")

    def setUp(self):
        self.client = app.test_client()
        with app.app_context():
            db.session.remove()
            db.drop_all()
            initialize_database()
            classroom = Classroom.query.filter_by(name="9-А").one()
            self.class_id = classroom.id
            db.session.add(
                Teacher(
                    username="test_homeroom",
                    password=generate_password_hash("Homeroom-Test-Password-2026!"),
                    full_name="Тестовый классный руководитель",
                    subject="Классное руководство",
                    role="homeroom",
                    class_id=classroom.id,
                )
            )
            db.session.commit()

    def tearDown(self):
        with app.app_context():
            db.session.remove()

    def _token(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as session:
            token = session.get("edit_token")
        self.assertTrue(token)
        return token

    def _login_homeroom(self):
        response = self.client.post(
            "/login",
            data={
                "username": "test_homeroom",
                "password": "Homeroom-Test-Password-2026!",
            },
        )
        self.assertEqual(response.status_code, 302)

    def test_registration_then_login_and_invalid_password(self):
        token = self._token("/register")
        registered = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "full_name": "Тестовый Учитель",
                "role": "subject",
                "subject": "Математика",
                "username": "math_teacher_test",
                "password": "Registration-Test-2026!",
            },
        )
        self.assertEqual(registered.status_code, 302)
        self.assertIn("/login", registered.headers["Location"])

        wrong = self.client.post(
            "/login",
            data={"username": "math_teacher_test", "password": "wrong-password"},
        )
        self.assertEqual(wrong.status_code, 200)
        self.assertIn("Неверный логин или пароль".encode(), wrong.data)

        accepted = self.client.post(
            "/login",
            data={
                "username": "math_teacher_test",
                "password": "Registration-Test-2026!",
            },
        )
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(accepted.headers["Location"], "/")
        with self.client.session_transaction() as session:
            self.assertIsInstance(session.get("teacher_id"), int)

    def test_homeroom_can_add_and_delete_student(self):
        self._login_homeroom()
        token = self._token("/add_student")
        added = self.client.post(
            "/add_student",
            data={
                "csrf_token": token,
                "name": "Тестовый Ученик",
                "birth": "2009-03-12",
                "phone": "+7 900 111-22-33",
                "parent": "Тестовый родитель",
            },
        )
        self.assertEqual(added.status_code, 302)
        with app.app_context():
            student = Student.query.filter_by(full_name="Тестовый Ученик").one()
            student_id = student.id
            self.assertEqual(student.class_id, self.class_id)

        deleted = self.client.post(
            f"/student/{student_id}/delete",
            data={"csrf_token": token},
        )
        self.assertEqual(deleted.status_code, 302)
        with app.app_context():
            self.assertIsNone(db.session.get(Student, student_id))

    def test_homeroom_can_add_and_delete_lesson(self):
        self._login_homeroom()
        token = self._token("/add_lesson")
        added = self.client.post(
            "/add_lesson",
            data={
                "csrf_token": token,
                "date": "2099-02-01",
                "lesson_number": "9",
                "subject": "Математика",
                "topic": "Тестовая тема",
                "homework": "Тестовое задание",
            },
        )
        self.assertEqual(added.status_code, 302)
        with app.app_context():
            lesson = Lesson.query.filter_by(topic="Тестовая тема").one()
            lesson_id = lesson.id
            self.assertEqual(lesson.class_id, self.class_id)

        deleted = self.client.post(
            f"/lesson/{lesson_id}/delete",
            data={"csrf_token": token},
        )
        self.assertEqual(deleted.status_code, 302)
        with app.app_context():
            self.assertIsNone(db.session.get(Lesson, lesson_id))

    def test_admin_login_opens_admin_panel(self):
        response = self.client.post(
            "/login",
            data={
                "username": "admin",
                "password": "TestOnly-Admin-Password-2026!",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/admin")
        with self.client.session_transaction() as session:
            self.assertEqual(session.get("account_role"), "admin")

    def test_unauthenticated_user_is_redirected_to_login(self):
        response = self.client.get("/add_student")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])


if __name__ == "__main__":
    unittest.main()
