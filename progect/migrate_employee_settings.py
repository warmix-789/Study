"""Explicit additive migration for employee profile settings and dashboard layout.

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
    tables = set(inspector.get_table_names())
    if "employees" not in tables:
        raise SystemExit("The employees table is missing; database was not migrated.")

    existing = {column["name"] for column in inspector.get_columns("employees")}
    preference_columns = (
        {column["name"] for column in inspector.get_columns("employee_preferences")}
        if "employee_preferences" in tables
        else set()
    )
    bool_default = "TRUE" if engine.dialect.name == "postgresql" else "1"
    changed = False

    with engine.begin() as connection:
        added_position = "position" not in existing
        if added_position:
            connection.execute(text(
                "ALTER TABLE employees ADD COLUMN position VARCHAR(100) NOT NULL DEFAULT 'Упаковщица'"
            ))
            changed = True
        if "can_edit_profile" not in existing:
            connection.execute(text(
                f"ALTER TABLE employees ADD COLUMN can_edit_profile BOOLEAN NOT NULL DEFAULT {bool_default}"
            ))
            changed = True
        if "can_request_leave" not in existing:
            connection.execute(text(
                f"ALTER TABLE employees ADD COLUMN can_request_leave BOOLEAN NOT NULL DEFAULT {bool_default}"
            ))
            changed = True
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

        if "employee_preferences" in tables and "dashboard_layout" not in preference_columns:
            connection.execute(text(
                "ALTER TABLE employee_preferences ADD COLUMN dashboard_layout TEXT NOT NULL DEFAULT '[]'"
            ))
            changed = True
        if "employee_preferences" in tables and "dashboard_widget_layout" not in preference_columns:
            connection.execute(text(
                "ALTER TABLE employee_preferences ADD COLUMN dashboard_widget_layout TEXT NOT NULL DEFAULT '[]'"
            ))
            changed = True

    if changed:
        print("Employee settings and dashboard layout migration completed; records were preserved.")
    else:
        print("Employee settings are already present; no changes made.")


if __name__ == "__main__":
    main()
