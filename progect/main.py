from fastapi import FastAPI, Depends, Request, Form, Response, Cookie, File, UploadFile, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from typing import Optional
import calendar
import html
import os
import re
import secrets
from pathlib import Path
from datetime import date
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
import models
import io
import openpyxl
from database import engine, SessionLocal, SQLALCHEMY_DATABASE_URL
from security import (
    SESSION_TTL_SECONDS, create_session_token, hash_password, needs_password_rehash,
    read_session_token, verify_password,
)

DEMO_MODE = os.getenv("APP_DEMO_MODE", "0") == "1"
if DEMO_MODE and not SQLALCHEMY_DATABASE_URL.endswith("demo.db"):
    raise RuntimeError("Demo mode requires a separate DATABASE_URL ending in demo.db; app.db is never used for demos.")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "1" if DEMO_MODE else "0") == "1"

models.Base.metadata.create_all(bind=engine)
app = FastAPI(title="График работы")
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

MONTH_ABBREVIATIONS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
MONTH_NAMES = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
if DEMO_MODE:
    demo_today = date.today()
    CALENDAR_YEAR, CALENDAR_MONTH = demo_today.year, demo_today.month
    TODAY_INDEX = demo_today.day - 1
    month_label = f"{MONTH_NAMES[CALENDAR_MONTH - 1].capitalize()} {CALENDAR_YEAR}"
    DAYS = [f"{day} {MONTH_ABBREVIATIONS[CALENDAR_MONTH - 1]}" for day in range(1, calendar.monthrange(CALENDAR_YEAR, CALENDAR_MONTH)[1] + 1)]
else:
    CALENDAR_YEAR, CALENDAR_MONTH = 2026, 11
    TODAY_INDEX = 2
    month_label = "Ноябрь 2026"
    DAYS = [f"{day} ноя" for day in range(1, 31)]

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

def shift_hours(value: str) -> float:
    """Return hours for both legacy shift labels and numeric hour values."""
    if value in {"Д", "Н"}:
        return 12
    if value == "Р":
        return 8
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0

def parse_month_schedule_sheet(sheet):
    """Read the active month-sheet layout: ФИО column plus consecutive day columns."""
    header_row = None
    name_col = None
    for row_index in range(1, min(sheet.max_row, 15) + 1):
        for col_index in range(1, sheet.max_column + 1):
            value = sheet.cell(row_index, col_index).value
            if isinstance(value, str) and value.strip().casefold() in {"фио", "ф.и.о."}:
                header_row = row_index
                name_col = col_index
                break
        if header_row is not None:
            break

    if header_row is None:
        return None

    first_day_col = None
    for col_index in range(name_col + 1, sheet.max_column + 1):
        value = sheet.cell(header_row, col_index).value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 1:
            first_day_col = col_index
            break

    if first_day_col is None:
        return None

    day_columns = []
    expected_day = 1
    for col_index in range(first_day_col, sheet.max_column + 1):
        value = sheet.cell(header_row, col_index).value
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or value != expected_day
        ):
            break
        day_columns.append(col_index)
        expected_day += 1
        if expected_day > 31:
            break

    if len(day_columns) != len(DAYS):
        raise ValueError(
            f"На листе найдено дней: {len(day_columns)}, "
            f"а приложение ожидает {len(DAYS)}."
        )

    records = []
    seen_names = set()
    for row_index in range(header_row + 1, sheet.max_row + 1):
        serial = sheet.cell(row_index, 1).value
        name_value = sheet.cell(row_index, name_col).value
        is_serial = (
            isinstance(serial, (int, float))
            and not isinstance(serial, bool)
            and float(serial).is_integer()
        )
        if (
            not is_serial
            or not isinstance(name_value, str)
            or not name_value.strip()
            or sheet.cell(row_index, 34).value != "Норма смен"
        ):
            continue

        name = " ".join(name_value.split())
        name_key = name.casefold()
        if name_key in seen_names:
            raise ValueError(f"В листе повторяется сотрудник: {name}")
        seen_names.add(name_key)

        shifts = []
        for col_index in day_columns:
            value = sheet.cell(row_index, col_index).value
            if value is None or (isinstance(value, str) and not value.strip()):
                shifts.append("В")
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                shifts.append(str(int(value)) if float(value).is_integer() else str(value))
            else:
                shifts.append(str(value).strip())
        records.append({"name": name, "schedule": " ".join(shifts)})

    if not records:
        raise ValueError("Не найдены строки сотрудников с ФИО и номером в первой колонке.")
    return records

