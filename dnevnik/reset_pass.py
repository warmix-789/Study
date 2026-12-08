from app import app, db, Teacher
from werkzeug.security import generate_password_hash

with app.app_context():
    username = input("Введите ваш логин: ").strip()
    new_password = input("Введите НОВЫЙ пароль: ").strip()

    teacher = Teacher.query.filter_by(username=username).first()

    if teacher:
        teacher.password = generate_password_hash(new_password)
        db.session.commit()
        print(f"\n Успешно! Пароль для '{username}' изменён на '{new_password}'.")
    else:
        print(f"\n Учитель с логином '{username}' не найден в базе.")