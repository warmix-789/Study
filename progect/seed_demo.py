"""Create a completely separate, fictional dataset for customer demonstrations.

Run only with DATABASE_URL=sqlite:///./demo.db and APP_DEMO_MODE=1.
This script never opens or modifies app.db and never imports a spreadsheet.
"""

import calendar
import getpass
import os
from datetime import date

EXPECTED_DATABASE_URL = "sqlite:///./demo.db"
DEMO_DAY_COUNT = calendar.monthrange(date.today().year, date.today().month)[1]
if os.getenv("APP_DEMO_MODE") != "1" or os.getenv("DATABASE_URL") != EXPECTED_DATABASE_URL:
    raise SystemExit(
        "Safety stop: set APP_DEMO_MODE=1 and DATABASE_URL=sqlite:///./demo.db first. "
        "The working app.db is not a demo database."
    )

from database import engine, SessionLocal
import models
from security import hash_password


PEOPLE = [
    ("Анастасия Воронцова", "Администратор", "Админ", "demo_admin"),
    ("Сергей Лебедев", "Оператор линии № 1", "Оператор", "demo_operator2"),
    ("Никита Орлов", "Начальник смены", "Менеджер", "demo_operator"),
    ("Мария Орлова", "Упаковщица", "Сотрудник", "demo_employee"),
    ("Дмитрий Соколов", "Оператор линии № 2", "Сотрудник", "demo04"),
    ("Елена Миронова", "Контролёр качества", "Сотрудник", "demo05"),
    ("Артём Крылов", "Комплектовщик", "Сотрудник", "demo06"),
    ("Полина Белова", "Упаковщица", "Сотрудник", "demo07"),
    ("Илья Фёдоров", "Оператор линии № 3", "Сотрудник", "demo08"),
    ("Виктория Смирнова", "Упаковщица", "Сотрудник", "demo09"),
]


def make_schedule(person_index: int) -> str:
    cycles = [
        ["Д", "Д", "В", "В"],
        ["Н", "Н", "В", "В"],
        ["Д", "Д", "Д", "Д", "Д", "В", "В"],
        ["8", "8", "В", "В", "Н", "Н", "В"],
    ]
    cycle = cycles[(person_index - 1) % len(cycles)]
    offset = person_index % len(cycle)
    shifts = [cycle[(day + offset) % len(cycle)] for day in range(DEMO_DAY_COUNT)]
    if person_index == 2:
        shifts[11] = "О"
    return " ".join(shifts)


def main() -> None:
    models.Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(models.Employee).first():
            raise SystemExit(
                "В demo.db уже есть сотрудники — данные не изменены. "
                "Для чистого запуска переименуй только demo.db и повтори скрипт."
            )

        password = getpass.getpass(
            "Задай временный пароль демо-аккаунтов (не менее 12 символов): "
        )
        if len(password) < 12:
            raise SystemExit("Пароль должен содержать не менее 12 символов.")
        confirmation = getpass.getpass("Повтори пароль: ")
        if password != confirmation:
            raise SystemExit("Пароли не совпадают.")

        for index, (name, position, role, username) in enumerate(PEOPLE, start=1):
            employee = models.Employee(
                id=index,
                name=name,
                position=position,
                role=role,
                can_edit_profile=index != 6,
                can_request_leave=index != 6,
                username=username,
                password_hash=hash_password(password),
                schedule=make_schedule(index),
                phone=f"+7 900 000-00-{index:02d}",
                email=f"demo{index:02d}@example.test",
                hourly_rate=300,
            )
            db.add(employee)

        db.flush()
        db.add_all([
            models.LeaveRequest(employee_id=4, day_index=5, status="Ожидает"),
            models.LeaveRequest(employee_id=6, day_index=10, status="Ожидает"),
            models.LeaveRequest(employee_id=7, day_index=14, status="Одобрено"),
            models.Notification(
                employee_id=4,
                message="Демонстрация: заявка на отгул обработана администратором.",
                is_read=False,
            ),
        ])
        db.commit()
        print("Демо-база demo.db создана только с вымышленными данными.")
        print("Логины: demo_admin, demo_operator (уровень начальника), demo_operator2, demo_employee.")
        print("Для всех логинов используется пароль, который вы только что задали.")
        print("Рабочая база app.db не открывалась и не менялась.")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
