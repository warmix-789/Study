from fastapi import FastAPI, Depends, Request, Form, Response, Cookie, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import inspect
from sqlalchemy.orm import Session
from typing import Optional
import calendar
import ipaddress
import json
import os
import re
import secrets
import unicodedata
from pathlib import Path
from datetime import date
from urllib.parse import urlencode, urlsplit
import logging
import models
from database import engine, SessionLocal, SQLALCHEMY_DATABASE_URL
from security import (
    SESSION_TTL_SECONDS, clear_login_failures, create_session_token, hash_password,
    login_retry_after, needs_password_rehash, read_session_token,
    record_login_failure, verify_password,
)

DEMO_MODE = os.getenv("APP_DEMO_MODE", "0") == "1"
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
if DEMO_MODE and not SQLALCHEMY_DATABASE_URL.endswith("demo.db"):
    raise RuntimeError("Demo mode requires a separate DATABASE_URL ending in demo.db; app.db is never used for demos.")
COOKIE_SECURE = os.getenv(
    "COOKIE_SECURE", "1" if DEMO_MODE or APP_ENV == "production" else "0"
) == "1"
if APP_ENV == "production":
    configured_secret = os.getenv("APP_SECRET_KEY", "")
    if len(configured_secret) < 32:
        raise RuntimeError("Production requires APP_SECRET_KEY with at least 32 characters.")
    if not COOKIE_SECURE:
        raise RuntimeError("Production requires COOKIE_SECURE=1 and HTTPS.")
    if not os.getenv("DATABASE_URL"):
        raise RuntimeError("Production requires an explicit DATABASE_URL.")
    if SQLALCHEMY_DATABASE_URL.startswith("sqlite:"):
        sqlite_path = SQLALCHEMY_DATABASE_URL.removeprefix("sqlite:///")
        if not Path(sqlite_path).is_absolute():
            raise RuntimeError("Production SQLite DATABASE_URL must use an absolute path outside the web root.")

models.Base.metadata.create_all(bind=engine)
next(
    index for index in models.Notification.__table__.indexes
    if index.name == "ix_notifications_employee_unread_id"
).create(bind=engine, checkfirst=True)
next(
    index for index in models.LeaveRequest.__table__.indexes
    if index.name == "ix_leave_requests_status_day"
).create(bind=engine, checkfirst=True)
if "employees" in inspect(engine).get_table_names():
    employee_columns = {column["name"] for column in inspect(engine).get_columns("employees")}
    missing_employee_settings = {"position", "can_edit_profile", "can_request_leave"} - employee_columns
    if missing_employee_settings:
        missing_text = ", ".join(sorted(missing_employee_settings))
        raise RuntimeError(
            f"Database schema needs an explicit backup and migration; missing: {missing_text}. "
            "Set DATABASE_URL to the intended database, back it up, then run "
            "APP_SCHEMA_MIGRATION=1 python migrate_employee_settings.py."
        )
    table_names = set(inspect(engine).get_table_names())
    if "employee_preferences" in table_names:
        preference_columns = {column["name"] for column in inspect(engine).get_columns("employee_preferences")}
        missing_layout_columns = {"dashboard_layout", "dashboard_widget_layout"} - preference_columns
        if missing_layout_columns:
            missing_text = ", ".join(sorted(missing_layout_columns))
            raise RuntimeError(
                f"Database schema needs an explicit backup and migration; missing employee_preferences columns: {missing_text}. "
                "Set DATABASE_URL to the intended database, back it up, then run "
                "APP_SCHEMA_MIGRATION=1 python migrate_employee_settings.py."
            )
app = FastAPI(title="График работы")
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
_DUMMY_LOGIN_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def _allow_null_origin_for_local_development(request: Request, request_host: str) -> bool:
    """Opt-in exception for opaque-origin browser shells, restricted to loopback dev."""
    if APP_ENV == "production" or os.getenv("APP_DEV_ALLOW_NULL_ORIGIN") != "1":
        return False
    if request.url.scheme.lower() != "http" or not request.client:
        return False
    try:
        client_ip = ipaddress.ip_address(request.client.host.split("%", 1)[0])
        authority = urlsplit(f"//{request_host}")
        return client_ip.is_loopback and authority.hostname in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False


