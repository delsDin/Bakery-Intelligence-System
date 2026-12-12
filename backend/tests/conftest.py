import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import (
    assistant_rate_limiter,
    guest_order_rate_limiter,
    login_rate_limiter,
    notification_send_rate_limiter,
    promotion_public_rate_limiter,
    tracking_rate_limiter,
)
from app.main import app
from app.models import Base
from app.seed import seed_roles_and_admin


@pytest.fixture()
def client():
    settings.ENVIRONMENT = "test"
    settings.WHATSAPP_ENABLED = False
    settings.EMAIL_ENABLED = False
    settings.SMS_ENABLED = False
    settings.MOBILE_MONEY_ENABLED = False
    settings.R2_ENABLED = False
    login_rate_limiter.reset()
    assistant_rate_limiter.reset()
    tracking_rate_limiter.reset()
    guest_order_rate_limiter.reset()
    notification_send_rate_limiter.reset()
    promotion_public_rate_limiter.reset()

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    with TestingSessionLocal() as db:
        seed_roles_and_admin(db)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    login_rate_limiter.reset()
    assistant_rate_limiter.reset()
    tracking_rate_limiter.reset()
    guest_order_rate_limiter.reset()
    promotion_public_rate_limiter.reset()
    notification_send_rate_limiter.reset()
