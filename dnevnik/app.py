import io
import os
import random
import secrets

from collections import defaultdict
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import (
    Alignment,
    Border,
    Font,
    PatternFill,
    Side,
)
from openpyxl.utils import get_column_letter
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from werkzeug.security import (
    check_password_hash,
    generate_password_hash,
)

from models import (
    Classroom,
    Grade,
    Lesson,
    Student,
    Teacher,
    db,
)


# =========================================================
# НАСТРОЙКИ
# =========================================================

app = Flask(__name__)

instance_path = Path(app.instance_path)
instance_path.mkdir(
    parents=True,
    exist_ok=True,
)

secret_file = instance_path / "secret_key.txt"

if not secret_file.exists():
    secret_file.write_text(
        secrets.token_hex(32),
        encoding="utf-8",
    )

app.config["SECRET_KEY"] = secret_file.read_text(
    encoding="utf-8"
).strip()

app.config[
    "SQLALCHEMY_DATABASE_URI"
] = os.environ.get(
    "DIARY_DATABASE_URL",
    "sqlite:///diary.db",
)

app.config[
    "SQLALCHEMY_TRACK_MODIFICATIONS"
] = False

app.config[
    "SESSION_COOKIE_HTTPONLY"
] = True

app.config[
    "SESSION_COOKIE_SAMESITE"
] = "Lax"

app.config[
    "SESSION_COOKIE_SECURE"
] = (
    os.environ.get(
        "FORCE_SECURE_COOKIES"
    )
    == "1"
)

db.init_app(app)


# =========================================================
# КОНСТАНТЫ
# =========================================================

SUBJECT_TOPICS = {
    "Математика": [
        (
            "Квадратные уравнения",
            "Решить задания №245–248",
        ),
        (
            "Теорема Виета",
            "Решить задание №250",
        ),
        (
            "Системы уравнений",
            "Решить задание №260",
        ),
        (
            "Контрольная работа",
            "Повторить формулы",
        ),
    ],

    "Русский язык": [
        (
            "Причастие",
            "Выполнить упражнение 210",
        ),
        (
            "Деепричастный оборот",
            "Выполнить упражнение 215",
        ),
        (
            "Сложноподчинённые предложения",
            "Упражнение 220",
        ),
        (
            "Контрольный диктант",
            "Повторить орфограммы",
        ),
    ],

    "Литература": [
        (
            "А. С. Пушкин. «Евгений Онегин»",
            "Прочитать главы 1–2",
        ),
        (
            "М. Ю. Лермонтов. «Герой нашего времени»",
            "Прочитать «Бэла»",
        ),
        (
            "Н. В. Гоголь. «Мёртвые души»",
            "Прочитать первую главу",
        ),
        (
            "Подготовка к сочинению",
            "Составить план",
        ),
    ],

    "Информатика": [
        (
            "Алгоритмы и блок-схемы",
            "Составить две блок-схемы",
        ),
        (
            "Основы Python",
            "Повторить типы данных",
        ),
        (
            "Циклы и условия",
            "Решить пять задач",
        ),
        (
            "Базы данных",
            "Повторить основные понятия",
        ),
    ],

    "Физика": [
        (
            "Законы Ньютона",
            "Повторить формулы",
        ),
        (
            "Импульс тела",
            "Решить задачи 1–4",
        ),
        (
            "Закон сохранения энергии",
            "Подготовить конспект",
        ),
        (
            "Лабораторная работа",
            "Оформить отчёт",
        ),
    ],

    "История": [
        (
            "Смутное время",
            "Подготовить пересказ",
        ),
        (
            "Реформы Петра I",
            "Составить таблицу",
        ),
        (
            "Отечественная война 1812 года",
            "Подготовить конспект",
        ),
        (
            "Великая Отечественная война",
            "Подготовить сообщение",
        ),
    ],
}


CLASS_NAMES = [
    "9-А",
    "9-Б",
    "9-В",
]

ALLOWED_GRADES = {
    "",
    "2",
    "3",
    "4",
    "5",
    "Н",
}

NUMERIC_GRADES = {
    "2",
    "3",
    "4",
    "5",
}

LOW_AVERAGE_THRESHOLD = 3.0

PASSWORD_RESET_CODE = os.environ.get(
    "PASSWORD_RESET_CODE",
    "DIARY-2026",
)


MALE_FIRST_NAMES = [
    "Даниил",
    "Максим",
    "Артём",
    "Кирилл",
    "Андрей",
    "Никита",
    "Роман",
    "Илья",
    "Михаил",
    "Егор",
]

FEMALE_FIRST_NAMES = [
    "Полина",
    "Алиса",
    "Екатерина",
    "София",
    "Мария",
    "Анна",
    "Виктория",
    "Дарья",
    "Елизавета",
    "Анастасия",
]

SURNAMES = [
    "Иванов",
    "Петров",
    "Сидоров",
    "Кузнецов",
    "Смирнов",
    "Попов",
    "Соколов",
    "Лебедев",
    "Козлов",
    "Новиков",
]


# =========================================================
# ДАТЫ
# =========================================================

def parse_date(value):
    value = (value or "").strip()

    for date_format in (
        "%d.%m.%Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(
                value,
                date_format,
            ).date()

        except ValueError:
            pass

    raise ValueError(
        f"Некорректная дата: {value}"
    )


def sorted_lessons(lessons):
    return sorted(
        lessons,
        key=lambda lesson: (
            parse_date(lesson.date),
            lesson.lesson_number,
            lesson.id,
        ),
    )


@property
def lesson_date_input(self):
    return parse_date(
        self.date
    ).isoformat()


Lesson.date_input = lesson_date_input


# =========================================================
# CSRF
# =========================================================

def get_edit_token():
    if "edit_token" not in session:
        session[
            "edit_token"
        ] = secrets.token_hex(32)

    return session["edit_token"]


def check_edit_token():
    sent_token = request.form.get(
        "csrf_token",
        "",
    )

    expected_token = session.get(
        "edit_token",
        "",
    )

    if (
        not sent_token
        or not expected_token
        or not secrets.compare_digest(
            sent_token,
            expected_token,
        )
    ):
        abort(
            400,
            description=(
                "Форма устарела. "
                "Обновите страницу."
            ),
        )


# =========================================================
# АВТОРИЗАЦИЯ И РОЛИ
# =========================================================

def login_required(function):
    @wraps(function)
    def wrapper(
        *args,
        **kwargs,
    ):
        teacher_id = session.get(
            "teacher_id"
        )

        if not isinstance(
            teacher_id,
            int,
        ):
            flash(
                "Войдите в аккаунт."
            )

            return redirect(
                url_for("login")
            )

        teacher = db.session.get(
            Teacher,
            teacher_id,
        )

        if teacher is None:
            session.clear()

            flash(
                "Войдите в аккаунт."
            )

            return redirect(
                url_for("login")
            )

        g.teacher = teacher

        session[
            "teacher_name"
        ] = teacher.full_name
        session["account_role"] = teacher.role

        if (
            teacher.role == "student"
            and request.endpoint not in {
                "index",
                "student_portal",
                "profile",
                "change_password",
            }
        ):
            abort(403)

        return function(
            *args,
            **kwargs,
        )

    return wrapper


def admin_required(function):
    @wraps(function)
    @login_required
    def wrapper(
        *args,
        **kwargs,
    ):
        if g.teacher.role != "admin":
            abort(
                403,
                description=(
                    "Действие доступно "
                    "только администратору."
                ),
            )

        return function(
            *args,
            **kwargs,
        )

    return wrapper


def homeroom_class():
    teacher = g.teacher

    if teacher.role != "homeroom":
        abort(
            403,
            description=(
                "Действие доступно только "
                "классному руководителю."
            ),
        )

    if teacher.class_id is None:
        abort(
            403,
            description=(
                "За преподавателем "
                "не закреплён класс."
            ),
        )

    return db.get_or_404(
        Classroom,
        teacher.class_id,
    )


