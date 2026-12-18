from sqlalchemy import Column, Integer, String, ForeignKey, Boolean, Text, Index
from sqlalchemy.orm import relationship
from database import Base

class Employee(Base):
    __tablename__ = "employees"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    role = Column(String, default="Сотрудник")
    position = Column(String(100), nullable=False, default="Упаковщица")
    can_edit_profile = Column(Boolean, nullable=False, default=True)
    can_request_leave = Column(Boolean, nullable=False, default=True)
    schedule = Column(String, default="Д Д Н Н В В В Д Д Н Н В В В Д Д Н Н В В В Д Д Н Н В В В Д Д")
    phone = Column(String, nullable=True)
    email = Column(String, nullable=True)
    username = Column(String, unique=True, index=True)
    password_hash = Column(String)
    
    # Заменили ставку за смену на почасовую ставку (по умолчанию 300 руб/час)
    hourly_rate = Column(Integer, default=300)

    leave_requests = relationship("LeaveRequest", back_populates="employee")
    notifications = relationship("Notification", back_populates="employee")
    preferences = relationship(
        "EmployeePreference",
        back_populates="employee",
        uselist=False,
        cascade="all, delete-orphan",
    )

class EmployeePreference(Base):
    __tablename__ = "employee_preferences"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False, unique=True)
    theme = Column(String(12), nullable=False, default="light")
    calendar_view = Column(String(12), nullable=False, default="week")
    compact_schedule = Column(Boolean, nullable=False, default=False)
    notify_shift_changes = Column(Boolean, nullable=False, default=True)
    notify_leave_updates = Column(Boolean, nullable=False, default=True)
    shift_reminders = Column(Boolean, nullable=False, default=True)
    dashboard_layout = Column(Text, nullable=False, default="[]")
    dashboard_widget_layout = Column(Text, nullable=False, default="[]")
    employee = relationship("Employee", back_populates="preferences")

class LeaveRequest(Base):
    __tablename__ = "leave_requests"
    __table_args__ = (Index("ix_leave_requests_status_day", "status", "day_index"),)
    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id"))
    day_index = Column(Integer)
    status = Column(String, default="Ожидает")
    employee = relationship("Employee", back_populates="leave_requests")

class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_employee_unread_id", "employee_id", "is_read", "id"),)
    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id"))
    message = Column(String)
    is_read = Column(Boolean, default=False)
    employee = relationship("Employee", back_populates="notifications")