@app.middleware("http")
async def security_headers_and_origin_guard(request: Request, call_next):
    blocked_reason = None
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        origin = request.headers.get("origin")
        request_scheme = request.url.scheme.lower()
        request_authority = request.headers.get("host", "").strip().lower()
        # A local HTTPS tunnel may rewrite Host and terminate TLS before Uvicorn.
        # Only opt into forwarded authority for explicitly enabled development
        # behind a loopback-only proxy; never trust these headers in production.
        if APP_ENV != "production" and os.getenv("APP_DEV_TRUST_FORWARDED_HOST") == "1":
            forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
            forwarded_host = request.headers.get("x-forwarded-host", "").split(",", 1)[0].strip().lower()
            try:
                forwarded_authority = urlsplit(f"//{forwarded_host}")
                valid_forwarded_host = (
                    bool(forwarded_host)
                    and forwarded_authority.hostname is not None
                    and not forwarded_authority.username
                    and not forwarded_authority.password
                    and not forwarded_authority.path
                    and not forwarded_authority.query
                    and not forwarded_authority.fragment
                )
            except ValueError:
                valid_forwarded_host = False
            if forwarded_proto in {"http", "https"} and valid_forwarded_host:
                request_scheme = forwarded_proto
                request_authority = forwarded_host
        request_host = request_authority
        allow_null_origin = (
            origin == "null" and _allow_null_origin_for_local_development(request, request_authority)
        )
        if fetch_site == "cross-site" and not allow_null_origin:
            blocked_reason = "Cross-site request blocked"
        elif origin == "null":
            if not allow_null_origin:
                blocked_reason = "Cross-origin request blocked"
                logging.getLogger("uvicorn.error").warning(
                    "Blocked opaque origin: scheme=%r host=%r client=%r",
                    request.url.scheme,
                    request_host,
                    request.client.host if request.client else None,
                )
            else:
                logging.getLogger("uvicorn.error").warning(
                    "Accepted opaque origin for explicitly enabled loopback development request"
                )
        elif origin:
            try:
                parsed_origin = urlsplit(origin)
                request_host_parts = urlsplit(f"//{request_host}")
                origin_scheme = parsed_origin.scheme.lower()
                origin_port = parsed_origin.port or (443 if origin_scheme == "https" else 80)
                request_port = request_host_parts.port or (443 if request_scheme == "https" else 80)
                same_origin = (
                    origin_scheme == request_scheme
                    and parsed_origin.hostname == request_host_parts.hostname
                    and origin_port == request_port
                )
                # In local development, browsers may use localhost while the
                # server/proxy reports the equivalent loopback IP (or vice versa).
                # Keep this exception host- and port-limited, and disable it in production.
                if not same_origin and APP_ENV != "production":
                    local_hosts = {"localhost", "127.0.0.1", "::1"}
                    same_origin = (
                        origin_scheme == request_scheme
                        and parsed_origin.hostname in local_hosts
                        and request_host_parts.hostname in local_hosts
                        and origin_port == request_port
                    )
                if not same_origin:
                    blocked_reason = "Cross-origin request blocked"
                    logging.getLogger("uvicorn.error").warning(
                        "Blocked request origin mismatch: origin=%r scheme=%r host=%r",
                        origin,
                        request_scheme,
                        request_host,
                    )
            except ValueError:
                blocked_reason = "Invalid request origin"
                logging.getLogger("uvicorn.error").warning(
                    "Blocked malformed request origin: origin=%r host=%r", origin, request_host
                )

    response = Response(blocked_reason, status_code=403) if blocked_reason else await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-store")
    content_security_policy = (
        "default-src 'self'; base-uri 'self'; form-action 'self'; object-src 'none'; "
        "img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'; font-src 'self' data:"
    )
    if APP_ENV == "production":
        content_security_policy += "; frame-ancestors 'none'"
    response.headers.setdefault("Content-Security-Policy", content_security_policy)
    if APP_ENV == "production" and COOKIE_SECURE:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response

MONTH_ABBREVIATIONS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
MONTH_NAMES = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
_today = date.today()
CALENDAR_YEAR, CALENDAR_MONTH = _today.year, _today.month
TODAY_INDEX = _today.day - 1
month_label = f"{MONTH_NAMES[CALENDAR_MONTH - 1].capitalize()} {CALENDAR_YEAR}"
DAYS = [f"{day} {MONTH_ABBREVIATIONS[CALENDAR_MONTH - 1]}" for day in range(1, calendar.monthrange(CALENDAR_YEAR, CALENDAR_MONTH)[1] + 1)]

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

def shift_hours(value: str) -> float:
    """Return hours for legacy labels, numeric shifts, and typed custom-hour shifts."""
    if value in {"Д", "Н"}:
        return 12
    if value == "Р":
        return 8
    if isinstance(value, str) and value.startswith(("Д:", "Н:")):
        value = value.split(":", 1)[1]
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0


def describe_shift(value: str) -> str:
    if value in {"Д", "Р"}:
        return "дневная смена"
    if value == "Н":
        return "ночная смена"
    if value.startswith("Д:"):
        return f"дневная смена на {shift_hours(value):g} ч"
    if value.startswith("Н:"):
        return f"ночная смена на {shift_hours(value):g} ч"
    if value == "В":
        return "выходной"
    if value == "О":
        return "отгул"
    return f"смена на {shift_hours(value):g} ч"


def employee_shifts(employee):
    shifts = (employee.schedule or "").split()
    if len(shifts) < len(DAYS):
        shifts.extend(["В"] * (len(DAYS) - len(shifts)))
    return shifts[:len(DAYS)]


MANAGEMENT_ROLES = {"Админ", "Менеджер", "Оператор"}
EMPLOYEE_ROLES = {"Сотрудник", "Оператор", "Менеджер", "Админ"}
EMPLOYEE_CREATOR_ROLES = {"Админ", "Менеджер"}
MANAGER_ASSIGNABLE_ROLES = {"Сотрудник", "Оператор"}
SCHEDULE_TEMPLATES = {
    "off": ["В"],
    "2_2": ["Д", "Д", "В", "В"],
    "3_3": ["Д", "Д", "Д", "В", "В", "В"],
    "5_2": ["Д", "Д", "Д", "Д", "Д", "В", "В"],
    "2_2_night": ["Н", "Н", "В", "В"],
}
DASHBOARD_ICON_ORDER = (
    "schedule", "my-schedule", "staffing", "requests", "add-employee", "add-list", "access", "settings", "profile",
)
DASHBOARD_WIDGET_ORDER = (
    "welcome", "notice", "today", "leave-requests", "overview",
    "staffing", "roster-meta", "period", "schedule",
)