def selected_class():
    teacher = g.teacher

    if teacher.role == "homeroom":
        return homeroom_class()

    if teacher.role != "subject":
        abort(403)

    class_id = request.args.get(
        "class_id",
        type=int,
    )

    classroom = None

    if class_id is not None:
        classroom = db.session.get(
            Classroom,
            class_id,
        )

    if classroom is None:
        saved_class_id = session.get(
            "selected_class_id"
        )

        if isinstance(
            saved_class_id,
            int,
        ):
            classroom = db.session.get(
                Classroom,
                saved_class_id,
            )

    if classroom is None:
        classroom = (
            Classroom.query
            .order_by(
                Classroom.name
            )
            .first()
        )

    if classroom is None:
        abort(
            503,
            description=(
                "В системе нет классов."
            ),
        )

    session[
        "selected_class_id"
    ] = classroom.id

    return classroom


def journal_redirect(class_id):
    session[
        "selected_class_id"
    ] = class_id

    return redirect(
        url_for(
            "index",
            class_id=class_id,
        )
    )


# =========================================================
# СТАТИСТИКА
# =========================================================

def compute_class_stats(
    students,
    grades,
    lessons,
):
    lesson_ids = {
        lesson.id
        for lesson in lessons
    }

    student_values = defaultdict(
        list
    )

    student_absences = defaultdict(
        int
    )

    for grade in grades:
        if grade.lesson_id not in lesson_ids:
            continue

        if grade.value in NUMERIC_GRADES:
            student_values[
                grade.student_id
            ].append(
                int(grade.value)
            )

        if grade.value == "Н":
            student_absences[
                grade.student_id
            ] += 1

    avg_by_student = {}

    for student in students:
        values = student_values[
            student.id
        ]

        avg_by_student[
            student.id
        ] = (
            round(
                sum(values)
                / len(values),
                2,
            )
            if values
            else None
        )

    all_values = [
        value
        for values
        in student_values.values()
        for value in values
    ]

    class_average = (
        round(
            sum(all_values)
            / len(all_values),
            2,
        )
        if all_values
        else None
    )

    low_avg_students = [
        student
        for student in students
        if (
            avg_by_student.get(
                student.id
            )
            is not None
            and avg_by_student[
                student.id
            ]
            < LOW_AVERAGE_THRESHOLD
        )
    ]

    top_absentees = sorted(
        [
            (
                student,
                student_absences[
                    student.id
                ],
            )
            for student in students
            if student_absences[
                student.id
            ] > 0
        ],
        key=lambda item: item[1],
        reverse=True,
    )[:5]

    return {
        "class_average":
            class_average,

        "low_avg_students":
            low_avg_students,

        "top_absentees":
            top_absentees,

        "avg_by_student":
            avg_by_student,
    }


# =========================================================
# ТЕСТОВЫЕ ДАННЫЕ
# =========================================================

def random_phone(rng):
    return (
        f"+7 9{rng.randint(10, 99)} "
        f"{rng.randint(100, 999)}-"
        f"{rng.randint(10, 99)}-"
        f"{rng.randint(10, 99)}"
    )


def random_birth_date(rng):
    today = datetime.now().date()

    days = rng.randint(
        14 * 365,
        16 * 365,
    )

    birth = today - timedelta(
        days=days
    )

    return birth.strftime(
        "%d.%m.%Y"
    )


def create_demo_students(
    classroom,
    variant,
):
    rng = random.Random(
        1000
        + variant
        + classroom.id
    )

    used_names = set()

    while len(used_names) < 8:
        is_male = (
            rng.random()
            < 0.5
        )

        if is_male:
            first_name = rng.choice(
                MALE_FIRST_NAMES
            )

            surname = rng.choice(
                SURNAMES
            )

        else:
            first_name = rng.choice(
                FEMALE_FIRST_NAMES
            )

            surname = (
                rng.choice(
                    SURNAMES
                )
                + "а"
            )

        full_name = (
            f"{surname} "
            f"{first_name}"
        )

        if full_name in used_names:
            continue

        used_names.add(
            full_name
        )

        db.session.add(
            Student(
                full_name=full_name,

                birth_date=(
                    random_birth_date(
                        rng
                    )
                ),

                phone=(
                    random_phone(
                        rng
                    )
                ),

                parent_info=(
                    "Родитель: "
                    + random_phone(
                        rng
                    )
                ),

                class_id=(
                    classroom.id
                ),
            )
        )


def create_demo_lessons(
    classroom,
    variant,
):
    subjects = list(
        SUBJECT_TOPICS.keys()
    )

    start = (
        datetime.now().date()
        - timedelta(days=14)
    )

    counter = 0

    for day_offset in range(14):
        current_date = (
            start
            + timedelta(
                days=day_offset
            )
        )

        if current_date.weekday() >= 5:
            continue

        for lesson_number in range(
            1,
            4,
        ):
            subject = subjects[
                (
                    counter
                    + variant
                )
                % len(subjects)
            ]

            topics = (
                SUBJECT_TOPICS[
                    subject
                ]
            )

            topic, homework = (
                topics[
                    counter
                    % len(topics)
                ]
            )

            db.session.add(
                Lesson(
                    date=(
                        current_date
                        .strftime(
                            "%d.%m.%Y"
                        )
                    ),

                    lesson_number=(
                        lesson_number
                    ),

                    subject=subject,

                    topic=topic,

                    homework=homework,

                    class_id=(
                        classroom.id
                    ),
                )
            )

            counter += 1


def create_demo_grades(
    classroom,
    variant,
):
    db.session.flush()

    students = (
        Student.query
        .filter_by(
            class_id=classroom.id
        )
        .all()
    )

    lessons = (
        Lesson.query
        .filter_by(
            class_id=classroom.id
        )
        .all()
    )

    rng = random.Random(
        7000
        + variant
        + classroom.id
    )

    for student in students:
        for lesson in lessons:
            if rng.random() > 0.65:
                continue

            value = rng.choices(
                [
                    "5",
                    "4",
                    "3",
                    "2",
                    "Н",
                ],
                weights=[
                    35,
                    35,
                    18,
                    5,
                    7,
                ],
                k=1,
            )[0]

            db.session.add(
                Grade(
                    value=value,

                    comment="",

                    student_id=(
                        student.id
                    ),

                    lesson_id=(
                        lesson.id
                    ),
                )
            )


# =========================================================
# ИНИЦИАЛИЗАЦИЯ БАЗЫ + АДМИНИСТРАТОР
# =========================================================

def initialize_database():
    db.create_all()

    # Обновляем существующую SQLite-базу без потери данных.
    teacher_columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("teacher")
    }
    if "student_id" not in teacher_columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE teacher ADD COLUMN student_id "
                "INTEGER REFERENCES student(id) ON DELETE SET NULL"
            )
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_teacher_student_id ON teacher(student_id)"
            )

    # Создание классов.
    for variant, name in enumerate(
        CLASS_NAMES
    ):
        classroom = (
            Classroom.query
            .filter_by(
                name=name
            )
            .first()
        )

        if classroom is None:
            classroom = Classroom(
                name=name,
                initialized=False,
            )

            db.session.add(
                classroom
            )

            db.session.flush()

        has_students = (
            Student.query
            .filter_by(
                class_id=classroom.id
            )
            .first()
        )

        if has_students is None:
            create_demo_students(
                classroom,
                variant,
            )

        has_lessons = (
            Lesson.query
            .filter_by(
                class_id=classroom.id
            )
            .first()
        )

        if has_lessons is None:
            create_demo_lessons(
                classroom,
                variant,
            )

        db.session.flush()

        has_grades = (
            Grade.query
            .join(Student)
            .filter(
                Student.class_id
                == classroom.id
            )
            .first()
        )

        if has_grades is None:
            create_demo_grades(
                classroom,
                variant,
            )

        classroom.initialized = True

    # -----------------------------------------------------
    # АВТОМАТИЧЕСКИЙ СУПЕРПОЛЬЗОВАТЕЛЬ
    # -----------------------------------------------------

    admin = (
        Teacher.query
        .filter_by(
            username="admin"
        )
        .first()
    )

    if admin is None:
        admin_password = (
            os.environ.get(
                "ADMIN_PASSWORD",
                "Admin123!",
            )
        )

        admin = Teacher(
            username="admin",

            password=(
                generate_password_hash(
                    admin_password
                )
            ),

            full_name=(
                "Администратор системы"
            ),

            subject=(
                "Администрирование"
            ),

            role="admin",

            class_id=None,
        )

        db.session.add(
            admin
        )

        print(
            "=================================="
        )

        print(
            "Создан администратор"
        )

        print(
            "Логин: admin"
        )

        print(
            f"Пароль: {admin_password}"
        )

        print(
            "=================================="
        )

    db.session.commit()


