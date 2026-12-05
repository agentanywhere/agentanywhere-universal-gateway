"""Pytest configuration and fixtures."""
# The admin API refuses the placeholder SECRET_KEY shipped in env.example,
# because that value is public in this repository and accepting it would
# authenticate anyone. Tests therefore need a real key, set before app.config
# is imported so get_settings() caches the right value.
import os

os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-a-placeholder-32b")
os.environ.setdefault("STARTUP_BANNER", "false")
# Admin calls in the tests authenticate with SECRET_KEY, which the gateway
# accepts only while ADMIN_TOKEN is empty. The getting-started tutorial writes
# an ADMIN_TOKEN into .env, and .env is read here too; an empty value in the
# process environment takes precedence over the file, so a developer's .env
# does not turn every admin test into a 401. Tests that need a token set it
# on the settings object themselves.
os.environ.setdefault("ADMIN_TOKEN", "")
os.environ.setdefault("ADMIN_ACCEPT_SECRET_KEY", "false")

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from app.database import Base, get_db
# Import all models to ensure they're registered with Base
from app.db_models import (
    APIKeyModel,
    RouteModel,
    RequestLogModel,
    SettingsProfileModel,
    TenantModel,
    TenantAPIKeyModel,
    TenantUsageModel,
    OpenAPIRegistrationModel,
    AgentRegistryModel,  # noqa: F401
)
from app.config import get_settings
from fastapi.testclient import TestClient
from app.main import app

settings = get_settings()


def pytest_collection_modifyitems(config, items):
    """Performance tests start real processes and take a while: run them only on request."""
    if "performance" in (config.getoption("-m") or ""):
        return
    skip = pytest.mark.skip(reason="performance test: run with `pytest -m performance`")
    for item in items:
        if "performance" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def tenant_clock_still(monkeypatch):
    """Tenant usage is counted per minute window, so requests either side of a minute boundary
    land in two windows and a quota a test fills never fills. Hold the clock the tenant
    repository reads still, half way through a minute."""
    import app.repositories.tenant_repo as tenant_repo
    frozen = tenant_repo.utcnow().replace(second=30, microsecond=0)
    monkeypatch.setattr(tenant_repo, "utcnow", lambda: frozen)
    return frozen


@pytest.fixture(autouse=True)
def _reset_metric_path_labels():
    """The gateway caps how many distinct `path` metric labels it will create; a whole test run
    creates far more paths than a real gateway would, so start each test with an empty set."""
    from app import observability

    observability._metric_path_labels.clear()
    yield


@pytest.fixture(autouse=True)
def _no_leftover_router_patch():
    """`monkeypatch.setattr(main.router, "route_request", ...)` puts the original bound method
    back as an *instance* attribute on undo, and that shadows the class-level
    `patch("app.routing.Router.route_request")` other tests rely on. Drop it after each test."""
    yield
    from app import main

    vars(main.router).pop("route_request", None)


@pytest_asyncio.fixture(scope="function")
async def db_session():
    """Create a test database session."""
    # Use in-memory SQLite for testing
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    
    # Create all tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    
    async_session = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    
    session = async_session()
    try:
        yield session
    finally:
        # A test may hand this engine to the app, which uses it from the test
        # client's thread; if that thread has already closed the one shared
        # connection there is nothing left to roll back or drop.
        try:
            await session.close()
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
        except (ValueError, OperationalError):
            pass
        await engine.dispose()


@pytest.fixture
def override_get_db(db_session):
    """Override get_db dependency."""
    async def _get_db():
        yield db_session
    return _get_db


@pytest.fixture
def client(override_get_db):
    """Create test client with database override."""
    from app.database import get_db
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def sample_api_key(db_session):
    """Create a sample API key for testing."""
    from app.repositories.api_key_repo import APIKeyRepository
    api_key, db_key = await APIKeyRepository.create(
        db=db_session,
        name="Test Key",
        rate_limit_per_minute=100,
        rate_limit_per_hour=1000,
    )
    return api_key, db_key


@pytest_asyncio.fixture
async def sample_route(db_session):
    """Create a sample route for testing."""
    from app.repositories.route_repo import RouteRepository
    from app.models import RouteConfig, ProtocolType
    
    route_config = RouteConfig(
        path="/test/*",
        backend_url="http://test-backend:8000",
        protocol=ProtocolType.HTTP,
        timeout=30,
    )
    route = await RouteRepository.create(db_session, route_config)
    return route