def normalize_dashboard_order(value, allowed_order):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = []
    if not isinstance(value, list):
        value = []
    selected = []
    for item in value:
        if isinstance(item, str) and item in allowed_order and item not in selected:
            selected.append(item)
    return selected + [item for item in allowed_order if item not in selected]
_CYRILLIC_TO_LATIN = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def username_base(name: str) -> str:
    latin = unicodedata.normalize("NFKD", name.lower().translate(_CYRILLIC_TO_LATIN))
    ascii_name = latin.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", ascii_name).strip("_") or "employee"


def next_username(name: str, existing_usernames: set[str]) -> str:
    base = username_base(name)
    username = base
    suffix = 2
    while username in existing_usernames:
        username = f"{base}{suffix}"
        suffix += 1
    existing_usernames.add(username)
    return username


def schedule_from_template(template: str) -> str:
    pattern = SCHEDULE_TEMPLATES.get(template)
    if pattern is None:
        raise HTTPException(400, detail="Недопустимый шаблон графика.")
    return " ".join(pattern[index % len(pattern)] for index in range(len(DAYS)))


def make_employee(
    name: str,
    position: str,
    role: str,
    phone: str = "",
    email: str = "",
    schedule_template: str = "off",
    can_edit_profile: bool = True,
    can_request_leave: bool = True,
    existing_usernames=None,
):
    existing_usernames = existing_usernames if existing_usernames is not None else set()
    username = next_username(name, existing_usernames)
    temporary_password = secrets.token_urlsafe(18)
    employee = models.Employee(
        name=name,
        position=position,
        role=role,
        can_edit_profile=can_edit_profile,
        can_request_leave=can_request_leave,
        username=username,
        password_hash=hash_password(temporary_password),
        phone=phone or None,
        email=email or None,
        schedule=schedule_from_template(schedule_template),
    )
    credential = {
        "name": name,
        "position": position,
        "role": role,
        "username": username,
        "password": temporary_password,
    }
    return employee, credential