# =========================================================
# РЕГИСТРАЦИЯ
# =========================================================

@app.route(
    "/register",
    methods=[
        "GET",
        "POST",
    ],
)
def register():
    classes = (
        Classroom.query
        .order_by(
            Classroom.name
        )
        .all()
    )

    if request.method == "POST":
        check_edit_token()

        username = (
            request.form.get(
                "username",
                "",
            )
            .strip()
        )

        password = (
            request.form.get(
                "password",
                "",
            )
        )

        full_name = (
            request.form.get(
                "full_name",
                "",
            )
            .strip()
        )

        role = (
            request.form.get(
                "role",
                "subject",
            )
        )

        subject = (
            request.form.get(
                "subject",
                "",
            )
            .strip()
        )

        if (
            not username
            or not password
            or not full_name
        ):
            flash(
                "Заполните обязательные поля."
            )

            return redirect(
                url_for("register")
            )

        if len(username) > 50:
            flash(
                "Логин слишком длинный."
            )

            return redirect(
                url_for("register")
            )

        if len(full_name) > 100:
            flash(
                "ФИО слишком длинное."
            )

            return redirect(
                url_for("register")
            )

        if not (
            8
            <= len(password)
            <= 256
        ):
            flash(
                "Пароль должен содержать "
                "от 8 до 256 символов."
            )

            return redirect(
                url_for("register")
            )

        if role not in {
            "subject",
            "homeroom",
            "student",
        }:
            abort(400)

        class_id = None
        student_id = None

        if role == "student":
            class_id = request.form.get("class_id", type=int)
            birth_date_input = request.form.get("birth_date", "").strip()
            student = None
            try:
                supplied_birth_date = parse_date(birth_date_input)
                candidates = Student.query.filter_by(
                    class_id=class_id,
                    full_name=full_name,
                ).all()
                for candidate in candidates:
                    try:
                        candidate_birth_date = parse_date(candidate.birth_date)
                    except ValueError:
                        continue
                    if candidate_birth_date == supplied_birth_date:
                        student = candidate
                        break
            except (TypeError, ValueError):
                student = None

            if student is None:
                flash("Не удалось подтвердить ученика. Проверьте ФИО, класс и дату рождения.")
                return redirect(url_for("register"))

            if Teacher.query.filter_by(student_id=student.id).first() is not None:
                flash("Для этого ученика аккаунт уже создан. Обратитесь к классному руководителю.")
                return redirect(url_for("register"))

            student_id = student.id
            class_id = student.class_id
            subject = ""

        elif role == "subject":
            if (
                subject
                not in SUBJECT_TOPICS
            ):
                flash(
                    "Выберите предмет."
                )

                return redirect(
                    url_for("register")
                )

        else:
            class_id = (
                request.form.get(
                    "class_id",
                    type=int,
                )
            )

            classroom = (
                db.session.get(
                    Classroom,
                    class_id,
                )
            )

            if classroom is None:
                flash(
                    "Выберите класс."
                )

                return redirect(
                    url_for("register")
                )

            subject = (
                "Классное руководство"
            )

        teacher = Teacher(
            username=username,

            password=(
                generate_password_hash(
                    password
                )
            ),

            full_name=full_name,

            subject=subject,

            role=role,

            class_id=class_id,

            student_id=student_id,
        )

        try:
            db.session.add(
                teacher
            )

            db.session.commit()

        except IntegrityError:
            db.session.rollback()

            flash(
                "Этот логин уже занят."
            )

            return redirect(
                url_for("register")
            )

        flash(
            "Регистрация завершена."
        )

        return redirect(
            url_for("login")
        )

    return render_template(
        "register.html",

        classes=classes,

        subject_list=list(
            SUBJECT_TOPICS.keys()
        ),

        edit_token=(
            get_edit_token()
        ),
    )


# =========================================================
# ВХОД
# =========================================================

@app.route(
    "/login",
    methods=[
        "GET",
        "POST",
    ],
)
def login():
    if request.method == "POST":
        username = (
            request.form.get(
                "username",
                "",
            )
            .strip()
        )

        password = (
            request.form.get(
                "password",
                "",
            )
        )

        teacher = (
            Teacher.query
            .filter_by(
                username=username
            )
            .first()
        )

        if (
            teacher is not None
            and len(password) <= 256
            and check_password_hash(
                teacher.password,
                password,
            )
        ):
            session.clear()

            session[
                "teacher_id"
            ] = teacher.id

            session[
                "teacher_name"
            ] = teacher.full_name
            session["account_role"] = teacher.role

            if teacher.role == "admin":
                return redirect(
                    url_for(
                        "admin_panel"
                    )
                )

            if teacher.role == "student":
                return redirect(url_for("student_portal"))

            return redirect(
                url_for("index")
            )

        flash(
            "Неверный логин или пароль."
        )

    return render_template(
        "login.html"
    )


@app.route("/logout")
def logout():
    session.clear()

    return redirect(
        url_for("login")
    )


# =========================================================
# ВОССТАНОВЛЕНИЕ ПАРОЛЯ
# =========================================================

@app.route(
    "/forgot_password",
    methods=[
        "GET",
        "POST",
    ],
)
def forgot_password():
    if request.method == "POST":
        check_edit_token()

        username = (
            request.form.get(
                "username",
                "",
            )
            .strip()
        )

        reset_code = (
            request.form.get(
                "reset_code",
                "",
            )
        )

        new_password = (
            request.form.get(
                "new_password",
                "",
            )
        )

        confirm_password = (
            request.form.get(
                "confirm_password",
                "",
            )
        )

        teacher = (
            Teacher.query
            .filter_by(
                username=username
            )
            .first()
        )

        if teacher is None:
            flash(
                "Пользователь не найден."
            )

            return redirect(
                url_for(
                    "forgot_password"
                )
            )

        if not secrets.compare_digest(
            reset_code,
            PASSWORD_RESET_CODE,
        ):
            flash(
                "Неверный код восстановления."
            )

            return redirect(
                url_for(
                    "forgot_password"
                )
            )

        if not (
            8
            <= len(new_password)
            <= 256
        ):
            flash(
                "Пароль должен содержать "
                "от 8 до 256 символов."
            )

            return redirect(
                url_for(
                    "forgot_password"
                )
            )

        if (
            new_password
            != confirm_password
        ):
            flash(
                "Пароли не совпадают."
            )

            return redirect(
                url_for(
                    "forgot_password"
                )
            )

        teacher.password = (
            generate_password_hash(
                new_password
            )
        )

        db.session.commit()

        flash(
            "Пароль восстановлен."
        )

        return redirect(
            url_for("login")
        )

    return render_template(
        "forgot_password.html",

        edit_token=(
            get_edit_token()
        ),
    )


# =========================================================
# ГЛАВНАЯ
# =========================================================

