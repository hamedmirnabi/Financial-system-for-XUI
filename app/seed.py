from __future__ import annotations

from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import get_settings
from app.models import AdminUser, GroupRule, Plan


def seed_initial_data(db: Session) -> None:
    """Create default admin user, example group rules, and starter plans if DB is fresh."""
    settings = get_settings()

    # 1. Default admin user
    if db.query(AdminUser).count() == 0:
        db.add(
            AdminUser(
                username=settings.admin_username,
                password_hash=hash_password(settings.admin_password),
                role="admin",
                allowed_group=None,
                can_create_clients=True,
                can_renew_clients=True,
                can_change_plan=True,
                can_delete_transactions=True,
                is_active=True,
            )
        )

    # 2. Example group rules (editable/deletable from UI)
    if db.query(GroupRule).count() == 0:
        default_groups = [
            GroupRule(name="Storyo", match_type="prefix", pattern="Storyo", priority=10, is_free=False, notes="گروه نماینده Storyo"),
            GroupRule(name="Lucifer", match_type="prefix", pattern="Lucifer", priority=20, is_free=False, notes="گروه نماینده Lucifer"),
            GroupRule(name="AI", match_type="prefix", pattern="AI", priority=30, is_free=False, notes="گروه AI"),
            GroupRule(name="Free", match_type="prefix", pattern="Free", priority=5, is_free=True, notes="کاربران رایگان / تست (بدون ثبت درآمد)"),
        ]
        db.add_all(default_groups)
        db.flush()

    # 3. Starter fixed plans (editable/deletable from UI)
    if db.query(Plan).count() == 0:
        currency = settings.default_currency
        default_plans = [
            Plan(
                name="۱ ماهه — ۳۰ گیگ",
                duration_days=30,
                traffic_gb=30,
                price=120000,
                currency=currency,
                reset_traffic_on_renew=True,
                tolerance_days=2,
                tolerance_gb=1.0,
            ),
            Plan(
                name="۱ ماهه — ۵۰ گیگ",
                duration_days=30,
                traffic_gb=50,
                price=180000,
                currency=currency,
                reset_traffic_on_renew=True,
                tolerance_days=2,
                tolerance_gb=1.0,
            ),
            Plan(
                name="۱ ماهه — ۱۰۰ گیگ",
                duration_days=30,
                traffic_gb=100,
                price=290000,
                currency=currency,
                reset_traffic_on_renew=True,
                tolerance_days=2,
                tolerance_gb=2.0,
            ),
            Plan(
                name="۳ ماهه — ۱۵۰ گیگ",
                duration_days=90,
                traffic_gb=150,
                price=490000,
                currency=currency,
                reset_traffic_on_renew=True,
                tolerance_days=3,
                tolerance_gb=2.0,
            ),
            Plan(
                name="۱ ماهه — نامحدود",
                duration_days=30,
                traffic_gb=0,
                price=350000,
                currency=currency,
                reset_traffic_on_renew=True,
                tolerance_days=2,
                tolerance_gb=0.0,
            ),
        ]
        db.add_all(default_plans)

    db.commit()
