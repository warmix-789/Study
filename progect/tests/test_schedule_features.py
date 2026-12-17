"""Integration tests for database-driven staffing and in-app preferences."""

import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import inspect

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))
_TEST_STORAGE = tempfile.TemporaryDirectory(prefix="schedule-features-")
_TEST_DB = Path(_TEST_STORAGE.name) / "demo.db"
os.environ["APP_DEMO_MODE"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB.as_posix()}"
os.environ["APP_SECRET_KEY"] = "test-only-app-secret-not-for-use"
os.environ["COOKIE_SECURE"] = "0"

from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402
import models  # noqa: E402
from database import SessionLocal  # noqa: E402
from security import hash_password  # noqa: E402


TEST_PASSWORD = "Test-Only-Password-2026!"


class ScheduleFeatureTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app, follow_redirects=False)
        with SessionLocal() as db:
            models.Base.metadata.drop_all(bind=db.get_bind())
            models.Base.metadata.create_all(bind=db.get_bind())
            manager = models.Employee(
                name="Тестовый оператор",
                role="Оператор",
                username="operator_test",
                password_hash=hash_password(TEST_PASSWORD),
                schedule=" ".join(["В"] * len(main.DAYS)),
            )
            shifts = ["В"] * len(main.DAYS)
            shifts[main.TODAY_INDEX] = "Д"
            if main.TODAY_INDEX + 1 < len(shifts):
                shifts[main.TODAY_INDEX + 1] = "Н"
            admin = models.Employee(
                name="Тестовый администратор",
                role="Админ",
                username="admin_test",
                password_hash=hash_password(TEST_PASSWORD),
                schedule=" ".join(["В"] * len(main.DAYS)),
            )
            worker = models.Employee(
                name="Тестовый сотрудник",
                role="Сотрудник",
                username="worker_test",
                password_hash=hash_password(TEST_PASSWORD),
                schedule=" ".join(shifts),
                phone="+7 999 111-22-33",
                email="worker-private@example.test",
                hourly_rate=1234,
            )
            db.add_all([manager, worker, admin])
            db.commit()
            self.manager_id = manager.id
            self.worker_id = worker.id
            self.admin_id = admin.id
            self.leave_day = main.TODAY_INDEX

    def _login(self, client, username):
        response = client.post(
            "/login",
            data={"username": username, "password": TEST_PASSWORD},
        )
        self.assertEqual(response.status_code, 303)
        session_cookie = response.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", session_cookie)
        self.assertIn("samesite=strict", session_cookie)
        return response

    def test_tunnel_forwarded_host_is_opt_in_and_matches_public_origin(self):
        headers = {
            "Origin": "https://demo-tunnel.example",
            "Host": "127.0.0.1:8000",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "demo-tunnel.example",
            "Sec-Fetch-Site": "same-origin",
        }
        blocked = self.client.post(
            "/login",
            data={"username": "missing_user", "password": "wrong-password"},
            headers=headers,
        )
        self.assertEqual(blocked.status_code, 403)

        with patch.dict(os.environ, {"APP_DEV_TRUST_FORWARDED_HOST": "1"}):
            allowed = self.client.post(
                "/login",
                data={"username": "missing_user", "password": "wrong-password"},
                headers=headers,
            )
        self.assertNotEqual(allowed.status_code, 403)

    def test_null_origin_opt_in_is_limited_to_loopback_development(self):
        request = SimpleNamespace(
            url=SimpleNamespace(scheme="http"),
            client=SimpleNamespace(host="127.0.0.1"),
        )
        with patch.dict(os.environ, {"APP_DEV_ALLOW_NULL_ORIGIN": "1"}):
            self.assertTrue(main._allow_null_origin_for_local_development(request, "127.0.0.1:8010"))
            self.assertFalse(main._allow_null_origin_for_local_development(request, "example.test:8010"))
            remote_request = SimpleNamespace(
                url=SimpleNamespace(scheme="http"),
                client=SimpleNamespace(host="192.168.1.23"),
            )
            self.assertFalse(main._allow_null_origin_for_local_development(remote_request, "127.0.0.1:8010"))
            with patch.object(main, "APP_ENV", "production"):
                self.assertFalse(main._allow_null_origin_for_local_development(request, "127.0.0.1:8010"))

    def test_schedule_query_indexes_exist(self):
        inspector = inspect(main.engine)
        notification_indexes = {item["name"] for item in inspector.get_indexes("notifications")}
        leave_indexes = {item["name"] for item in inspector.get_indexes("leave_requests")}
        self.assertIn("ix_notifications_employee_unread_id", notification_indexes)
        self.assertIn("ix_leave_requests_status_day", leave_indexes)

    def test_oversized_login_input_is_rejected_without_password_hash_work(self):
        with patch.object(main, "verify_password", side_effect=AssertionError("hash verification should not run")):
            response = self.client.post(
                "/login",
                data={"username": "worker_test", "password": "x" * 1025},
            )
        self.assertEqual(response.status_code, 401)
        self.assertIn("Неверный логин или пароль".encode(), response.content)

    def test_login_is_rate_limited_and_cross_origin_posts_are_rejected(self):
        for _ in range(5):
            failed = self.client.post("/login", data={"username": "unknown_security_test", "password": "wrong"})
            self.assertEqual(failed.status_code, 401)
        limited = self.client.post("/login", data={"username": "unknown_security_test", "password": "wrong"})
        self.assertEqual(limited.status_code, 429)
        self.assertIn("retry-after", limited.headers)

        local_alias = self.client.post(
            "/read-notifications",
            headers={"Origin": "http://localhost:8000", "Host": "127.0.0.1:8000"},
        )
        self.assertEqual(local_alias.status_code, 303)

        forged = self.client.post(
            "/login",
            data={"username": "operator_test", "password": TEST_PASSWORD},
            headers={"Origin": "https://attacker.invalid"},
        )
        self.assertEqual(forged.status_code, 403)
        self.assertIn("nosniff", forged.headers["x-content-type-options"])
        self.assertIn("default-src 'self'", forged.headers["content-security-policy"])

    def test_operator_can_view_staffing_counts_for_selected_date(self):
        self._login(self.client, "operator_test")
        selected = date(main.CALENDAR_YEAR, main.CALENDAR_MONTH, main.TODAY_INDEX + 1)
        response = self.client.get("/", params={"summary_date": selected.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertIn("Состав смены".encode(), response.content)
        self.assertIn("Тестовый сотрудник".encode(), response.content)
        self.assertIn('class="staffing-person"'.encode(), response.content)
        self.assertIn("человек на смене".encode(), response.content)
        self.assertIn("+7 999 111-22-33".encode(), response.content)
        self.assertIn("worker-private@example.test".encode(), response.content)
        self.assertIn("Начислено".encode(), response.content)
        self.assertIn('class="launcher-tools"'.encode(), response.content)
        self.assertIn('data-calendar-start="'.encode(), response.content)
        self.assertIn('id="backToLauncher"'.encode(), response.content)
        self.assertNotIn('class="mobile-actionbar"'.encode(), response.content)
        self.assertIn('class="employee-cycle-menu"'.encode(), response.content)
        self.assertIn('action="/apply-template/'.encode(), response.content)
        self.assertIn('id="myScheduleModal"'.encode(), response.content)
        self.assertIn('id="customHoursToggle"'.encode(), response.content)
        self.assertIn('data-app-icon="my-schedule"'.encode(), response.content)
        self.assertIn('.dark-theme .form-text'.encode(), response.content)
        self.assertNotIn('management-toolbar'.encode(), response.content)

    def test_staffing_summary_keeps_all_names_for_expandable_large_groups(self):
        employees = [
            SimpleNamespace(name=f"Сотрудник {index:02d}", schedule="Д")
            for index in range(1, 13)
        ]
        summary = main.build_shift_summary(employees, 0)
        self.assertEqual(summary["counts"]["Дневная"], 12)
        self.assertEqual(len(summary["groups"]["Дневная"]), 12)
        self.assertIn("Сотрудник 12", summary["groups"]["Дневная"])

    def test_employee_can_edit_only_their_own_shift_and_enter_custom_hours(self):
        self._login(self.client, "worker_test")
        day_index = main.TODAY_INDEX
        saved = self.client.post(
            f"/update-shift/{self.worker_id}/{day_index}",
            data={"new_shift": "10.5"},
        )
        self.assertEqual(saved.status_code, 303)
        with SessionLocal() as db:
            worker = db.query(models.Employee).filter_by(id=self.worker_id).one()
            self.assertEqual(worker.schedule.split()[day_index], "10.5")
        combined = self.client.post(
            f"/update-shift/{self.worker_id}/{day_index}",
            data={"new_shift": "Д:9.5"},
        )
        self.assertEqual(combined.status_code, 303)
        with SessionLocal() as db:
            worker = db.query(models.Employee).filter_by(id=self.worker_id).one()
            self.assertEqual(worker.schedule.split()[day_index], "Д:9.5")
            self.assertEqual(main.shift_hours("Д:9.5"), 9.5)
            self.assertEqual(main.describe_shift("Д:9.5"), "дневная смена на 9.5 ч")
            staffing = main.build_shift_summary([worker], day_index)
            self.assertEqual(staffing["counts"]["Дневная"], 1)
        denied = self.client.post(
            f"/update-shift/{self.manager_id}/{day_index}",
            data={"new_shift": "8"},
        )
        self.assertEqual(denied.status_code, 403)

    def test_employee_can_apply_a_repeating_cycle_to_their_own_future_schedule(self):
        with SessionLocal() as db:
            worker = db.query(models.Employee).filter_by(id=self.worker_id).one()
            shifts = ["В"] * len(main.DAYS)
            shifts[min(4, len(shifts) - 1)] = "О"
            worker.schedule = " ".join(shifts)
            db.commit()
        self._login(self.client, "worker_test")
        leave_day = min(4, len(main.DAYS) - 1)
        self.assertEqual(
            self.client.post(
                f"/update-shift/{self.worker_id}/{leave_day}",
                data={"new_shift": "Д"},
            ).status_code,
            403,
        )
        response = self.client.post(
            "/my-schedule-pattern",
            data={
                "pattern": "3/3",
                "start_date": f"{main.CALENDAR_YEAR}-{main.CALENDAR_MONTH:02d}-01",
                "shift_kind": "hours",
                "custom_hours": "10.5",
            },
        )
        self.assertEqual(response.status_code, 303)
        with SessionLocal() as db:
            worker = db.query(models.Employee).filter_by(id=self.worker_id).one()
            shifts = worker.schedule.split()
            self.assertEqual(shifts[:3], ["10.5"] * 3)
            self.assertEqual(shifts[3], "В")
            self.assertEqual(shifts[4], "О")
            self.assertEqual(shifts[5], "В")
            self.assertEqual(shifts[6], "10.5")
        self.assertEqual(
            self.client.post("/my-schedule-pattern", data={"pattern": "999/0", "start_date": "bad", "shift_kind": "day"}).status_code,
            400,
        )

    def test_preferences_are_saved_per_employee_and_applied(self):
        self._login(self.client, "worker_test")
        saved = self.client.post(
            "/save-preferences",
            data={
                "theme": "dark",
                "calendar_view": "month",
                "compact_schedule": "1",
                "dashboard_layout": '["profile","schedule"]',
                "dashboard_widget_layout": '["schedule","overview","staffing"]',
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["ok"])
        invalid_layout = self.client.post(
            "/save-preferences",
            data={"dashboard_layout": '["unknown-widget"]'},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(invalid_layout.status_code, 400)
        invalid_widget_layout = self.client.post(
            "/save-preferences",
            data={"dashboard_widget_layout": '["unknown-widget"]'},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(invalid_widget_layout.status_code, 400)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-theme="dark"'.encode(), page.content)
        self.assertIn("compact-ui".encode(), page.content)
        self.assertIn('data-app-icon="schedule"'.encode(), page.content)
        self.assertIn('id="launcherGrid"'.encode(), page.content)
        self.assertIn('id="blockEditToolbar"'.encode(), page.content)
        self.assertIn('data-dashboard-widget="schedule"'.encode(), page.content)
        with SessionLocal() as db:
            prefs = db.query(models.EmployeePreference).filter_by(employee_id=self.worker_id).one()
            self.assertEqual(prefs.calendar_view, "month")
            self.assertTrue(prefs.compact_schedule)
            self.assertEqual(json.loads(prefs.dashboard_layout)[:2], ["profile", "schedule"])
            self.assertEqual(json.loads(prefs.dashboard_widget_layout)[:3], ["schedule", "overview", "staffing"])

    def test_shift_reminders_cover_today_and_tomorrow_and_respect_opt_out(self):
        self._login(self.client, "worker_test")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        with SessionLocal() as db:
            messages = [row.message for row in db.query(models.Notification).filter_by(employee_id=self.worker_id).all()]
        self.assertTrue(any("сегодня" in message for message in messages))
        if main.TODAY_INDEX + 1 < len(main.DAYS):
            self.assertTrue(any("завтра" in message for message in messages))

        self.client.post("/read-notifications")
        disabled = self.client.post("/save-preferences", data={"settings_form": "1"})
        self.assertEqual(disabled.status_code, 303)
        with SessionLocal() as db:
            db.query(models.Notification).filter_by(employee_id=self.worker_id).delete()
            db.commit()
        self.client.get("/")
        with SessionLocal() as db:
            self.assertEqual(db.query(models.Notification).filter_by(employee_id=self.worker_id).count(), 0)

    def test_admin_password_reset_invalidates_existing_employee_sessions(self):
        employee_client = TestClient(main.app, follow_redirects=False)
        login_response = self._login(employee_client, "worker_test")
        previous_session = login_response.cookies.get("session")

        copied_session_client = TestClient(main.app, follow_redirects=False)
        copied_session_client.cookies.set("session", previous_session)
        self._login(self.client, "admin_test")
        reset = self.client.post(
            f"/reset-password/{self.worker_id}",
            data={"new_password": "Replacement-Password-2026!"},
        )
        self.assertEqual(reset.status_code, 303)
        self.assertEqual(copied_session_client.get("/").status_code, 303)

        relogin = employee_client.post(
            "/login",
            data={"username": "worker_test", "password": "Replacement-Password-2026!"},
        )
        self.assertEqual(relogin.status_code, 303)
        self.assertEqual(employee_client.get("/").status_code, 200)

    def test_shift_change_creates_worker_notification(self):
        self._login(self.client, "operator_test")
        changed = self.client.post(
            f"/update-shift/{self.worker_id}/{self.leave_day}",
            data={"new_shift": "Н"},
        )
        self.assertEqual(changed.status_code, 303)

        worker_client = TestClient(main.app, follow_redirects=False)
        self._login(worker_client, "worker_test")
        page = worker_client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("График изменён".encode(), page.content)
        self.assertIn("ночная смена".encode(), page.content)

    def test_worker_gets_specific_notifications_for_day_night_and_custom_hours(self):
        self._login(self.client, "operator_test")
        changes = [
            (0, "Д:9.5", "дневная смена на 9.5 ч"),
            (1, "Н:11", "ночная смена на 11 ч"),
            (2, "10.5", "смена на 10.5 ч"),
        ]
        for day_index, new_shift, _ in changes:
            response = self.client.post(
                f"/update-shift/{self.worker_id}/{day_index}",
                data={"new_shift": new_shift},
            )
            self.assertEqual(response.status_code, 303)

        worker_client = TestClient(main.app, follow_redirects=False)
        self._login(worker_client, "worker_test")
        page = worker_client.get("/")
        self.assertEqual(page.status_code, 200)
        for _, _, label in changes:
            self.assertIn(label.encode(), page.content)
        self.assertIn("на 9.5 ч".encode(), page.content)
        self.assertIn("на 11 ч".encode(), page.content)
        self.assertIn("на 10.5 ч".encode(), page.content)

    def test_leave_request_notifies_operator_and_decision_notifies_worker(self):
        worker_client = TestClient(main.app, follow_redirects=False)
        self._login(worker_client, "worker_test")
        requested = worker_client.post(f"/request-leave/{self.worker_id}/{self.leave_day}")
        self.assertEqual(requested.status_code, 303)

        with SessionLocal() as db:
            leave_request = db.query(models.LeaveRequest).filter_by(employee_id=self.worker_id).one()
            request_id = leave_request.id

        operator_client = TestClient(main.app, follow_redirects=False)
        self._login(operator_client, "operator_test")
        operator_page = operator_client.get("/")
        self.assertIn("запросил(а) отгул".encode(), operator_page.content)
        decided = operator_client.post(f"/process-leave/{request_id}/approve")
        self.assertEqual(decided.status_code, 303)

        checked = worker_client.get("/")
        self.assertIn("отгул".encode(), checked.content.lower())
        with SessionLocal() as db:
            self.assertEqual(db.query(models.LeaveRequest).filter_by(id=request_id).one().status, "Одобрено")

    def test_admin_can_create_accounts_with_name_based_logins_and_generated_passwords(self):
        self._login(self.client, "operator_test")
        denied = self.client.post(
            "/add-employees",
            data={"names": ["Запрещённый пользователь"], "positions": ["Тестовая должность"], "roles": ["Сотрудник"], "phones": [""], "emails": [""], "schedule_templates": ["off"], "can_edit_profiles": ["1"], "can_request_leaves": ["1"]},
        )
        self.assertEqual(denied.status_code, 403)

        self._login(self.client, "admin_test")
        admin_page = self.client.get("/")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn("Добавить сотрудников в приложении".encode(), admin_page.content)
        self.assertIn('data-app-icon="add-list"'.encode(), admin_page.content)
        self.assertIn('data-app-icon="access"'.encode(), admin_page.content)
        self.assertIn('value="Сотрудник"'.encode(), admin_page.content)
        self.assertIn('value="Оператор"'.encode(), admin_page.content)
        self.assertIn('value="Менеджер"'.encode(), admin_page.content)
        created_manager = self.client.post(
            "/add-employees",
            data={
                "names": ["Новый начальник"],
                "positions": ["Начальник производства"],
                "roles": ["Менеджер"],
                "phones": [""],
                "emails": [""],
                "schedule_templates": ["off"],
                "can_edit_profiles": ["1"],
                "can_request_leaves": ["1"],
            },
        )
        self.assertEqual(created_manager.status_code, 200)
        with SessionLocal() as db:
            manager_username, manager_id = db.query(models.Employee.username, models.Employee.id).filter_by(name="Новый начальник").one()
        self.client.post(f"/reset-password/{manager_id}", data={"new_password": TEST_PASSWORD})
        self._login(self.client, manager_username)
        manager_admin_attempt = self.client.post(
            "/add-employees",
            data={
                "names": ["Попытка администратора"],
                "positions": ["Руководитель"],
                "roles": ["Админ"],
                "phones": [""],
                "emails": [""],
                "schedule_templates": ["off"],
                "can_edit_profiles": ["1"],
                "can_request_leaves": ["1"],
            },
        )
        self.assertEqual(manager_admin_attempt.status_code, 400)
        self._login(self.client, "admin_test")
        rejected = self.client.post(
            "/add-employees",
            data={
                "names": ["Новый сотрудник", "X"],
                "positions": ["Оператор линии", "Оператор линии"],
                "roles": ["Сотрудник", "Сотрудник"],
                "phones": ["", ""],
                "emails": ["", ""],
                "schedule_templates": ["2_2", "invalid"],
                "can_edit_profiles": ["1", "1"],
                "can_request_leaves": ["1", "1"],
            },
        )
        self.assertEqual(rejected.status_code, 400)
        with SessionLocal() as db:
            self.assertEqual(db.query(models.Employee).filter(models.Employee.name.in_(["Новый сотрудник", "X"])).count(), 0)

        created = self.client.post(
            "/add-employees",
            data={
                "names": ["Иван Иванов", "Иван Иванов", "Анна Смирнова"],
                "positions": ["Оператор линии", "Старший оператор", "Контролёр качества"],
                "roles": ["Сотрудник", "Оператор", "Админ"],
                "phones": ["+7 900 000-00-01", "", ""],
                "emails": ["ivan@example.test", "", "anna@example.test"],
                "schedule_templates": ["2_2", "2_2_night", "3_3"],
                "can_edit_profiles": ["1", "0", "0"],
                "can_request_leaves": ["1", "1", "0"],
            },
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.headers["cache-control"], "no-store, no-cache, must-revalidate, max-age=0")
        self.assertIn("ivan_ivanov".encode(), created.content)
        self.assertIn("ivan_ivanov2".encode(), created.content)
        with SessionLocal() as db:
            new_people = db.query(models.Employee).filter(models.Employee.name.in_(["Иван Иванов", "Анна Смирнова"])).all()
            self.assertEqual(len(new_people), 3)
            self.assertEqual({person.role for person in new_people}, {"Сотрудник", "Оператор", "Админ"})
            self.assertEqual(len({person.username for person in new_people}), 3)
            self.assertTrue(all(person.password_hash not in created.text for person in new_people))
            by_phone = db.query(models.Employee).filter_by(phone="+7 900 000-00-01").one()
            self.assertEqual(by_phone.email, "ivan@example.test")
            self.assertEqual(by_phone.position, "Оператор линии")
            self.assertEqual(by_phone.role, "Сотрудник")
            restricted = db.query(models.Employee).filter_by(username="anna_smirnova").one()
            self.assertFalse(restricted.can_request_leave)
            self.assertFalse(restricted.can_edit_profile)
            self.assertEqual(restricted.position, "Контролёр качества")
            day_schedule = db.query(models.Employee).filter_by(username="ivan_ivanov").one().schedule.split()
            night_schedule = db.query(models.Employee).filter_by(username="ivan_ivanov2").one().schedule.split()
            three_three_schedule = db.query(models.Employee).filter_by(username="anna_smirnova").one().schedule.split()
            self.assertEqual(day_schedule[:4], ["Д", "Д", "В", "В"])
            self.assertEqual(night_schedule[:4], ["Н", "Н", "В", "В"])
            self.assertEqual(three_three_schedule[:6], ["Д", "Д", "Д", "В", "В", "В"])

        with SessionLocal() as db:
            restricted_id = db.query(models.Employee.id).filter_by(username="anna_smirnova").scalar()
        updated_access = self.client.post(
            f"/update-employee-access/{restricted_id}",
            data={
                "position": "Контролёр качества, участок 2",
                "role": "Сотрудник",
                "can_edit_profile": "0",
                "can_request_leave": "0",
            },
        )
        self.assertEqual(updated_access.status_code, 303)
        with SessionLocal() as db:
            self.assertEqual(db.query(models.Employee).filter_by(id=restricted_id).one().position, "Контролёр качества, участок 2")
        self.client.post(f"/reset-password/{restricted_id}", data={"new_password": TEST_PASSWORD})
        restricted_client = TestClient(main.app, follow_redirects=False)
        self._login(restricted_client, "anna_smirnova")
        denied_leave = restricted_client.post(f"/request-leave/{restricted.id}/{main.TODAY_INDEX}")
        self.assertEqual(denied_leave.status_code, 403)
        denied_contact_edit = restricted_client.post(
            "/update-profile", data={"phone": "changed", "email": "changed@example.test"}
        )
        self.assertEqual(denied_contact_edit.status_code, 403)

        applied = self.client.post(f"/apply-template/{self.worker_id}/3_3")
        self.assertEqual(applied.status_code, 303)
        with SessionLocal() as db:
            refreshed = db.query(models.Employee).filter_by(id=self.worker_id).one().schedule.split()
            self.assertEqual(refreshed[:6], ["Д", "Д", "Д", "В", "В", "В"])

    def test_single_employee_profile_keeps_manual_position_and_individual_permissions(self):
        self._login(self.client, "admin_test")
        response = self.client.post(
            "/add-employee",
            data={
                "name": "Светлана Тестова",
                "position": "Наладчик экструзионной линии",
                "role": "Сотрудник",
                "phone": "+7 900 123-45-67",
                "email": "svetlana@example.test",
                "schedule_template": "3_3",
                "can_edit_profile": "0",
                "can_request_leave": "1",
            },
        )
        self.assertEqual(response.status_code, 200)
        with SessionLocal() as db:
            employee = db.query(models.Employee).filter_by(name="Светлана Тестова").one()
            self.assertEqual(employee.position, "Наладчик экструзионной линии")
            self.assertEqual(employee.role, "Сотрудник")
            self.assertFalse(employee.can_edit_profile)
            self.assertTrue(employee.can_request_leave)
            self.assertEqual(employee.schedule.split()[:6], ["Д", "Д", "Д", "В", "В", "В"])

    def test_bulk_employee_creation_has_no_25_person_cap(self):
        self._login(self.client, "admin_test")
        names = [f"Сотрудник Тестовый {index}" for index in range(1, 27)]
        response = self.client.post(
            "/add-employees",
            data={
                "names": names,
                "positions": ["Работник линии"] * len(names),
                "roles": ["Сотрудник"] * len(names),
                "phones": [""] * len(names),
                "emails": [""] * len(names),
                "schedule_templates": ["off"] * len(names),
                "can_edit_profiles": ["1"] * len(names),
                "can_request_leaves": ["1"] * len(names),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Сотрудник Тестовый 26".encode(), response.content)
        with SessionLocal() as db:
            self.assertEqual(db.query(models.Employee).filter(models.Employee.name.in_(names)).count(), 26)
        admin_page = self.client.get("/")
        self.assertEqual(admin_page.status_code, 200)
        self.assertEqual(admin_page.content.count(b'action="/reset-password/'), 15)

    def test_excel_import_is_not_registered(self):
        paths = {route.path for route in main.app.routes}
        self.assertNotIn("/import-excel", paths)
        self.assertNotIn("/schedule-excel", paths)
        self.assertNotIn("/export-excel", paths)


if __name__ == "__main__":
    unittest.main()