@app.route("/")
@login_required
def index():
    teacher = g.teacher

    if teacher.role == "student":
        return redirect(url_for("student_portal"))

    if teacher.role == "admin":
        return redirect(
            url_for(
                "admin_panel"
            )
        )

    classroom = selected_class()

    students = (
        Student.query
        .filter_by(
            class_id=classroom.id
        )
        .order_by(
            Student.full_name
        )
        .all()
    )

    lesson_query = (
        Lesson.query
        .filter_by(
            class_id=classroom.id
        )
    )

    if teacher.role == "subject":
        lesson_query = (
            lesson_query
            .filter_by(
                subject=teacher.subject
            )
        )

    lessons = sorted_lessons(
        lesson_query.all()
    )

    lesson_ids = [
        lesson.id
        for lesson in lessons
    ]

    student_ids = [
        student.id
        for student in students
    ]

    if (
        lesson_ids
        and student_ids
    ):
        grades = (
            Grade.query
            .filter(
                Grade.lesson_id.in_(
                    lesson_ids
                ),
                Grade.student_id.in_(
                    student_ids
                ),
            )
            .all()
        )

    else:
        grades = []

    # -----------------------------------------------------
    # КЛАССНЫЙ РУКОВОДИТЕЛЬ
    # -----------------------------------------------------

    if teacher.role == "homeroom":
        schedule_by_date = defaultdict(
            list
        )

        for lesson in lessons:
            schedule_by_date[
                lesson.date
            ].append(
                lesson
            )

        lesson_subject_map = {
            lesson.id:
                lesson.subject
            for lesson in lessons
        }

        per_subject = defaultdict(
            list
        )

        per_student = defaultdict(
            list
        )

        for grade in grades:
            if (
                grade.value
                not in NUMERIC_GRADES
            ):
                continue

            value = int(
                grade.value
            )

            subject = (
                lesson_subject_map[
                    grade.lesson_id
                ]
            )

            per_subject[
                (
                    grade.student_id,
                    subject,
                )
            ].append(
                value
            )

            per_student[
                grade.student_id
            ].append(
                value
            )

        avg_matrix = {
            key: round(
                sum(values)
                / len(values),
                2,
            )
            for key, values
            in per_subject.items()
        }

        overall_avg = {
            student_id: round(
                sum(values)
                / len(values),
                2,
            )
            for student_id, values
            in per_student.items()
        }

        stats = compute_class_stats(
            students,
            grades,
            lessons,
        )

        return render_template(
            "class_dashboard.html",

            teacher=teacher,

            classroom=classroom,

            students=students,

            schedule_groups=list(
                schedule_by_date.items()
            ),

            subjects=list(
                SUBJECT_TOPICS.keys()
            ),

            avg_matrix=avg_matrix,

            overall_avg=overall_avg,

            stats=stats,

            edit_token=(
                get_edit_token()
            ),
        )

    # -----------------------------------------------------
    # ПРЕДМЕТНИК
    # -----------------------------------------------------

    search_query = (
        request.args.get(
            "q",
            "",
        )
        .strip()
        .lower()
    )

    if search_query:
        students = [
            student
            for student in students
            if (
                search_query
                in student
                .full_name
                .lower()
            )
        ]

    grade_map = {
        (
            grade.student_id,
            grade.lesson_id,
        ): grade
        for grade in grades
    }

    values_by_student = defaultdict(
        list
    )

    for grade in grades:
        if (
            grade.value
            in NUMERIC_GRADES
        ):
            values_by_student[
                grade.student_id
            ].append(
                int(grade.value)
            )

    avg_grades = {}

    for student in students:
        values = (
            values_by_student[
                student.id
            ]
        )

        avg_grades[
            student.id
        ] = (
            round(
                sum(values)
                / len(values),
                2,
            )
            if values
            else "—"
        )

    sort_by = request.args.get(
        "sort",
        "name",
    )

    if sort_by == "avg":
        students = sorted(
            students,
            key=lambda student: (
                avg_grades[
                    student.id
                ]
                if isinstance(
                    avg_grades[
                        student.id
                    ],
                    (int, float),
                )
                else -1
            ),
            reverse=True,
        )

    return render_template(
        "index.html",

        teacher=teacher,

        classroom=classroom,

        classes=(
            Classroom.query
            .order_by(
                Classroom.name
            )
            .all()
        ),

        students=students,

        lessons=lessons,

        grade_map=grade_map,

        avg_grades=avg_grades,

        edit_token=(
            get_edit_token()
        ),

        search_query=search_query,

        sort_by=sort_by,
    )


# =========================================================
# ЛИЧНЫЙ КАБИНЕТ УЧЕНИКА
# =========================================================

@app.route("/student")
@login_required
def student_portal():
    account = g.teacher
    if account.role != "student" or account.student_id is None:
        abort(403)

    student = db.session.get(Student, account.student_id)
    if student is None:
        abort(403)

    lessons = sorted_lessons(
        Lesson.query.filter_by(class_id=student.class_id).all()
    )
    grades = Grade.query.join(Lesson).filter(
        Grade.student_id == student.id,
        Lesson.class_id == student.class_id,
    ).all()
    grades_by_lesson = {grade.lesson_id: grade for grade in grades}

    subject_values = defaultdict(list)
    for grade in grades:
        if grade.value in NUMERIC_GRADES:
            subject_values[grade.lesson.subject].append(int(grade.value))

    subject_stats = [
        {
            "name": subject,
            "average": round(sum(values) / len(values), 2),
            "count": len(values),
        }
        for subject, values in sorted(subject_values.items())
    ]
    numeric_values = [value for values in subject_values.values() for value in values]
    overall_average = (
        round(sum(numeric_values) / len(numeric_values), 2)
        if numeric_values
        else None
    )

    homework = [lesson for lesson in lessons if (lesson.homework or "").strip()]
    homework.reverse()
    recent_lessons = list(reversed(lessons[-8:]))

    return render_template(
        "student_portal.html",
        student=student,
        lessons=recent_lessons,
        grades_by_lesson=grades_by_lesson,
        subject_stats=subject_stats,
        overall_average=overall_average,
        homework=homework[:8],
        grade_count=len([grade for grade in grades if grade.value]),
    )


# =========================================================
# УРОКИ
# =========================================================

def lesson_form(
    classroom,
    lesson=None,
):
    subjects = list(
        SUBJECT_TOPICS.keys()
    )

    form = {
        "date": (
            lesson.date_input
            if lesson
            else ""
        ),

        "lesson_number": (
            lesson.lesson_number
            if lesson
            else 1
        ),

        "subject": (
            lesson.subject
            if lesson
            else subjects[0]
        ),

        "topic": (
            lesson.topic
            if lesson
            else ""
        ),

        "homework": (
            (lesson.homework or "")
            if lesson
            else ""
        ),
    }

    if request.method == "POST":
        check_edit_token()

        form = {
            key: (
                request.form.get(
                    key,
                    "",
                )
                .strip()
            )
            for key in form
        }

        errors = []

        lesson_date = None
        number = None

        try:
            lesson_date = (
                datetime.strptime(
                    form["date"],
                    "%Y-%m-%d",
                )
                .date()
            )

        except ValueError:
            errors.append(
                "Укажите корректную дату."
            )

        try:
            number = int(
                form[
                    "lesson_number"
                ]
            )

            if not (
                1
                <= number
                <= 12
            ):
                raise ValueError

        except ValueError:
            errors.append(
                "Номер урока должен "
                "быть от 1 до 12."
            )

        if (
            form["subject"]
            not in subjects
        ):
            errors.append(
                "Выберите предмет."
            )

        if (
            not form["topic"]
            or len(
                form["topic"]
            ) > 150
        ):
            errors.append(
                "Тема должна содержать "
                "от 1 до 150 символов."
            )

        if (
            len(
                form["homework"]
            ) > 5000
        ):
            errors.append(
                "Домашнее задание — "
                "не больше 5000 символов."
            )

        if (
            lesson is not None
            and form["subject"]
            != lesson.subject
            and (
                Grade.query
                .filter_by(
                    lesson_id=lesson.id
                )
                .first()
                is not None
            )
        ):
            errors.append(
                "Нельзя изменить предмет "
                "урока с оценками."
            )

        formatted_date = (
            lesson_date.strftime(
                "%d.%m.%Y"
            )
            if lesson_date
            else None
        )

        if (
            formatted_date
            and number is not None
        ):
            conflict = (
                Lesson.query
                .filter_by(
                    class_id=classroom.id,
                    date=formatted_date,
                    lesson_number=number,
                )
            )

            if lesson is not None:
                conflict = (
                    conflict.filter(
                        Lesson.id
                        != lesson.id
                    )
                )

            if (
                conflict.first()
                is not None
            ):
                errors.append(
                    "На это время уже "
                    "создан урок."
                )

        if errors:
            for error in errors:
                flash(error)

        else:
            target = (
                lesson
                or Lesson(
                    class_id=(
                        classroom.id
                    )
                )
            )

            target.date = (
                formatted_date
            )

            target.lesson_number = (
                number
            )

            target.subject = (
                form["subject"]
            )

            target.topic = (
                form["topic"]
            )

            target.homework = (
                form["homework"]
            )

            try:
                db.session.add(
                    target
                )

                db.session.commit()

            except IntegrityError:
                db.session.rollback()

                flash(
                    "Не удалось "
                    "сохранить урок."
                )

            else:
                flash(
                    "Урок сохранён."
                )

                return journal_redirect(
                    classroom.id
                )

    return render_template(
        "add_lesson.html",

        classroom=classroom,

        lesson=lesson,

        subjects=subjects,

        form=form,

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/add_lesson",
    methods=[
        "GET",
        "POST",
    ],
)
@login_required
def add_lesson():
    return lesson_form(
        homeroom_class()
    )