def _theme_palette(workbook):
    if not workbook.loaded_theme:
        return []
    try:
        root = ET.fromstring(workbook.loaded_theme)
        scheme = root.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}clrScheme")
        if scheme is None:
            return []
        palette = []
        for item in list(scheme):
            color_node = list(item)[0] if list(item) else None
            if color_node is None:
                palette.append(None)
            else:
                palette.append(color_node.attrib.get("lastClr") or color_node.attrib.get("val"))
        return palette
    except ET.ParseError:
        return []

def _excel_color(color, workbook):
    if color is None:
        return None
    raw = None
    if color.type == "rgb" and color.rgb:
        raw = str(color.rgb)[-6:]
        if str(color.rgb)[:2].lower() == "00":
            return None
    elif color.type == "indexed" and color.indexed is not None:
        from openpyxl.styles.colors import COLOR_INDEX
        if 0 <= color.indexed < len(COLOR_INDEX):
            raw = COLOR_INDEX[color.indexed][-6:]
    elif color.type == "theme" and color.theme is not None:
        palette = _theme_palette(workbook)
        if 0 <= color.theme < len(palette) and palette[color.theme]:
            raw = palette[color.theme][-6:]
    if not raw or not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
        return None
    channels = [int(raw[i:i + 2], 16) for i in (0, 2, 4)]
    tint = color.tint or 0
    if tint:
        if tint < 0:
            channels = [round(channel * (1 + tint)) for channel in channels]
        else:
            channels = [round(channel * (1 - tint) + 255 * tint) for channel in channels]
    return "#" + "".join(f"{max(0, min(255, channel)):02x}" for channel in channels)

