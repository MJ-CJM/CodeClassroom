"""Explicit operator commands; no public registration or administrator portal."""
import argparse
import getpass
import os
import re
import secrets
from datetime import timedelta

from sqlalchemy import delete, func, select

from app.auth import hash_password
from app.password_policy import MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH
from app.config import settings
from app.db import SessionLocal
from app.models import Assignment, Classroom, ClassMember, Run, SessionToken, User, utcnow
from app.routes.assignments import DEFAULT_TEMPLATE


def operator_password():
    password = os.environ.get("INITIAL_PASSWORD")
    if not password:
        password = getpass.getpass(f"一次性初始密码（{MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} 字符）: ")
        if password != getpass.getpass("再次输入: "):
            raise SystemExit("两次密码不同")
    return hash_password(password)


def main():
    parser = argparse.ArgumentParser(description="CodeClassroom 运维命令")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-teacher")
    create.add_argument("username")
    create.add_argument("--name", required=True)
    reset = commands.add_parser("reset-password")
    reset.add_argument("username")
    disable = commands.add_parser("disable-user")
    disable.add_argument("username")
    commands.add_parser("demo")
    commands.add_parser("cleanup-runs")
    args = parser.parse_args()
    with SessionLocal() as db:
        if args.command == "create-teacher":
            if not re.fullmatch(r"[A-Za-z0-9_.-]{2,80}", args.username) or not args.name.strip():
                raise SystemExit("账号格式或姓名无效")
            if db.scalar(select(User).where(func.lower(User.username) == args.username.lower())):
                raise SystemExit("账号已经存在，未更改")
            db.add(User(username=args.username, name=args.name.strip()[:100], role="teacher", password_hash=operator_password(), must_change_password=True))
            db.commit()
            print("教师账号已创建，首次登录必须改密。")
        elif args.command in {"reset-password", "disable-user"}:
            user = db.scalar(select(User).where(func.lower(User.username) == args.username.lower()).with_for_update())
            if not user:
                raise SystemExit("账号不存在")
            if args.command == "reset-password":
                user.password_hash = operator_password()
                user.must_change_password = True
            else:
                user.active = False
            db.execute(delete(SessionToken).where(SessionToken.user_id == user.id))
            db.commit()
            print("账号已更新，旧会话已撤销。")
        elif args.command == "cleanup-runs":
            result = db.execute(delete(Run).where(Run.submission_id.is_(None), Run.status.in_(["finished", "platform_error"]), Run.created_at < utcnow() - timedelta(days=30), Run.result_json["quarantined"].as_boolean().is_not(True)))
            db.execute(delete(SessionToken).where(SessionToken.expires_at < utcnow()))
            db.commit()
            print(f"清理 {result.rowcount} 条超过 30 天的普通运行记录；正式提交未删除。")
        elif args.command == "demo":
            if settings.environment != "development":
                raise SystemExit("demo 只允许在 development 环境运行")
            if db.scalar(select(User).where(User.username.in_(["teacher_demo", "student_demo", "student_two"]))):
                raise SystemExit("演示账号已经存在，未覆盖；需要改密请用 reset-password")
            password = os.environ.get("DEMO_PASSWORD") or secrets.token_urlsafe(16)
            encoded = hash_password(password)
            teacher = User(username="teacher_demo", name="演示教师", role="teacher", password_hash=encoded, must_change_password=True)
            students = [User(username="student_demo", name="演示学生", role="student", password_hash=encoded, must_change_password=True), User(username="student_two", name="第二位学生", role="student", password_hash=encoded, must_change_password=True)]
            db.add_all([teacher, *students])
            db.flush()
            classroom = Classroom(name="Java 入门 · 演示班", teacher_id=teacher.id)
            db.add(classroom)
            db.flush()
            db.add_all([ClassMember(class_id=classroom.id, student_id=x.id) for x in students])
            db.add(Assignment(class_id=classroom.id, title="第一次练习：Hello, Java!", description="修改 Main.java，让程序输出 Hello, Java!。先保存并提交，再由老师查看代码和反馈。执行服务未配置时仍可保存和提交。", template_json=DEFAULT_TEMPLATE, tests_json=[{"id": "hello", "name": "公开样例", "stdin": "", "expected_output": "Hello, Java!\n", "hidden": False}], published_at=utcnow()))
            db.commit()
            print("演示账号：teacher_demo / student_demo / student_two；首次登录均须改密。")
            if not os.environ.get("DEMO_PASSWORD"):
                print("本次生成的一次性密码：" + password)
            else:
                print("一次性密码使用调用者提供的 DEMO_PASSWORD。")


if __name__ == "__main__":
    main()