@app.route(
    "/lesson/<int:lesson_id>/edit",
    methods=[
        "GET",
        "POST",
    ],
)
@login_required
def edit_lesson(
    lesson_id,
):
    classroom = homeroom_class()

    lesson = db.get_or_404(
        Lesson,
        lesson_id,
    )

    if (
        lesson.class_id
        != classroom.id
    ):
        abort(403)

    return lesson_form(
        classroom,
        lesson,
    )


@app.route(
    "/lesson/<int:lesson_id>/delete",
    methods=["POST"],
)
@login_required
def delete_lesson(
    lesson_id,
):
    classroom = homeroom_class()

    lesson = db.get_or_404(
        Lesson,
        lesson_id,
    )

    if (
        lesson.class_id
        != classroom.id
    ):
        abort(403)

    check_edit_token()

    db.session.delete(
        lesson
    )

    db.session.commit()

    flash(
        "Урок удалён."
    )

    return journal_redirect(
        classroom.id
    )


# =========================================================
# УЧЕНИКИ
# =========================================================

@app.route(
    "/add_student",
    methods=[
        "GET",
        "POST",
    ],
)
@login_required
def add_student():
    classroom = homeroom_class()

    form = {
        "name": "",
        "birth": "",
        "phone": "",
        "parent": "",
    }

    if request.method == "POST":
        check_edit_token()

        form = {
            key: (
                request.form.get(
                    key,
                    "",
                )
                .strip()
            )
            for key in form
        }

        errors = []

        if (
            not form["name"]
            or len(
                form["name"]
            ) > 100
        ):
            errors.append(
                "Введите корректное ФИО."
            )

        if (
            len(
                form["phone"]
            ) > 20
        ):
            errors.append(
                "Телефон слишком длинный."
            )

        if (
            len(
                form["parent"]
            ) > 200
        ):
            errors.append(
                "Контакты родителей "
                "слишком длинные."
            )

        birth_value = None

        if form["birth"]:
            try:
                birth_date = (
                    datetime.strptime(
                        form["birth"],
                        "%Y-%m-%d",
                    )
                    .date()
                )

                if (
                    birth_date
                    > datetime.now().date()
                ):
                    raise ValueError

                birth_value = (
                    birth_date.strftime(
                        "%d.%m.%Y"
                    )
                )

            except ValueError:
                errors.append(
                    "Некорректная дата "
                    "рождения."
                )

        if errors:
            for error in errors:
                flash(error)

        else:
            rng = random.Random()

            if birth_value is None:
                birth_value = (
                    random_birth_date(
                        rng
                    )
                )

            student = Student(
                full_name=(
                    form["name"]
                ),

                birth_date=(
                    birth_value
                ),

                phone=(
                    form["phone"]
                    or random_phone(
                        rng
                    )
                ),

                parent_info=(
                    form["parent"]
                    or (
                        "Родитель: "
                        + random_phone(
                            rng
                        )
                    )
                ),

                class_id=(
                    classroom.id
                ),
            )

            db.session.add(
                student
            )

            db.session.commit()

            flash(
                "Ученик добавлен."
            )

            return journal_redirect(
                classroom.id
            )

    return render_template(
        "add_student.html",

        classroom=classroom,

        form=form,

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/student/<int:id>/edit",
    methods=[
        "GET",
        "POST",
    ],
)
@login_required
def edit_student(id):
    classroom = homeroom_class()

    student = db.get_or_404(
        Student,
        id,
    )

    if (
        student.class_id
        != classroom.id
    ):
        abort(403)

    try:
        birth_input = (
            parse_date(
                student.birth_date
            )
            .isoformat()
        )

    except ValueError:
        birth_input = ""

    form = {
        "name":
            student.full_name,

        "birth":
            birth_input,

        "phone":
            student.phone or "",

        "parent":
            student.parent_info or "",
    }

    if request.method == "POST":
        check_edit_token()

        form = {
            key: (
                request.form.get(
                    key,
                    "",
                )
                .strip()
            )
            for key in form
        }

        errors = []

        if (
            not form["name"]
            or len(
                form["name"]
            ) > 100
        ):
            errors.append(
                "Введите корректное ФИО."
            )

        if (
            len(
                form["phone"]
            ) > 20
        ):
            errors.append(
                "Телефон слишком длинный."
            )

        if (
            len(
                form["parent"]
            ) > 200
        ):
            errors.append(
                "Контакты родителей "
                "слишком длинные."
            )

        birth_value = (
            student.birth_date
        )

        if form["birth"]:
            try:
                birth_date = (
                    datetime.strptime(
                        form["birth"],
                        "%Y-%m-%d",
                    )
                    .date()
                )

                if (
                    birth_date
                    > datetime.now().date()
                ):
                    raise ValueError

                birth_value = (
                    birth_date.strftime(
                        "%d.%m.%Y"
                    )
                )

            except ValueError:
                errors.append(
                    "Некорректная дата."
                )

        if errors:
            for error in errors:
                flash(error)

        else:
            student.full_name = (
                form["name"]
            )

            student.birth_date = (
                birth_value
            )

            if form["phone"]:
                student.phone = (
                    form["phone"]
                )

            if form["parent"]:
                student.parent_info = (
                    form["parent"]
                )

            db.session.commit()

            flash(
                "Данные ученика обновлены."
            )

            return redirect(
                url_for(
                    "student_detail",
                    id=student.id,
                )
            )

    return render_template(
        "edit_student.html",

        classroom=classroom,

        student=student,

        form=form,

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/student/<int:id>/delete",
    methods=["POST"],
)
@login_required
def delete_student(id):
    classroom = homeroom_class()

    student = db.get_or_404(
        Student,
        id,
    )

    if (
        student.class_id
        != classroom.id
    ):
        abort(403)

    check_edit_token()

    linked_account = Teacher.query.filter_by(
        student_id=student.id,
        role="student",
    ).first()
    if linked_account is not None:
        db.session.delete(linked_account)

    db.session.delete(
        student
    )

    db.session.commit()

    flash(
        "Ученик удалён."
    )

    return journal_redirect(
        classroom.id
    )


@app.route(
    "/student/<int:id>"
)
@login_required
def student_detail(id):
    student = db.get_or_404(
        Student,
        id,
    )

    if (
        g.teacher.role
        == "homeroom"
    ):
        classroom = (
            homeroom_class()
        )

        if (
            student.class_id
            != classroom.id
        ):
            abort(403)

    elif (
        g.teacher.role
        not in {
            "subject",
            "admin",
        }
    ):
        abort(403)

    session[
        "selected_class_id"
    ] = student.class_id

    return render_template(
        "student_detail.html",

        student=student,

        teacher=g.teacher,

        edit_token=(
            get_edit_token()
        ),
    )


# =========================================================
# ОЦЕНКИ
# =========================================================

