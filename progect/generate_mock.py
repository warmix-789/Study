"""Legacy entry point: demo records are now generated directly in demo.db."""

if __name__ == "__main__":
    raise SystemExit(
        "Создание Excel-файла удалено. "
        "Для фиктивных данных задайте APP_DEMO_MODE=1 и "
        "DATABASE_URL=sqlite:///./demo.db, затем запустите seed_demo.py."
    )