def render_excel_sheet(sheet):
    """Render the imported worksheet as a styled HTML grid, keeping its layout and merges."""
    workbook = sheet.parent
    style_rules = {}
    border_widths = {
        "hair": "1px", "thin": "1px", "dotted": "1px", "dashed": "1px",
        "dashDot": "1px", "dashDotDot": "1px", "medium": "2px",
        "mediumDashed": "2px", "mediumDashDot": "2px", "mediumDashDotDot": "2px",
        "slantDashDot": "2px", "thick": "3px", "double": "3px",
    }

    def style_class(cell):
        style_id = cell.style_id
        if style_id not in style_rules:
            pieces = []
            font = cell.font
            if font.name:
                safe_font = re.sub(r"[^A-Za-z0-9 _,-]", "", font.name)
                if safe_font:
                    pieces.append("font-family:" + html.escape(safe_font, quote=True))
            if font.sz:
                pieces.append(f"font-size:{font.sz:g}pt")
            if font.bold:
                pieces.append("font-weight:700")
            if font.italic:
                pieces.append("font-style:italic")
            if font.color:
                color = _excel_color(font.color, workbook)
                if color:
                    pieces.append("color:" + color)
            decorations = []
            if font.underline:
                decorations.append("underline")
            if font.strike:
                decorations.append("line-through")
            if decorations:
                pieces.append("text-decoration:" + " ".join(decorations))

            fill = cell.fill
            if fill.fill_type == "solid":
                color = _excel_color(fill.fgColor, workbook)
                if color:
                    pieces.append("background-color:" + color)

            alignment = cell.alignment
            horizontal = {
                "left": "left", "center": "center", "right": "right",
                "fill": "justify", "justify": "justify", "distributed": "justify",
            }.get(alignment.horizontal)
            if horizontal:
                pieces.append("text-align:" + horizontal)
            vertical = {"top": "top", "center": "middle", "bottom": "bottom"}.get(alignment.vertical)
            if vertical:
                pieces.append("vertical-align:" + vertical)
            if alignment.wrap_text:
                pieces.append("white-space:pre-wrap")
                pieces.append("overflow-wrap:anywhere")
            elif alignment.shrink_to_fit:
                pieces.append("white-space:nowrap")
                pieces.append("overflow:hidden")
            if alignment.indent:
                pieces.append(f"padding-left:{min(alignment.indent, 15) * 8}px")
            if alignment.text_rotation:
                pieces.append("writing-mode:vertical-rl;transform:rotate(180deg)")

            for side_name in ("left", "right", "top", "bottom"):
                side = getattr(cell.border, side_name)
                if not side or not side.style:
                    continue
                color = _excel_color(side.color, workbook) or "#000000"
                border_style = "double" if side.style == "double" else (
                    "dotted" if side.style in {"hair", "dotted"} else
                    "dashed" if "dash" in side.style.lower() else "solid"
                )
                pieces.append(f"border-{side_name}:{border_widths.get(side.style, '1px')} {border_style} {color}")
            style_rules[style_id] = ";".join(pieces)
        return f"x{style_id}"

    merged_anchors = {}
    merged_covered = set()
    for merged in sheet.merged_cells.ranges:
        min_col, min_row, max_col, max_row = merged.bounds
        merged_anchors[(min_row, min_col)] = (max_row - min_row + 1, max_col - min_col + 1)
        for row_index in range(min_row, max_row + 1):
            for col_index in range(min_col, max_col + 1):
                if (row_index, col_index) != (min_row, min_col):
                    merged_covered.add((row_index, col_index))

    columns = []
    for col_index in range(1, sheet.max_column + 1):
        dimension = sheet.column_dimensions[openpyxl.utils.get_column_letter(col_index)]
        width = dimension.width if dimension.width is not None else sheet.sheet_format.defaultColWidth
        width = width if width is not None else 8.43
        css = f"width:{max(18, round(width * 7 + 5))}px"
        if dimension.hidden:
            css += ";display:none"
        columns.append(f'<col style="{css}">')

    body_rows = []
    for row_index in range(1, sheet.max_row + 1):
        dimension = sheet.row_dimensions[row_index]
        row_style = f' style="height:{dimension.height:g}pt"' if dimension.height else ""
        if dimension.hidden:
            row_style = row_style[:-1] + ';display:none"' if row_style else ' style="display:none"'
        cells = []
        for col_index in range(1, sheet.max_column + 1):
            if (row_index, col_index) in merged_covered:
                continue
            cell = sheet.cell(row_index, col_index)
            rowspan, colspan = merged_anchors.get((row_index, col_index), (1, 1))
            spans = (f' rowspan="{rowspan}"' if rowspan > 1 else "") + (f' colspan="{colspan}"' if colspan > 1 else "")
            value = "" if cell.value is None else html.escape(str(cell.value), quote=False).replace("\n", "<br>")
            cells.append(f'<td class="{style_class(cell)}"{spans}>{value}</td>')
        body_rows.append(f"<tr{row_style}>{''.join(cells)}</tr>")

    css = "".join(f".x{style_id}{{{rules}}}" for style_id, rules in style_rules.items())
    grid = "border:1px solid #d9d9d9;" if sheet.sheet_view.showGridLines is not False else ""
    return (
        f"<style>.excel-sheet{{border-collapse:collapse;table-layout:fixed;width:max-content;min-width:100%;font-family:Arial,sans-serif;font-size:10pt;{grid}}}"
        f".excel-sheet td{{box-sizing:border-box;padding:2px 4px;overflow:hidden;}}{css}</style>"
        f'<table class="excel-sheet"><colgroup>{"".join(columns)}</colgroup><tbody>{"".join(body_rows)}</tbody></table>'
    )

def save_excel_view(db, title, html_content):
    view = db.query(models.ImportedSchedule).filter_by(id=1).first()
    if view is None:
        view = models.ImportedSchedule(id=1, title=title, html_content=html_content)
        db.add(view)
    else:
        view.title = title
        view.html_content = html_content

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
    return db.query(models.Employee).filter(models.Employee.id == user_id).first()


def require_manager(user: Optional[models.Employee]) -> models.Employee:
    if not user:
        raise HTTPException(status_code=401, detail="Необходимо войти в систему.")
    if user.role not in {"Админ", "Менеджер"}:
        raise HTTPException(status_code=403, detail="Действие доступно только руководству.")
    return user