@app.route(
    "/save_grade_and_comment",
    methods=["POST"],
)
@login_required
def save_grade_and_comment():
    check_edit_token()

    teacher = g.teacher

    if teacher.role != "subject":
        abort(
            403,
            description=(
                "Оценки выставляет "
                "учитель-предметник."
            ),
        )

    student_id = request.form.get(
        "student_id",
        type=int,
    )

    lesson_id = request.form.get(
        "lesson_id",
        type=int,
    )

    if (
        student_id is None
        or lesson_id is None
    ):
        abort(400)

    student = db.get_or_404(
        Student,
        student_id,
    )

    lesson = db.get_or_404(
        Lesson,
        lesson_id,
    )

    if (
        lesson.subject
        != teacher.subject
    ):
        abort(403)

    if (
        student.class_id
        != lesson.class_id
    ):
        abort(400)

    value = (
        request.form.get(
            "grade",
            "",
        )
        .strip()
        .upper()
    )

    comment = (
        request.form.get(
            "comment",
            "",
        )
        .strip()
    )

    if (
        value
        not in ALLOWED_GRADES
    ):
        flash(
            "Допустимые оценки: "
            "2, 3, 4, 5 или Н."
        )

        return journal_redirect(
            lesson.class_id
        )

    if len(comment) > 255:
        flash(
            "Комментарий — "
            "не больше 255 символов."
        )

        return journal_redirect(
            lesson.class_id
        )

    grade = (
        Grade.query
        .filter_by(
            student_id=student.id,
            lesson_id=lesson.id,
        )
        .first()
    )

    if (
        not value
        and not comment
    ):
        if grade is not None:
            db.session.delete(
                grade
            )

    elif grade is not None:
        grade.value = value
        grade.comment = comment

    else:
        db.session.add(
            Grade(
                value=value,

                comment=comment,

                student_id=(
                    student.id
                ),

                lesson_id=(
                    lesson.id
                ),
            )
        )

    db.session.commit()

    return journal_redirect(
        lesson.class_id
    )


# =========================================================
# ДОМАШНЕЕ ЗАДАНИЕ
# =========================================================

@app.route(
    "/lesson/<int:lesson_id>/homework",
    methods=[
        "GET",
        "POST",
    ],
)
@login_required
def edit_homework(
    lesson_id,
):
    teacher = g.teacher

    lesson = db.get_or_404(
        Lesson,
        lesson_id,
    )

    if (
        teacher.role
        != "subject"
        or lesson.subject
        != teacher.subject
    ):
        abort(403)

    session[
        "selected_class_id"
    ] = lesson.class_id

    homework_text = (
        lesson.homework or ""
    )

    if request.method == "POST":
        check_edit_token()

        homework_text = (
            request.form.get(
                "homework",
                "",
            )
            .strip()
        )

        if (
            len(homework_text)
            > 5000
        ):
            flash(
                "Домашнее задание — "
                "не больше 5000 символов."
            )

        else:
            lesson.homework = (
                homework_text
            )

            db.session.commit()

            flash(
                "Домашнее задание "
                "сохранено."
            )

            return journal_redirect(
                lesson.class_id
            )

    return render_template(
        "edit_homework.html",

        lesson=lesson,

        homework_text=(
            homework_text
        ),

        edit_token=(
            get_edit_token()
        ),
    )


# =========================================================
# ПОСЕЩАЕМОСТЬ
# =========================================================

@app.route("/attendance")
@login_required
def attendance():
    teacher = g.teacher

    if teacher.role == "admin":
        return redirect(
            url_for(
                "admin_panel"
            )
        )

    classroom = selected_class()

    students = (
        Student.query
        .filter_by(
            class_id=classroom.id
        )
        .order_by(
            Student.full_name
        )
        .all()
    )

    lessons = sorted_lessons(
        Lesson.query
        .filter_by(
            class_id=classroom.id
        )
        .all()
    )

    lesson_ids = [
        lesson.id
        for lesson in lessons
    ]

    student_ids = [
        student.id
        for student in students
    ]

    if (
        lesson_ids
        and student_ids
    ):
        grades = (
            Grade.query
            .filter(
                Grade.lesson_id.in_(
                    lesson_ids
                ),

                Grade.student_id.in_(
                    student_ids
                ),
            )
            .all()
        )

    else:
        grades = []

    absence_map = defaultdict(
        int
    )

    for grade in grades:
        if grade.value == "Н":
            absence_map[
                grade.student_id
            ] += 1

    total_lessons = len(
        lessons
    )

    attendance_data = []

    for student in students:
        absences = (
            absence_map[
                student.id
            ]
        )

        if total_lessons > 0:
            attendance_pct = round(
                (
                    total_lessons
                    - absences
                )
                / total_lessons
                * 100
            )

            attendance_pct = max(
                0,
                min(
                    100,
                    attendance_pct,
                ),
            )

        else:
            attendance_pct = 100

        attendance_data.append(
            {
                "student":
                    student,

                "absences":
                    absences,

                "attendance_pct":
                    attendance_pct,
            }
        )

    attendance_data.sort(
        key=lambda row: (
            row["absences"]
        ),
        reverse=True,
    )

    return render_template(
        "attendance.html",

        teacher=teacher,

        classroom=classroom,

        classes=(
            Classroom.query
            .order_by(
                Classroom.name
            )
            .all()
        ),

        attendance_data=(
            attendance_data
        ),

        total_lessons=(
            total_lessons
        ),
    )


# =========================================================
# EXCEL
# =========================================================

