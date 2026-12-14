"""Explicit additive migration for employee positions and self-service permissions.

Back up the selected database first. This script refuses to run unless the
operator sets APP_SCHEMA_MIGRATION=1 and an explicit DATABASE_URL.
"""

import os

if os.getenv("APP_SCHEMA_MIGRATION") != "1":
    raise SystemExit("Set APP_SCHEMA_MIGRATION=1 only after taking a database backup.")
if not os.getenv("DATABASE_URL"):
    raise SystemExit("Set an explicit DATABASE_URL; the migration never guesses which database to change.")

from sqlalchemy import inspect, text  # noqa: E402
from database import engine  # noqa: E402


def main() -> None:
    inspector = inspect(engine)
    if "employees" not in inspector.get_table_names():
        raise SystemExit("The employees table is missing; database was not migrated.")

    existing = {column["name"] for column in inspector.get_columns("employees")}
    if {"position", "can_edit_profile", "can_request_leave"} <= existing:
        print("Employee settings are already present; no changes made.")
        return

    dialect = engine.dialect.name
    bool_default = "TRUE" if dialect == "postgresql" else "1"
    with engine.begin() as connection:
        added_position = "position" not in existing
        if added_position:
            connection.execute(text(
                "ALTER TABLE employees ADD COLUMN position VARCHAR(100) NOT NULL DEFAULT 'Упаковщица'"
            ))
        if "can_edit_profile" not in existing:
            connection.execute(text(
                f"ALTER TABLE employees ADD COLUMN can_edit_profile BOOLEAN NOT NULL DEFAULT {bool_default}"
            ))
        if "can_request_leave" not in existing:
            connection.execute(text(
                f"ALTER TABLE employees ADD COLUMN can_request_leave BOOLEAN NOT NULL DEFAULT {bool_default}"
            ))
        if added_position:
            connection.execute(text(
                "UPDATE employees SET position = CASE role "
                "WHEN 'Оператор' THEN 'Оператор' "
                "WHEN 'Менеджер' THEN 'Начальник смены' "
                "WHEN 'Админ' THEN 'Администратор' "
                "WHEN 'Упаковщица' THEN 'Упаковщица' "
                "ELSE 'Упаковщица' END"
            ))
            connection.execute(text(
                "UPDATE employees SET role = 'Сотрудник' WHERE role = 'Упаковщица'"
            ))

    print("Employee settings migration completed. Existing accounts and schedules were preserved.")


if __name__ == "__main__":
    main()