def require_admin(user: Optional[models.Employee]) -> models.Employee:
    if not user:
        raise HTTPException(status_code=401, detail="Необходимо войти в систему.")
    if user.role != "Админ":
        raise HTTPException(status_code=403, detail="Действие доступно только администратору.")
    return user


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
    user = db.query(models.Employee).filter(models.Employee.username == username.strip()).first()
    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Неверный логин или пароль", "demo_mode": DEMO_MODE},
            status_code=401,
        )

    if needs_password_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        db.commit()

    redirect = RedirectResponse(url="/?welcome=1", status_code=303)
    redirect.set_cookie(
        key="session",
        value=create_session_token(user.id),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return redirect


@app.get("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session", path="/")
    return response


@app.get("/", response_class=HTMLResponse)
def get_employees_page(
    request: Request,
    search: Optional[str] = None,
    sort: Optional[str] = "name",
    imported: Optional[int] = None,
    welcome: Optional[int] = None,
    created: Optional[str] = None,
    notice: Optional[str] = None,
    page: int = 1,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)

    unread_notifs = db.query(models.Notification).filter(
        models.Notification.employee_id == current_user.id,
        models.Notification.is_read.is_(False),
    ).all()
    user_schedule = (current_user.schedule or "").split()
    today_shift = user_schedule[TODAY_INDEX] if len(user_schedule) > TODAY_INDEX else "В"
    working_today = today_shift if shift_hours(today_shift) > 0 else None

    if current_user.role in {"Админ", "Менеджер"}:
        query = db.query(models.Employee)
        if search:
            query = query.filter(models.Employee.name.icontains(search.strip()))
        if sort == "role":
            query = query.order_by(models.Employee.role.asc(), models.Employee.name.asc())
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
        access_employees = (
            db.query(models.Employee).order_by(models.Employee.name.asc()).all()
            if current_user.role == "Админ" else []
        )
        previous_url = "/?" + urlencode({"page": page_number - 1, "search": search or "", "sort": sort or "name"}) if page_number > 1 else None
        next_url = "/?" + urlencode({"page": page_number + 1, "search": search or "", "sort": sort or "name"}) if page_number < total_pages else None
    else:
        employees_data = [current_user]
        employee_count = 1
        page_number = total_pages = 1
        previous_url = next_url = None
        access_employees = []
        pending_requests = []

    for employee in employees_data:
        shifts = (employee.schedule or "").split()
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
            "imported_count": imported,
            "has_excel_schedule": db.query(models.ImportedSchedule).filter_by(id=1).first() is not None,
            "employee_count": employee_count,
            "page_number": page_number,
            "total_pages": total_pages,
            "previous_url": previous_url,
            "next_url": next_url,
            "access_employees": access_employees,
            "demo_mode": DEMO_MODE,
            "welcome": bool(welcome),
            "created_username": created,
            "notice_text": {
                "leave-sent": "Заявка на отгул отправлена.",
                "leave-processed": "Заявка обработана, сотрудник получит уведомление.",
                "schedule-saved": "Изменения графика сохранены.",
                "profile-saved": "Профиль обновлён.",
                "password-reset": "Пароль сотрудника обновлён.",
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


@app.post("/request-leave/{emp_id}/{day_index}")
def request_leave_day(
    emp_id: int,
    day_index: int,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    is_manager = current_user.role in {"Админ", "Менеджер"}
    if not is_manager and emp_id != current_user.id:
        raise HTTPException(403, detail="Нельзя отправить заявку за другого сотрудника.")
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    shifts = (employee.schedule or "").split()
    if day_index < 0 or day_index >= len(shifts) or day_index >= len(DAYS):
        raise HTTPException(400, detail="Некорректная дата.")
    if shift_hours(shifts[day_index]) <= 0:
        raise HTTPException(400, detail="Отгул можно запросить только на рабочую смену.")
    duplicate = db.query(models.LeaveRequest).filter_by(
        employee_id=employee.id, day_index=day_index, status="Ожидает"
    ).first()
    if not duplicate:
        db.add(models.LeaveRequest(employee_id=employee.id, day_index=day_index))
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
        schedule = (employee.schedule or "").split()
        if 0 <= request_item.day_index < len(schedule):
            schedule[request_item.day_index] = "О"
            employee.schedule = " ".join(schedule)
        message = f"🟢 Ваш отгул на {DAYS[request_item.day_index]} одобрен."
    else:
        request_item.status = "Отклонено"
        message = f"🔴 Ваш отгул на {DAYS[request_item.day_index]} отклонён."
    db.add(models.Notification(employee_id=employee.id, message=message))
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
        "2_2": ["Д", "Д", "В", "В"],
        "5_2": ["Д", "Д", "Д", "Д", "Д", "В", "В"],
    }
    if template not in patterns:
        raise HTTPException(400, detail="Неизвестный шаблон графика.")
    pattern = patterns[template]
    employee.schedule = " ".join(pattern[i % len(pattern)] for i in range(len(DAYS)))
    db.commit()
    return RedirectResponse(url="/?notice=schedule-saved", status_code=303)


@app.post("/update-shift/{emp_id}/{day_index}")
def update_shift(
    emp_id: int,
    day_index: int,
    new_shift: str = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_manager(current_user)
    employee = db.query(models.Employee).filter_by(id=emp_id).first()
    if not employee:
        raise HTTPException(404, detail="Сотрудник не найден.")
    schedule = (employee.schedule or "").split()
    allowed_shifts = {"22", "11", "8", "0", "Д", "Н", "В", "О"}
    if not 0 <= day_index < min(len(schedule), len(DAYS)) or new_shift not in allowed_shifts:
        raise HTTPException(400, detail="Некорректная смена или дата.")
    schedule[day_index] = new_shift
    employee.schedule = " ".join(schedule)
    db.commit()
    return RedirectResponse(url="/?notice=schedule-saved", status_code=303)


@app.post("/add-employee")
def add_employee(
    name: str = Form(...),
    role: str = Form("Сотрудник"),
    password: str = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    name = " ".join(name.split())
    if len(name) < 2 or len(name) > 100 or len(password) < 12:
        raise HTTPException(400, detail="Укажите имя и пароль не короче 12 символов.")
    if role not in {"Сотрудник", "Менеджер"}:
        raise HTTPException(400, detail="Недопустимая роль.")
    last_employee = db.query(models.Employee).order_by(models.Employee.id.desc()).first()
    new_id = last_employee.id + 1 if last_employee else 1
    existing_usernames = {row[0] for row in db.query(models.Employee.username).all()}
    username = f"user{new_id}"
    while username in existing_usernames:
        new_id += 1
        username = f"user{new_id}"
    db.add(models.Employee(
        name=name,
        role=role,
        username=username,
        password_hash=hash_password(password),
        schedule=" ".join(["В"] * len(DAYS)),
    ))
    db.commit()
    return RedirectResponse(url=f"/?created={username}", status_code=303)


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
    if new_password.strip() and len(new_password) < 12:
        raise HTTPException(400, detail="Новый пароль должен содержать не менее 12 символов.")
    current_user.phone = phone.strip()[:50] or None
    current_user.email = email.strip()[:254] or None
    if new_password.strip():
        current_user.password_hash = hash_password(new_password.strip())
    db.commit()
    return RedirectResponse(url="/?notice=profile-saved", status_code=303)


@app.post("/reset-password/{emp_id}")
def reset_password(
    emp_id: int,
    new_password: str = Form(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    if len(new_password) < 12:
        raise HTTPException(400, detail="Новый пароль должен содержать не менее 12 символов.")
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
    for i, shift in enumerate((current_user.schedule or "").split()):
        if shift in ["Д", "Н", "Р"]:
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


@app.get("/export-excel")
def export_excel(
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_manager(current_user)
    employees = db.query(models.Employee).order_by(models.Employee.name.asc()).all()
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["ID", "ФИО", "Должность", "Телефон", "Email"] + DAYS)
    for employee in employees:
        worksheet.append([
            employee.id, employee.name, employee.role, employee.phone or "", employee.email or "",
        ] + (employee.schedule or "").split()[:len(DAYS)])
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return StreamingResponse(
        output,
        headers={"Content-Disposition": 'attachment; filename="company_schedule.xlsx"'},
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/schedule-excel", response_class=HTMLResponse)
def schedule_excel_page(
    request: Request,
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user:
        return RedirectResponse(url="/login", status_code=303)
    if current_user.role not in {"Админ", "Менеджер"}:
        raise HTTPException(403, detail="Просмотр исходного Excel-графика доступен руководству.")
    view = db.query(models.ImportedSchedule).filter_by(id=1).first()
    if view is None:
        raise HTTPException(404, detail="Сначала загрузите Excel-график.")
    return templates.TemplateResponse(
        request=request, name="excel_schedule.html",
        context={"title": view.title, "sheet_html": view.html_content},
    )


@app.post("/import-excel")
def import_excel(
    file: UploadFile = File(...),
    current_user: Optional[models.Employee] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_manager(current_user)
    if DEMO_MODE:
        raise HTTPException(403, detail="Импорт отключён в демонстрационном режиме: используйте только подготовленные вымышленные данные.")

    contents = file.file.read()
    try:
        workbook = openpyxl.load_workbook(
            filename=io.BytesIO(contents),
            data_only=True,
        )
    except Exception as exc:
        raise HTTPException(400, detail=f"Не удалось открыть Excel-файл: {exc}")

    # Для многостраничного графика берём активный лист (в загруженной книге — ноябрь 2026).
    active_sheet = workbook.active
    try:
        monthly_records = parse_month_schedule_sheet(active_sheet)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc))

    if monthly_records is not None:
        excel_view_html = render_excel_sheet(active_sheet)
        # Заменяем демонстрационный список, сохраняя системные учётные записи.
        protected_roles = {"Админ", "Менеджер"}
        protected_users = [
            employee
            for employee in db.query(models.Employee).all()
            if employee.role in protected_roles
        ]
        protected_ids = {employee.id for employee in protected_users}
        remove_ids = [
            employee.id
            for employee in db.query(models.Employee).all()
            if employee.id not in protected_ids
        ]

        try:
            db.query(models.LeaveRequest).delete(synchronize_session=False)
            db.query(models.Notification).delete(synchronize_session=False)
            if remove_ids:
                db.query(models.Employee).filter(
                    models.Employee.id.in_(remove_ids)
                ).delete(synchronize_session="fetch")

            off_schedule = " ".join(["В"] * len(DAYS))
            for employee in protected_users:
                employee.schedule = off_schedule

            protected_by_name = {
                " ".join((employee.name or "").split()).casefold(): employee
                for employee in protected_users
            }
            existing_names = set(protected_by_name)
            next_id = max((employee.id for employee in protected_users), default=0)
            usernames = {employee.username for employee in protected_users}

            for record in monthly_records:
                name_key = record["name"].casefold()
                if name_key in existing_names:
                    protected_by_name[name_key].schedule = record["schedule"]
                    continue

                next_id += 1
                username = f"user{next_id}"
                while username in usernames:
                    next_id += 1
                    username = f"user{next_id}"
                usernames.add(username)

                db.add(models.Employee(
                    id=next_id,
                    name=record["name"],
                    role="Сотрудник",
                    schedule=record["schedule"],
                    username=username,
                    password_hash=hash_password(secrets.token_urlsafe(24)),
                ))
                existing_names.add(name_key)

            save_excel_view(db, active_sheet.title.strip(), excel_view_html)
            db.commit()
        except Exception:
            db.rollback()
            raise HTTPException(400, detail="Не удалось заменить список. База данных не изменена.")

        return RedirectResponse(url=f"/?imported={len(monthly_records)}", status_code=303)

    # Совместимость с простым экспортом приложения: ID, ФИО, должность,
    # телефон, email, затем по одной колонке на день.
    header = [cell.value for cell in active_sheet[1]]
    normalized_header = [str(value or "").strip().casefold() for value in header]
    if "фио" not in normalized_header:
        raise HTTPException(400, detail="На активном листе не найдена колонка «ФИО».")

    name_col = normalized_header.index("фио")
    if len(normalized_header) < 5:
        raise HTTPException(400, detail="В таблице не хватает колонок с данными сотрудников.")
    excel_view_html = render_excel_sheet(active_sheet)

    for row in active_sheet.iter_rows(min_row=2, values_only=True):
        if len(row) <= name_col or not row[name_col]:
            continue
        name = str(row[name_col]).strip()
        try:
            emp_id = int(row[0]) if row[0] not in (None, "") else None
        except (TypeError, ValueError):
            continue
        role = str(row[2] or "Сотрудник").strip()
        phone = str(row[3] or "").strip()
        email = str(row[4] or "").strip()
        schedule = [
            str(value).strip() if value not in (None, "") else "В"
            for value in row[5:5 + len(DAYS)]
        ]
        schedule += ["В"] * (len(DAYS) - len(schedule))
        schedule_str = " ".join(schedule)

        employee = (
            db.query(models.Employee).filter_by(id=emp_id).first()
            if emp_id is not None
            else db.query(models.Employee).filter_by(name=name).first()
        )
        if employee:
            employee.name = name
            employee.role = role
            employee.phone = phone or None
            employee.email = email or None
            employee.schedule = schedule_str
        else:
            last_employee = db.query(models.Employee).order_by(models.Employee.id.desc()).first()
            new_id = last_employee.id + 1 if last_employee else 1
            db.add(models.Employee(
                id=new_id,
                name=name,
                role=role,
                phone=phone or None,
                email=email or None,
                schedule=schedule_str,
                username=f"user{new_id}",
                password_hash=hash_password(secrets.token_urlsafe(24)),
            ))

    save_excel_view(db, active_sheet.title.strip(), excel_view_html)
    db.commit()
    return RedirectResponse(url="/", status_code=303)