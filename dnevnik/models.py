from flask_sqlalchemy import SQLAlchemy


db = SQLAlchemy()


class Classroom(db.Model):
    __tablename__ = "classroom"

    id = db.Column(
        db.Integer,
        primary_key=True,
    )

    name = db.Column(
        db.String(30),
        unique=True,
        nullable=False,
    )

    initialized = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
    )

    students = db.relationship(
        "Student",
        back_populates="classroom",
        lazy=True,
    )

    lessons = db.relationship(
        "Lesson",
        back_populates="classroom",
        lazy=True,
    )

    teachers = db.relationship(
        "Teacher",
        back_populates="classroom",
        lazy=True,
    )


class Teacher(db.Model):
    __tablename__ = "teacher"

    id = db.Column(
        db.Integer,
        primary_key=True,
    )

    username = db.Column(
        db.String(50),
        unique=True,
        nullable=False,
    )

    password = db.Column(
        db.String(255),
        nullable=False,
    )

    full_name = db.Column(
        db.String(100),
        nullable=False,
    )

    subject = db.Column(
        db.String(100),
        nullable=False,
        default="",
    )

    # admin
    # subject
    # homeroom
    role = db.Column(
        db.String(20),
        nullable=False,
        default="subject",
    )

    class_id = db.Column(
        db.Integer,
        db.ForeignKey("classroom.id"),
        nullable=True,
    )

    student_id = db.Column(
        db.Integer,
        db.ForeignKey("student.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )

    classroom = db.relationship(
        "Classroom",
        back_populates="teachers",
    )


class Student(db.Model):
    __tablename__ = "student"

    id = db.Column(
        db.Integer,
        primary_key=True,
    )

    full_name = db.Column(
        db.String(100),
        nullable=False,
    )

    birth_date = db.Column(
        db.String(20),
        default="Не указана",
    )

    phone = db.Column(
        db.String(20),
        default="Не указан",
    )

    parent_info = db.Column(
        db.String(200),
        default="Не указано",
    )

    class_id = db.Column(
        db.Integer,
        db.ForeignKey("classroom.id"),
        nullable=False,
    )

    classroom = db.relationship(
        "Classroom",
        back_populates="students",
    )

    grades = db.relationship(
        "Grade",
        back_populates="student",
        cascade="all, delete-orphan",
        lazy=True,
    )


class Lesson(db.Model):
    __tablename__ = "lesson"

    id = db.Column(
        db.Integer,
        primary_key=True,
    )

    date = db.Column(
        db.String(20),
        nullable=False,
    )

    lesson_number = db.Column(
        db.Integer,
        nullable=False,
        default=1,
    )

    subject = db.Column(
        db.String(100),
        nullable=False,
        default="Общий",
    )

    topic = db.Column(
        db.String(150),
        nullable=False,
    )

    homework = db.Column(
        db.Text,
        default="",
    )

    class_id = db.Column(
        db.Integer,
        db.ForeignKey("classroom.id"),
        nullable=False,
    )

    classroom = db.relationship(
        "Classroom",
        back_populates="lessons",
    )

    grades = db.relationship(
        "Grade",
        back_populates="lesson",
        cascade="all, delete-orphan",
        lazy=True,
    )

    __table_args__ = (
        db.UniqueConstraint(
            "class_id",
            "date",
            "lesson_number",
            name="uq_lesson_class_date_number",
        ),
    )


class Grade(db.Model):
    __tablename__ = "grade"

    id = db.Column(
        db.Integer,
        primary_key=True,
    )

    value = db.Column(
        db.String(2),
        nullable=True,
    )

    comment = db.Column(
        db.String(255),
        default="",
    )

    student_id = db.Column(
        db.Integer,
        db.ForeignKey("student.id"),
        nullable=False,
    )

    lesson_id = db.Column(
        db.Integer,
        db.ForeignKey("lesson.id"),
        nullable=False,
    )

    student = db.relationship(
        "Student",
        back_populates="grades",
    )

    lesson = db.relationship(
        "Lesson",
        back_populates="grades",
    )

    __table_args__ = (
        db.UniqueConstraint(
            "student_id",
            "lesson_id",
            name="uq_grade_student_lesson",
        ),
    )