@app.route("/export_csv")
@login_required
def export_csv():
    teacher = g.teacher

    if teacher.role == "admin":
        abort(403)

    classroom = selected_class()

    students = (
        Student.query
        .filter_by(
            class_id=classroom.id
        )
        .order_by(
            Student.full_name
        )
        .all()
    )

    lesson_query = (
        Lesson.query
        .filter_by(
            class_id=classroom.id
        )
    )

    if teacher.role == "subject":
        lesson_query = (
            lesson_query
            .filter_by(
                subject=teacher.subject
            )
        )

    lessons = sorted_lessons(
        lesson_query.all()
    )

    student_ids = [
        student.id
        for student in students
    ]

    lesson_ids = [
        lesson.id
        for lesson in lessons
    ]

    if (
        student_ids
        and lesson_ids
    ):
        grades = (
            Grade.query
            .filter(
                Grade.student_id.in_(
                    student_ids
                ),

                Grade.lesson_id.in_(
                    lesson_ids
                ),
            )
            .all()
        )

    else:
        grades = []

    grade_map = {
        (
            grade.student_id,
            grade.lesson_id,
        ): grade
        for grade in grades
    }

    workbook = Workbook()

    sheet = workbook.active

    sheet.title = "Журнал"

    sheet.sheet_view.showGridLines = (
        False
    )

    dark_blue = "1F4E78"
    medium_blue = "4472C4"
    white = "FFFFFF"
    dark_text = "1F1F1F"

    light_blue = "D9EAF7"
    alternate = "F7FAFC"

    green = "C6E0B4"
    light_green = "E2F0D9"
    yellow = "FFF2CC"
    red = "F4CCCC"
    absent_blue = "BDD7EE"

    thin_side = Side(
        style="thin",
        color="B4C6E7",
    )

    border = Border(
        left=thin_side,
        right=thin_side,
        top=thin_side,
        bottom=thin_side,
    )

    title_fill = PatternFill(
        fill_type="solid",
        fgColor=dark_blue,
    )

    header_fill = PatternFill(
        fill_type="solid",
        fgColor=medium_blue,
    )

    average_fill = PatternFill(
        fill_type="solid",
        fgColor=light_blue,
    )

    alternate_fill = PatternFill(
        fill_type="solid",
        fgColor=alternate,
    )

    grade_5_fill = PatternFill(
        fill_type="solid",
        fgColor=green,
    )

    grade_4_fill = PatternFill(
        fill_type="solid",
        fgColor=light_green,
    )

    grade_3_fill = PatternFill(
        fill_type="solid",
        fgColor=yellow,
    )

    grade_2_fill = PatternFill(
        fill_type="solid",
        fgColor=red,
    )

    absent_fill = PatternFill(
        fill_type="solid",
        fgColor=absent_blue,
    )

    total_columns = max(
        len(lessons) + 2,
        2,
    )

    # -----------------------------------------------------
    # ЗАГОЛОВОК
    # -----------------------------------------------------

    sheet.merge_cells(
        start_row=1,
        start_column=1,
        end_row=1,
        end_column=total_columns,
    )

    title = sheet.cell(
        row=1,
        column=1,
    )

    if teacher.role == "subject":
        title.value = (
            f"Электронный журнал — "
            f"{teacher.subject} — "
            f"{classroom.name}"
        )

    else:
        title.value = (
            f"Электронный журнал — "
            f"{classroom.name}"
        )

    title.fill = title_fill

    title.font = Font(
        name="Calibri",
        size=16,
        bold=True,
        color=white,
    )

    title.alignment = Alignment(
        horizontal="center",
        vertical="center",
    )

    sheet.row_dimensions[
        1
    ].height = 34

    # -----------------------------------------------------
    # ПРЕПОДАВАТЕЛЬ
    # -----------------------------------------------------

    sheet.merge_cells(
        start_row=2,
        start_column=1,
        end_row=2,
        end_column=total_columns,
    )

    info = sheet.cell(
        row=2,
        column=1,
    )

    info.value = (
        f"Преподаватель: "
        f"{teacher.full_name}"
    )

    info.font = Font(
        italic=True,
        color="666666",
    )

    info.alignment = Alignment(
        vertical="center",
    )

    # -----------------------------------------------------
    # СВОДКА
    # -----------------------------------------------------

    sheet.merge_cells(
        start_row=3,
        start_column=1,
        end_row=3,
        end_column=total_columns,
    )

    summary = sheet.cell(
        row=3,
        column=1,
    )

    summary.value = (
        f"Класс: {classroom.name}    "
        f"Учеников: {len(students)}    "
        f"Уроков: {len(lessons)}"
    )

    summary.font = Font(
        size=10,
        color="777777",
    )

    # -----------------------------------------------------
    # ТАБЛИЦА
    # -----------------------------------------------------

    header_row = 5

    first_header = sheet.cell(
        row=header_row,
        column=1,
        value="Ученик",
    )

    first_header.fill = title_fill

    first_header.font = Font(
        bold=True,
        color=white,
    )

    first_header.alignment = Alignment(
        horizontal="center",
        vertical="center",
    )

    first_header.border = border

    for column_number, lesson in enumerate(
        lessons,
        start=2,
    ):
        cell = sheet.cell(
            row=header_row,
            column=column_number,
        )

        cell.value = (
            f"{lesson.date}\n"
            f"Урок №"
            f"{lesson.lesson_number}\n"
            f"{lesson.subject}"
        )

        cell.fill = header_fill

        cell.font = Font(
            size=10,
            bold=True,
            color=white,
        )

        cell.alignment = Alignment(
            horizontal="center",
            vertical="center",
            wrap_text=True,
        )

        cell.border = border

    average_column = (
        len(lessons) + 2
    )

    average_header = sheet.cell(
        row=header_row,
        column=average_column,
        value="Средний\nбалл",
    )

    average_header.fill = title_fill

    average_header.font = Font(
        bold=True,
        color=white,
    )

    average_header.alignment = Alignment(
        horizontal="center",
        vertical="center",
        wrap_text=True,
    )

    average_header.border = border

    sheet.row_dimensions[
        header_row
    ].height = 58

    first_student_row = (
        header_row + 1
    )

    for row_number, student in enumerate(
        students,
        start=first_student_row,
    ):
        student_cell = sheet.cell(
            row=row_number,
            column=1,
            value=student.full_name,
        )

        student_cell.font = Font(
            bold=True,
            color=dark_text,
        )

        student_cell.alignment = Alignment(
            horizontal="left",
            vertical="center",
        )

        student_cell.border = border

        if row_number % 2 == 0:
            student_cell.fill = (
                alternate_fill
            )

        numeric_values = []

        for column_number, lesson in enumerate(
            lessons,
            start=2,
        ):
            grade = grade_map.get(
                (
                    student.id,
                    lesson.id,
                )
            )

            value = (
                (grade.value or "")
                if grade
                else ""
            )

            cell = sheet.cell(
                row=row_number,
                column=column_number,
            )

            if value in NUMERIC_GRADES:
                numeric_value = int(
                    value
                )

                cell.value = (
                    numeric_value
                )

                numeric_values.append(
                    numeric_value
                )

            else:
                cell.value = value

            cell.alignment = Alignment(
                horizontal="center",
                vertical="center",
            )

            cell.border = border

            cell.font = Font(
                bold=bool(value),
            )

            if value == "5":
                cell.fill = (
                    grade_5_fill
                )

            elif value == "4":
                cell.fill = (
                    grade_4_fill
                )

            elif value == "3":
                cell.fill = (
                    grade_3_fill
                )

            elif value == "2":
                cell.fill = (
                    grade_2_fill
                )

            elif value == "Н":
                cell.fill = (
                    absent_fill
                )

            elif row_number % 2 == 0:
                cell.fill = (
                    alternate_fill
                )

            if (
                grade is not None
                and grade.comment
            ):
                cell.comment = Comment(
                    grade.comment,
                    teacher.full_name,
                )

        average_cell = sheet.cell(
            row=row_number,
            column=average_column,
        )

        if numeric_values:
            average = round(
                sum(numeric_values)
                / len(numeric_values),
                2,
            )

            average_cell.value = (
                average
            )

            average_cell.number_format = (
                "0.00"
            )

            if average < 3:
                average_cell.fill = (
                    grade_2_fill
                )

            elif average < 4:
                average_cell.fill = (
                    grade_3_fill
                )

            elif average >= 4.5:
                average_cell.fill = (
                    grade_5_fill
                )

            else:
                average_cell.fill = (
                    average_fill
                )

        else:
            average_cell.value = "—"

            average_cell.fill = (
                average_fill
            )

        average_cell.font = Font(
            bold=True,
        )

        average_cell.alignment = Alignment(
            horizontal="center",
            vertical="center",
        )

        average_cell.border = border

        sheet.row_dimensions[
            row_number
        ].height = 27

    sheet.column_dimensions[
        "A"
    ].width = 28

    for column_number in range(
        2,
        len(lessons) + 2,
    ):
        column_letter = (
            get_column_letter(
                column_number
            )
        )

        sheet.column_dimensions[
            column_letter
        ].width = 18

    average_letter = (
        get_column_letter(
            average_column
        )
    )

    sheet.column_dimensions[
        average_letter
    ].width = 16

    sheet.freeze_panes = "B6"

    if students:
        last_row = (
            first_student_row
            + len(students)
            - 1
        )

        sheet.auto_filter.ref = (
            f"A{header_row}:"
            f"{average_letter}"
            f"{last_row}"
        )

    sheet.page_setup.orientation = (
        "landscape"
    )

    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0

    sheet.sheet_properties.pageSetUpPr.fitToPage = (
        True
    )

    output = io.BytesIO()

    workbook.save(
        output
    )

    output.seek(0)

    filename = (
        f"journal_"
        f"{classroom.id}"
        f".xlsx"
    )

    response = Response(
        output.getvalue(),

        mimetype=(
            "application/"
            "vnd.openxmlformats-"
            "officedocument."
            "spreadsheetml.sheet"
        ),
    )

    response.headers[
        "Content-Disposition"
    ] = (
        "attachment; "
        f'filename="{filename}"'
    )

    response.headers[
        "Cache-Control"
    ] = "no-store"

    return response


# =========================================================
# ПРОФИЛЬ
# =========================================================

@app.route("/profile")
@login_required
def profile():
    return render_template(
        "profile.html",
        teacher=g.teacher,
    )