def credentials_response(request: Request, credentials):
    response = templates.TemplateResponse(
        request=request,
        name="created_credentials.html",
        context={"credentials": credentials},
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def get_preferences(db: Session, employee_id: int):
    preferences = db.query(models.EmployeePreference).filter_by(employee_id=employee_id).first()
    if preferences is None:
        preferences = models.EmployeePreference(employee_id=employee_id)
        db.add(preferences)
        db.flush()
    return preferences


def add_notification_once(db: Session, employee_id: int, message: str) -> bool:
    exists = db.query(models.Notification.id).filter_by(
        employee_id=employee_id,
        message=message,
    ).first()
    if exists:
        return False
    db.add(models.Notification(employee_id=employee_id, message=message, is_read=False))
    return True


def ensure_shift_reminders(db: Session, employee: models.Employee, preferences) -> None:
    if not preferences.shift_reminders:
        return
    schedule = employee_shifts(employee)
    for day_index in (TODAY_INDEX, TODAY_INDEX + 1):
        if day_index >= len(schedule) or day_index >= len(DAYS):
            continue
        shift = schedule[day_index]
        if shift_hours(shift) <= 0:
            continue
        shift_date = date(CALENDAR_YEAR, CALENDAR_MONTH, day_index + 1)
        day_label = "сегодня" if day_index == TODAY_INDEX else "завтра"
        shift_label = "дневная" if shift in {"Д", "Р"} or shift.startswith("Д:") else "ночная" if shift == "Н" or shift.startswith("Н:") else f"{shift_hours(shift):g}-часовая"
        add_notification_once(
            db,
            employee.id,
            f"Напоминание: {day_label}, {shift_date:%d.%m.%Y}, у вас {shift_label} смена. Проверьте время выхода.",
        )


def build_shift_summary(employees, day_index: int):
    grouped = {"Дневная": [], "Ночная": [], "Другая": [], "Выходной": [], "Отгул": []}
    for employee in employees:
        shifts = employee_shifts(employee)
        code = shifts[day_index] if day_index < len(shifts) else "В"
        if code in {"Д", "Р"} or code.startswith("Д:"):
            group = "Дневная"
        elif code == "Н" or code.startswith("Н:"):
            group = "Ночная"
        elif code == "О":
            group = "Отгул"
        elif shift_hours(code) > 0:
            group = "Другая"
        else:
            group = "Выходной"
        grouped[group].append(employee.name)
    return {
        "total": len(grouped["Дневная"]) + len(grouped["Ночная"]) + len(grouped["Другая"]),
        "groups": grouped,
        "counts": {name: len(people) for name, people in grouped.items()},
    }


@app.get("/manifest.json")
def get_manifest():
    return JSONResponse({
        "name": "График работы",
        "short_name": "График",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f3f6fb",
        "theme_color": "#f3f6fb",
        "icons": [{"src": "/static/app-icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}]
    })

def get_current_user(session: Optional[str] = Cookie(None), db: Session = Depends(get_db)):
    user_id = read_session_token(session)
    if user_id is None:
        return None
    user = db.query(models.Employee).filter(models.Employee.id == user_id).first()
    if not user or read_session_token(session, credential_version=user.password_hash) != user_id:
        return None
    return user


def require_manager(user: Optional[models.Employee]) -> models.Employee:
    if not user:
        raise HTTPException(status_code=401, detail="Необходимо войти в систему.")
    if user.role not in MANAGEMENT_ROLES:
        raise HTTPException(status_code=403, detail="Действие доступно только руководству.")
    return user


def require_admin(user: Optional[models.Employee]) -> models.Employee:
    if not user:
        raise HTTPException(status_code=401, detail="Необходимо войти в систему.")
    if user.role != "Админ":
        raise HTTPException(status_code=403, detail="Действие доступно только администратору.")
    return user


def require_employee_creator(user: Optional[models.Employee]) -> models.Employee:
    if not user:
        raise HTTPException(status_code=401, detail="Необходимо войти в систему.")
    if user.role not in EMPLOYEE_CREATOR_ROLES:
        raise HTTPException(status_code=403, detail="Создавать профили могут только начальник или администратор.")
    return user


def can_assign_access_role(user: models.Employee, role: str) -> bool:
    if role not in EMPLOYEE_ROLES:
        return False
    if user.role == "Админ":
        return True
    return user.role == "Менеджер" and role in MANAGER_ASSIGNABLE_ROLES


def set_session_cookie(response: Response, user: models.Employee) -> None:
    response.set_cookie(
        key="session",
        value=create_session_token(user.id, credential_version=user.password_hash),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(
        request=request, name="login.html", context={"demo_mode": DEMO_MODE}
    )


@app.post("/login")
def login_user(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    remote_addr = request.client.host if request.client else "unknown"
    username = username.strip()
    retry_after = login_retry_after(remote_addr, username)
    if retry_after:
        response = templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Слишком много попыток входа. Подождите и попробуйте снова.", "demo_mode": DEMO_MODE},
            status_code=429,
        )
        response.headers["Retry-After"] = str(retry_after)
        return response

    if len(username) > 120 or len(password) > 1024:
        record_login_failure(remote_addr, username)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Неверный логин или пароль", "demo_mode": DEMO_MODE},
            status_code=401,
        )

    user = db.query(models.Employee).filter(models.Employee.username == username).first()
    password_hash = user.password_hash if user else _DUMMY_LOGIN_PASSWORD_HASH
    if not user or not verify_password(password, password_hash):
        record_login_failure(remote_addr, username)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Неверный логин или пароль", "demo_mode": DEMO_MODE},
            status_code=401,
        )

    clear_login_failures(remote_addr, username)
    if needs_password_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        db.commit()

    redirect = RedirectResponse(url="/?welcome=1", status_code=303)
    set_session_cookie(redirect, user)
    return redirect



@app.get("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session", path="/", httponly=True, secure=COOKIE_SECURE, samesite="strict")
    return response


@app.get("/", response_class=HTMLResponse)
def get_employees_page(
    request: Request,
    search: Optional[str] = None,
    sort: Optional[str] = "name",
    summary_date: Optional[str] = None,
    welcome: Optional[int] = None,
    notice: Optional[str] = None,
    page: int = 1,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)

    user_preferences = get_preferences(db, current_user.id)
    ensure_shift_reminders(db, current_user, user_preferences)
    db.commit()
    unread_notifs = db.query(models.Notification).filter(
        models.Notification.employee_id == current_user.id,
        models.Notification.is_read.is_(False),
    ).order_by(models.Notification.id.desc()).limit(20).all()

    user_schedule = employee_shifts(current_user)
    today_shift = user_schedule[TODAY_INDEX] if len(user_schedule) > TODAY_INDEX else "В"
    working_today = today_shift if shift_hours(today_shift) > 0 else None

    selected_date = date(CALENDAR_YEAR, CALENDAR_MONTH, TODAY_INDEX + 1)
    if summary_date:
        try:
            requested_date = date.fromisoformat(summary_date)
        except ValueError:
            raise HTTPException(400, detail="Некорректная дата сводки.")
        if requested_date.year != CALENDAR_YEAR or requested_date.month != CALENDAR_MONTH:
            raise HTTPException(400, detail="Выберите дату текущего месяца.")
        selected_date = requested_date
    selected_day_index = selected_date.day - 1

    if current_user.role in MANAGEMENT_ROLES:
        query = db.query(models.Employee)
        if search:
            query = query.filter(models.Employee.name.icontains(search.strip()))
        if sort == "role":
            query = query.order_by(models.Employee.position.asc(), models.Employee.name.asc())
        else:
            query = query.order_by(models.Employee.name.asc())
        employee_count = query.count()
        page_size = 15
        total_pages = max(1, (employee_count + page_size - 1) // page_size)
        page_number = max(1, min(page, total_pages))
        employees_data = query.offset((page_number - 1) * page_size).limit(page_size).all()
        pending_requests = db.query(models.LeaveRequest).filter(
            models.LeaveRequest.status == "Ожидает"
        ).all()
        access_employees = employees_data if current_user.role == "Админ" else []
        all_employees = db.query(models.Employee.name, models.Employee.schedule).order_by(models.Employee.name.asc()).all()
        staffing_summary = build_shift_summary(all_employees, selected_day_index)
        previous_url = "/?" + urlencode({"page": page_number - 1, "search": search or "", "sort": sort or "name", "summary_date": selected_date.isoformat()}) if page_number > 1 else None
        next_url = "/?" + urlencode({"page": page_number + 1, "search": search or "", "sort": sort or "name", "summary_date": selected_date.isoformat()}) if page_number < total_pages else None
    else:
        employees_data = [current_user]
        employee_count = 1
        page_number = total_pages = 1
        previous_url = next_url = None
        access_employees = []
        pending_requests = []
        staffing_summary = None

    for employee in employees_data:
        shifts = employee_shifts(employee)
        employee.schedule_view = " ".join(shifts)
        employee.work_hours = sum(shift_hours(shift) for shift in shifts)
        employee.salary = employee.work_hours * employee.hourly_rate

    return templates.TemplateResponse(
        request=request,
        name="employees.html",
        context={
            "current_user": current_user,
            "employees": employees_data,
            "days": DAYS,
            "month_label": month_label,
            "today_index": TODAY_INDEX,
            "pending_requests": pending_requests,
            "search": search or "",
            "sort": sort,
            "unread_notifs": unread_notifs,
            "working_today": working_today,
            "today_name": DAYS[TODAY_INDEX],
            "employee_count": employee_count,
            "page_number": page_number,
            "total_pages": total_pages,
            "previous_url": previous_url,
            "next_url": next_url,
            "access_employees": access_employees,
            "staffing_summary": staffing_summary,
            "summary_date": selected_date.isoformat(),
            "summary_date_label": selected_date.strftime("%d.%m.%Y"),
            "calendar_first_day": date(CALENDAR_YEAR, CALENDAR_MONTH, 1).isoformat(),
            "calendar_last_day": date(CALENDAR_YEAR, CALENDAR_MONTH, len(DAYS)).isoformat(),
            "pattern_start_date": date(CALENDAR_YEAR, CALENDAR_MONTH, TODAY_INDEX + 1).isoformat(),
            "preferences": user_preferences,
            "dashboard_order": normalize_dashboard_order(user_preferences.dashboard_layout, DASHBOARD_ICON_ORDER),
            "dashboard_widget_order": normalize_dashboard_order(user_preferences.dashboard_widget_layout, DASHBOARD_WIDGET_ORDER),
            "demo_mode": DEMO_MODE,
            "welcome": bool(welcome),
            "notice_text": {
                "leave-sent": "Заявка на отгул отправлена.",
                "leave-processed": "Заявка обработана, сотрудник получит уведомление.",
                "schedule-saved": "Изменения графика сохранены.",
                "my-schedule-saved": "Ваш график обновлён.",
                "profile-saved": "Профиль обновлён.",
                "password-reset": "Пароль сотрудника обновлён.",
                "preferences-saved": "Настройки интерфейса сохранены.",
            }.get(notice or ""),
        },
    )


@app.post("/read-notifications")
def read_notifications(
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    db.query(models.Notification).filter(
        models.Notification.employee_id == current_user.id
    ).update({"is_read": True})
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.post("/save-preferences")
async def save_preferences(
    request: Request,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        raise HTTPException(401, detail="Необходимо войти в систему.")
    form = await request.form()
    preferences = get_preferences(db, current_user.id)

    if "theme" in form:
        theme = str(form.get("theme", ""))
        if theme not in {"light", "dark"}:
            raise HTTPException(400, detail="Недопустимая тема оформления.")
        preferences.theme = theme
    if "calendar_view" in form:
        calendar_view = str(form.get("calendar_view", ""))
        if calendar_view not in {"week", "month"}:
            raise HTTPException(400, detail="Недопустимый режим календаря.")
        preferences.calendar_view = calendar_view
    if "dashboard_layout" in form:
        raw_layout = str(form.get("dashboard_layout", ""))
        if len(raw_layout) > 4096:
            raise HTTPException(400, detail="Настройка расположения блоков слишком длинная.")
        try:
            layout = json.loads(raw_layout)
        except (TypeError, ValueError):
            raise HTTPException(400, detail="Не удалось прочитать порядок блоков.")
        if not isinstance(layout, list) or any(not isinstance(item, str) for item in layout):
            raise HTTPException(400, detail="Некорректный порядок блоков.")
        if any(item not in DASHBOARD_ICON_ORDER for item in layout):
            raise HTTPException(400, detail="В настройках есть неизвестный значок.")
        preferences.dashboard_layout = json.dumps(
            normalize_dashboard_order(layout, DASHBOARD_ICON_ORDER), ensure_ascii=False, separators=(",", ":")
        )
    if "dashboard_widget_layout" in form:
        raw_layout = str(form.get("dashboard_widget_layout", ""))
        if len(raw_layout) > 4096:
            raise HTTPException(400, detail="Настройка блоков слишком длинная.")
        try:
            layout = json.loads(raw_layout)
        except (TypeError, ValueError):
            raise HTTPException(400, detail="Не удалось прочитать расположение блоков.")
        if not isinstance(layout, list) or any(not isinstance(item, str) for item in layout):
            raise HTTPException(400, detail="Некорректный порядок блоков.")
        if any(item not in DASHBOARD_WIDGET_ORDER for item in layout):
            raise HTTPException(400, detail="В настройках есть неизвестный блок.")
        preferences.dashboard_widget_layout = json.dumps(
            normalize_dashboard_order(layout, DASHBOARD_WIDGET_ORDER), ensure_ascii=False, separators=(",", ":")
        )

    boolean_fields = {
        "compact_schedule": "compact_schedule",
        "notify_shift_changes": "notify_shift_changes",
        "notify_leave_updates": "notify_leave_updates",
        "shift_reminders": "shift_reminders",
    }
    for form_field, model_field in boolean_fields.items():
        if "settings_form" in form or form_field in form:
            setattr(preferences, model_field, str(form.get(form_field, "")) == "1")

    db.commit()
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JSONResponse({"ok": True, "theme": preferences.theme, "calendar_view": preferences.calendar_view})
    return RedirectResponse(url="/?notice=preferences-saved", status_code=303)


@app.post("/request-leave/{emp_id}/{day_index}")
def request_leave_day(
    emp_id: int,
    day_index: int,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    is_manager = current_user.role in MANAGEMENT_ROLES
    if not is_manager and emp_id != current_user.id:
        raise HTTPException(403, detail="Нельзя отправить заявку за другого сотрудника.")
    if emp_id == current_user.id and not current_user.can_request_leave:
        raise HTTPException(403, detail="Подача заявок на отгул отключена руководством.")
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    shifts = employee_shifts(employee)
    if day_index < 0 or day_index >= len(shifts) or day_index >= len(DAYS):
        raise HTTPException(400, detail="Некорректная дата.")
    if shift_hours(shifts[day_index]) <= 0:
        raise HTTPException(400, detail="Отгул можно запросить только на рабочую смену.")
    duplicate = db.query(models.LeaveRequest).filter_by(
        employee_id=employee.id, day_index=day_index, status="Ожидает"
    ).first()
    if not duplicate:
        db.add(models.LeaveRequest(employee_id=employee.id, day_index=day_index))
        request_date = date(CALENDAR_YEAR, CALENDAR_MONTH, day_index + 1).strftime("%d.%m.%Y")
        for manager in db.query(models.Employee).filter(models.Employee.role.in_(MANAGEMENT_ROLES)).all():
            manager_preferences = get_preferences(db, manager.id)
            if manager_preferences.notify_leave_updates:
                add_notification_once(
                    db,
                    manager.id,
                    f"{employee.name} запросил(а) отгул на {request_date}.",
                )
        db.commit()
    return RedirectResponse(url="/?notice=leave-sent", status_code=303)


@app.post("/process-leave/{req_id}/{action}")
def process_leave(
    req_id: int,
    action: str,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_manager(current_user)
    if action not in {"approve", "reject"}:
        raise HTTPException(400, detail="Неизвестное действие.")
    request_item = db.query(models.LeaveRequest).filter_by(id=req_id).first()
    if not request_item:
        raise HTTPException(404, detail="Заявка не найдена.")
    if request_item.status != "Ожидает":
        raise HTTPException(409, detail="Эта заявка уже обработана.")
    employee = request_item.employee
    if not 0 <= request_item.day_index < len(DAYS):
        raise HTTPException(400, detail="Некорректная дата заявки.")
    if action == "approve":
        request_item.status = "Одобрено"
        schedule = employee_shifts(employee)
        if 0 <= request_item.day_index < len(schedule):
            schedule[request_item.day_index] = "О"
            employee.schedule = " ".join(schedule)
        message = f"🟢 Ваш отгул на {DAYS[request_item.day_index]} одобрен."
    else:
        request_item.status = "Отклонено"
        message = f"🔴 Ваш отгул на {DAYS[request_item.day_index]} отклонён."
    employee_preferences = get_preferences(db, employee.id)
    if employee_preferences.notify_leave_updates:
        add_notification_once(db, employee.id, message)
    db.commit()
    return RedirectResponse(url="/?notice=leave-processed", status_code=303)


@app.post("/apply-template/{emp_id}/{template}")
def apply_template(
    emp_id: int,
    template: str,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_manager(current_user)
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    patterns = {
        "2_2": SCHEDULE_TEMPLATES["2_2"],
        "3_3": SCHEDULE_TEMPLATES["3_3"],
        "5_2": SCHEDULE_TEMPLATES["5_2"],
    }
    if template not in patterns:
        raise HTTPException(400, detail="Неизвестный шаблон графика.")
    pattern = patterns[template]
    employee.schedule = " ".join(pattern[i % len(pattern)] for i in range(len(DAYS)))
    employee_preferences = get_preferences(db, employee.id)
    if employee_preferences.notify_shift_changes:
        add_notification_once(
            db,
            employee.id,
            f"Ваш график обновлён шаблоном {template.replace('_', '/')} на {month_label.lower()}.",
        )
    db.commit()
    return RedirectResponse(url="/?notice=schedule-saved", status_code=303)


def normalize_hours_input(value: str) -> str:
    raw_value = str(value or "").strip().replace(",", ".")
    if not re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?", raw_value):
        raise HTTPException(400, detail="Введите количество часов числом от 1 до 24.")
    try:
        hours = float(raw_value)
    except ValueError:
        raise HTTPException(400, detail="Введите корректное количество часов.")
    if not 1 <= hours <= 24:
        raise HTTPException(400, detail="Смена должна быть от 1 до 24 часов.")
    return f"{hours:g}"


@app.post("/my-schedule-pattern")
def update_my_schedule_pattern(
    pattern: str = Form(...),
    start_date: str = Form(...),
    shift_kind: str = Form(...),
    custom_hours: str = Form(""),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    match = re.fullmatch(r"(\d{1,2})\s*/\s*(\d{1,2})", pattern.strip())
    if not match:
        raise HTTPException(400, detail="Укажите цикл в формате 2/2, 3/3 или 5/2.")
    work_days, rest_days = map(int, match.groups())
    if not 1 <= work_days <= 31 or not 1 <= rest_days <= 31:
        raise HTTPException(400, detail="Рабочие и выходные блоки должны быть от 1 до 31 дня.")
    try:
        anchor_date = date.fromisoformat(start_date)
    except (TypeError, ValueError):
        raise HTTPException(400, detail="Выберите дату начала цикла.")
    if anchor_date.year != CALENDAR_YEAR or anchor_date.month != CALENDAR_MONTH:
        raise HTTPException(400, detail="Дата начала должна быть в отображаемом месяце.")
    if shift_kind == "day":
        work_shift = "Д"
    elif shift_kind == "night":
        work_shift = "Н"
    elif shift_kind == "hours":
        work_shift = normalize_hours_input(custom_hours)
    else:
        raise HTTPException(400, detail="Выберите тип смены.")

    employee = current_user
    schedule = employee_shifts(employee)
    cycle_length = work_days + rest_days
    for day_index in range(anchor_date.day - 1, len(DAYS)):
        if schedule[day_index] == "О":
            continue
        cycle_position = (day_index + 1 - anchor_date.day) % cycle_length
        schedule[day_index] = work_shift if cycle_position < work_days else "В"
    employee.schedule = " ".join(schedule)
    db.commit()
    return RedirectResponse(url="/?notice=my-schedule-saved", status_code=303)


@app.post("/update-shift/{emp_id}/{day_index}")
def update_shift(
    emp_id: int,
    day_index: int,
    new_shift: str = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        raise HTTPException(401, detail="Необходимо войти в систему.")
    is_manager = current_user.role in MANAGEMENT_ROLES
    if not is_manager and current_user.id != emp_id:
        raise HTTPException(403, detail="Сотрудник может менять только собственный график.")
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    schedule = employee_shifts(employee)
    allowed_shifts = {"22", "11", "8", "0", "Д", "Н", "В", "О"}
    if not 0 <= day_index < len(DAYS):
        raise HTTPException(400, detail="Некорректная дата.")
    if new_shift not in allowed_shifts:
        typed_shift = re.fullmatch(r"([ДН]):(.+)", new_shift)
        if typed_shift:
            new_shift = f"{typed_shift.group(1)}:{normalize_hours_input(typed_shift.group(2))}"
        else:
            new_shift = normalize_hours_input(new_shift)
    if new_shift == "О" and not is_manager:
        raise HTTPException(403, detail="Отгул должен быть подтверждён руководителем.")
    old_shift = schedule[day_index]
    if old_shift == "О" and not is_manager:
        raise HTTPException(403, detail="Утверждённый отгул нельзя изменить самостоятельно.")
    schedule[day_index] = new_shift
    employee.schedule = " ".join(schedule)
    if old_shift != new_shift:
        employee_preferences = get_preferences(db, employee.id)
        if employee_preferences.notify_shift_changes:
            shift_date = date(CALENDAR_YEAR, CALENDAR_MONTH, day_index + 1)
            shift_name = describe_shift(new_shift)
            old_shift_name = describe_shift(old_shift)
            add_notification_once(
                db,
                employee.id,
                f"График изменён: {shift_date:%d.%m.%Y} — с «{old_shift_name}» на «{shift_name}».",
            )
    db.commit()
    return RedirectResponse(url="/?notice=schedule-saved", status_code=303)


@app.post("/add-employee")
def add_employee(
    request: Request,
    name: str = Form(...),
    position: str = Form(...),
    role: str = Form("Сотрудник"),
    phone: str = Form(""),
    email: str = Form(""),
    schedule_template: str = Form("off"),
    can_edit_profile: str = Form("1"),
    can_request_leave: str = Form("1"),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    current_user = require_employee_creator(current_user)
    name = " ".join(name.split())
    position = " ".join(position.split())
    phone, email = phone.strip(), email.strip()
    if len(name) < 2 or len(name) > 100:
        raise HTTPException(400, detail="Укажите ФИО длиной от 2 до 100 символов.")
    if len(position) < 2 or len(position) > 100:
        raise HTTPException(400, detail="Введите должность длиной от 2 до 100 символов.")
    if not can_assign_access_role(current_user, role):
        raise HTTPException(400, detail="Эту роль нельзя назначить с вашим уровнем доступа.")
    if schedule_template not in SCHEDULE_TEMPLATES:
        raise HTTPException(400, detail="Недопустимый шаблон графика.")
    if can_edit_profile not in {"0", "1"} or can_request_leave not in {"0", "1"}:
        raise HTTPException(400, detail="Проверьте индивидуальные права сотрудника.")
    if len(phone) > 50 or len(email) > 254:
        raise HTTPException(400, detail="Проверьте длину телефона и электронной почты.")

    existing_usernames = {row[0] for row in db.query(models.Employee.username).all()}
    employee, credential = make_employee(
        name=name,
        position=position,
        role=role,
        phone=phone,
        email=email,
        schedule_template=schedule_template,
        can_edit_profile=can_edit_profile == "1",
        can_request_leave=can_request_leave == "1",
        existing_usernames=existing_usernames,
    )
    db.add(employee)
    db.commit()
    return credentials_response(request, [credential])


@app.post("/add-employees")
def add_employees(
    request: Request,
    names: list[str] = Form(...),
    positions: list[str] = Form(...),
    roles: list[str] = Form(...),
    phones: list[str] = Form(...),
    emails: list[str] = Form(...),
    schedule_templates: list[str] = Form(...),
    can_edit_profiles: list[str] = Form(...),
    can_request_leaves: list[str] = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    current_user = require_employee_creator(current_user)
    if not (
        len(names) == len(positions) == len(roles) == len(phones) == len(emails)
        == len(schedule_templates) == len(can_edit_profiles) == len(can_request_leaves)
    ):
        raise HTTPException(400, detail="Проверьте заполнение строк формы: количество полей не совпадает.")

    entries = []
    rows = zip(names, positions, roles, phones, emails, schedule_templates, can_edit_profiles, can_request_leaves)
    for raw_name, raw_position, role, raw_phone, raw_email, schedule_template, edit_profile, request_leave in rows:
        name = " ".join(raw_name.split())
        position = " ".join(raw_position.split())
        phone, email = raw_phone.strip(), raw_email.strip()
        if not name and not position and not phone and not email:
            continue
        if len(name) < 2 or len(name) > 100:
            raise HTTPException(400, detail="Для каждой заполненной строки укажите корректное ФИО.")
        if len(position) < 2 or len(position) > 100:
            raise HTTPException(400, detail="Для каждой заполненной строки укажите должность.")
        if not can_assign_access_role(current_user, role):
            raise HTTPException(400, detail="Эту роль нельзя назначить с вашим уровнем доступа.")
        if schedule_template not in SCHEDULE_TEMPLATES:
            raise HTTPException(400, detail="Недопустимый шаблон графика.")
        if edit_profile not in {"0", "1"} or request_leave not in {"0", "1"}:
            raise HTTPException(400, detail="Проверьте индивидуальные права сотрудника.")
        if len(phone) > 50 or len(email) > 254:
            raise HTTPException(400, detail="Проверьте длину телефона и электронной почты.")
        entries.append((name, position, role, phone, email, schedule_template, edit_profile == "1", request_leave == "1"))

    if not entries:
        raise HTTPException(400, detail="Добавьте хотя бы одного сотрудника.")

    existing_usernames = {row[0] for row in db.query(models.Employee.username).all()}
    employees, credentials = [], []
    for name, position, role, phone, email, schedule_template, edit_profile, request_leave in entries:
        employee, credential = make_employee(
            name=name,
            position=position,
            role=role,
            phone=phone,
            email=email,
            schedule_template=schedule_template,
            can_edit_profile=edit_profile,
            can_request_leave=request_leave,
            existing_usernames=existing_usernames,
        )
        employees.append(employee)
        credentials.append(credential)

    db.add_all(employees)
    db.commit()
    return credentials_response(request, credentials)


@app.post("/update-profile")
def update_profile(
    phone: str = Form(""),
    email: str = Form(""),
    new_password: str = Form(""),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    password_changed = bool(new_password.strip())
    if not current_user.can_edit_profile and not password_changed:
        raise HTTPException(403, detail="Редактирование контактов профиля отключено руководством.")
    if new_password.strip() and len(new_password.strip()) < 12:
        raise HTTPException(400, detail="Новый пароль должен содержать не менее 12 символов.")
    if len(new_password) > 1024:
        raise HTTPException(400, detail="Новый пароль слишком длинный.")
    if current_user.can_edit_profile:
        current_user.phone = phone.strip()[:50] or None
        current_user.email = email.strip()[:254] or None
    if password_changed:
        current_user.password_hash = hash_password(new_password.strip())
    db.commit()
    response = RedirectResponse(url="/?notice=profile-saved", status_code=303)
    if password_changed:
        set_session_cookie(response, current_user)
    return response


@app.post("/update-employee-access/{emp_id}")
def update_employee_access(
    emp_id: int,
    position: str = Form(...),
    role: str = Form(...),
    can_edit_profile: str = Form(...),
    can_request_leave: str = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    position = " ".join(position.split())
    if not 2 <= len(position) <= 100:
        raise HTTPException(400, detail="Введите должность длиной от 2 до 100 символов.")
    if role not in EMPLOYEE_ROLES:
        raise HTTPException(400, detail="Недопустимый уровень доступа.")
    if can_edit_profile not in {"0", "1"} or can_request_leave not in {"0", "1"}:
        raise HTTPException(400, detail="Проверьте индивидуальные права сотрудника.")
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    employee.position = position
    employee.role = role
    employee.can_edit_profile = can_edit_profile == "1"
    employee.can_request_leave = can_request_leave == "1"
    db.commit()
    return RedirectResponse(url="/?notice=employee-access-saved", status_code=303)


@app.post("/reset-password/{emp_id}")
def reset_password(
    emp_id: int,
    new_password: str = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    if len(new_password.strip()) < 12:
        raise HTTPException(400, detail="Новый пароль должен содержать не менее 12 символов.")
    if len(new_password) > 1024:
        raise HTTPException(400, detail="Новый пароль слишком длинный.")
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    employee.password_hash = hash_password(new_password)
    db.commit()
    return RedirectResponse(url="/?notice=password-reset", status_code=303)


@app.get("/export-calendar")
def export_calendar(
    current_user: Optional[models.Employee] = Depends(get_current_user),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    ics_content = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Company Schedule//RU"]
    for i, shift in enumerate(employee_shifts(current_user)):
        if shift in ["Д", "Н", "Р"] or shift.startswith(("Д:", "Н:")):
            day_index = i + 1
            d_str = f"{CALENDAR_YEAR}{CALENDAR_MONTH:02d}{day_index:02d}"
            ics_content.extend([
                "BEGIN:VEVENT", f"DTSTART:{d_str}T090000Z", f"DTEND:{d_str}T180000Z",
                f"SUMMARY:Смена ({shift})", "END:VEVENT",
            ])
    ics_content.append("END:VCALENDAR")
    return Response(
        content="\r\n".join(ics_content), media_type="text/calendar",
        headers={"Content-Disposition": "attachment; filename=schedule.ics"},
    )