@app.route(
    "/change_password",
    methods=[
        "GET",
        "POST",
    ],
)
@login_required
def change_password():
    teacher = g.teacher

    if request.method == "POST":
        check_edit_token()

        old_password = (
            request.form.get(
                "old_password",
                "",
            )
        )

        new_password = (
            request.form.get(
                "new_password",
                "",
            )
        )

        confirm_password = (
            request.form.get(
                "confirm_password",
                "",
            )
        )

        if not check_password_hash(
            teacher.password,
            old_password,
        ):
            flash(
                "Текущий пароль неверен."
            )

            return redirect(
                url_for(
                    "change_password"
                )
            )

        if not (
            8
            <= len(new_password)
            <= 256
        ):
            flash(
                "Пароль должен содержать "
                "от 8 до 256 символов."
            )

            return redirect(
                url_for(
                    "change_password"
                )
            )

        if (
            new_password
            != confirm_password
        ):
            flash(
                "Пароли не совпадают."
            )

            return redirect(
                url_for(
                    "change_password"
                )
            )

        teacher.password = (
            generate_password_hash(
                new_password
            )
        )

        db.session.commit()

        flash(
            "Пароль изменён."
        )

        return redirect(
            url_for("profile")
        )

    return render_template(
        "change_password.html",

        edit_token=(
            get_edit_token()
        ),
    )


# =========================================================
# АДМИНИСТРАТОР
# =========================================================

@app.route("/admin")
@admin_required
def admin_panel():
    teachers = (
        Teacher.query
        .order_by(
            Teacher.full_name
        )
        .all()
    )

    classrooms = (
        Classroom.query
        .order_by(
            Classroom.name
        )
        .all()
    )

    return render_template(
        "admin.html",

        teachers=teachers,

        classrooms=classrooms,

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/admin/teacher/<int:teacher_id>/edit",
    methods=[
        "GET",
        "POST",
    ],
)
@admin_required
def admin_edit_teacher(
    teacher_id,
):
    teacher = db.get_or_404(
        Teacher,
        teacher_id,
    )

    classes = (
        Classroom.query
        .order_by(
            Classroom.name
        )
        .all()
    )

    if request.method == "POST":
        check_edit_token()

        full_name = (
            request.form.get(
                "full_name",
                "",
            )
            .strip()
        )

        username = (
            request.form.get(
                "username",
                "",
            )
            .strip()
        )

        role = (
            request.form.get(
                "role",
                "",
            )
            .strip()
        )

        subject = (
            request.form.get(
                "subject",
                "",
            )
            .strip()
        )

        if (
            not full_name
            or len(full_name) > 100
        ):
            flash(
                "Некорректное ФИО."
            )

            return redirect(
                request.url
            )

        if (
            not username
            or len(username) > 50
        ):
            flash(
                "Некорректный логин."
            )

            return redirect(
                request.url
            )

        if role not in {
            "admin",
            "subject",
            "homeroom",
        }:
            abort(400)

        existing = (
            Teacher.query
            .filter(
                Teacher.username
                == username,

                Teacher.id
                != teacher.id,
            )
            .first()
        )

        if existing is not None:
            flash(
                "Этот логин уже занят."
            )

            return redirect(
                request.url
            )

        class_id = None

        if role == "subject":
            if (
                subject
                not in SUBJECT_TOPICS
            ):
                flash(
                    "Выберите предмет."
                )

                return redirect(
                    request.url
                )

        elif role == "homeroom":
            class_id = (
                request.form.get(
                    "class_id",
                    type=int,
                )
            )

            classroom = (
                db.session.get(
                    Classroom,
                    class_id,
                )
            )

            if classroom is None:
                flash(
                    "Выберите класс."
                )

                return redirect(
                    request.url
                )

            subject = (
                "Классное руководство"
            )

        else:
            subject = (
                "Администрирование"
            )

        teacher.full_name = (
            full_name
        )

        teacher.username = (
            username
        )

        teacher.role = role
        teacher.subject = subject

        teacher.class_id = (
            class_id
        )

        db.session.commit()

        flash(
            "Пользователь обновлён."
        )

        return redirect(
            url_for(
                "admin_panel"
            )
        )

    return render_template(
        "admin_edit_teacher.html",

        teacher_item=teacher,

        classes=classes,

        subjects=list(
            SUBJECT_TOPICS.keys()
        ),

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/admin/teacher/<int:teacher_id>/delete",
    methods=["POST"],
)
@admin_required
def admin_delete_teacher(
    teacher_id,
):
    check_edit_token()

    teacher = db.get_or_404(
        Teacher,
        teacher_id,
    )

    if (
        teacher.id
        == g.teacher.id
    ):
        flash(
            "Нельзя удалить "
            "собственную учётную запись."
        )

        return redirect(
            url_for(
                "admin_panel"
            )
        )

    db.session.delete(
        teacher
    )

    db.session.commit()

    flash(
        "Пользователь удалён."
    )

    return redirect(
        url_for(
            "admin_panel"
        )
    )


# =========================================================
# CRUD КЛАССОВ
# =========================================================

@app.route(
    "/admin/class/add",
    methods=[
        "GET",
        "POST",
    ],
)
@admin_required
def admin_add_class():
    if request.method == "POST":
        check_edit_token()

        name = (
            request.form.get(
                "name",
                "",
            )
            .strip()
        )

        if (
            not name
            or len(name) > 30
        ):
            flash(
                "Введите корректное "
                "название класса."
            )

        elif (
            Classroom.query
            .filter_by(
                name=name
            )
            .first()
            is not None
        ):
            flash(
                "Такой класс "
                "уже существует."
            )

        else:
            classroom = Classroom(
                name=name,
                initialized=True,
            )

            db.session.add(
                classroom
            )

            db.session.commit()

            flash(
                "Класс добавлен."
            )

            return redirect(
                url_for(
                    "admin_panel"
                )
            )

    return render_template(
        "admin_class_form.html",

        classroom=None,

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/admin/class/<int:class_id>/edit",
    methods=[
        "GET",
        "POST",
    ],
)
@admin_required
def admin_edit_class(
    class_id,
):
    classroom = db.get_or_404(
        Classroom,
        class_id,
    )

    if request.method == "POST":
        check_edit_token()

        name = (
            request.form.get(
                "name",
                "",
            )
            .strip()
        )

        if (
            not name
            or len(name) > 30
        ):
            flash(
                "Некорректное "
                "название класса."
            )

        else:
            duplicate = (
                Classroom.query
                .filter(
                    Classroom.name
                    == name,

                    Classroom.id
                    != classroom.id,
                )
                .first()
            )

            if duplicate is not None:
                flash(
                    "Такой класс "
                    "уже существует."
                )

            else:
                classroom.name = (
                    name
                )

                db.session.commit()

                flash(
                    "Класс обновлён."
                )

                return redirect(
                    url_for(
                        "admin_panel"
                    )
                )

    return render_template(
        "admin_class_form.html",

        classroom=classroom,

        edit_token=(
            get_edit_token()
        ),
    )


@app.route(
    "/admin/class/<int:class_id>/delete",
    methods=["POST"],
)
@admin_required
def admin_delete_class(
    class_id,
):
    check_edit_token()

    classroom = db.get_or_404(
        Classroom,
        class_id,
    )

    has_students = (
        Student.query
        .filter_by(
            class_id=classroom.id
        )
        .first()
    )

    has_lessons = (
        Lesson.query
        .filter_by(
            class_id=classroom.id
        )
        .first()
    )

    has_teachers = (
        Teacher.query
        .filter_by(
            class_id=classroom.id
        )
        .first()
    )

    if (
        has_students is not None
        or has_lessons is not None
        or has_teachers is not None
    ):
        flash(
            "Нельзя удалить класс, "
            "пока с ним связаны "
            "ученики, уроки "
            "или преподаватели."
        )

        return redirect(
            url_for(
                "admin_panel"
            )
        )

    db.session.delete(
        classroom
    )

    db.session.commit()

    flash(
        "Класс удалён."
    )

    return redirect(
        url_for(
            "admin_panel"
        )
    )


# =========================================================
# CLI
# =========================================================

@app.cli.command(
    "init-db"
)
def init_db_command():
    initialize_database()

    print(
        "База данных готова."
    )


# =========================================================
# ЗАПУСК
# =========================================================

if __name__ == "__main__":
    with app.app_context():
        initialize_database()

    port = int(
        os.environ.get(
            "PORT",
            5000,
        )
    )

    debug_mode = (
        os.environ.get(
            "FLASK_DEBUG"
        )
        == "1"
    )

    app.run(
        host="0.0.0.0",
        port=port,
        debug=debug_mode,
        use_reloader=False,
        threaded=True,
    )