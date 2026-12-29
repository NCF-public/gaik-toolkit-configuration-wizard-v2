import sys
from pathlib import Path

# solution_wizard src (BPMN generation) — not a pip package in this repo layout
_SOLUTION_WIZARD_SRC = Path(__file__).resolve().parents[2] / "solution_wizard" / "src"
if _SOLUTION_WIZARD_SRC.is_dir():
    sys.path.insert(0, str(_SOLUTION_WIZARD_SRC))

import database_guard
import pytest
from fastapi.testclient import TestClient
from helpers import postgres_available
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from transcription_helpers import data_key, runs, whisper  # noqa: F401 - fixtures
from wizard_api import config
from wizard_api.config import get_database_url
from wizard_api.db import get_db
from wizard_api.main import app
from wizard_api.models import (
    Base,
    BlueprintVersion,
    CallTicket,
    OrgSetting,
    OwnerAccount,
    RunPackage,
    UploadAllowance,
    UploadRefusal,
    UsageTotal,
    WizardSession,
    WizardUser,
)
from wizard_api.services import org_settings

requires_postgres = pytest.mark.skipif(not postgres_available(), reason="Postgres not available")


def pytest_configure(config):
    """Stop before the first test unless the database is a test database (#278).

    ``db_session`` below deletes every session, version and usage row after each test,
    and ``WIZARD_DATABASE_URL`` unset means the API's default, the local stack's
    database. ``database_guard`` says what the run needs instead.
    """
    if config.option.help:
        return
    problem = database_guard.check(get_database_url(), Base.metadata)
    if problem:
        raise pytest.UsageError(problem)


@pytest.fixture(autouse=True)
def _service_token_comes_from_this_test_only():
    """Each test sets (or leaves unset) the service token via monkeypatch.

    ``config`` consumes the variable out of the environment on first read and
    caches it, so without this a token set by one test would still be in force
    for the next one after monkeypatch has restored the environment.
    """
    names = ("WIZARD_API_TOKEN", *config.OWNER_KEY_ENVS)
    for name in names:
        config.forget_consumed_secret(name)
    yield
    for name in names:
        config.forget_consumed_secret(name)


@pytest.fixture(autouse=True)
def _usage_caps_off_unless_a_test_sets_them(monkeypatch):
    """The usage caps are on by default (config); most tests create many sessions
    for one user and are about something else. tests/test_usage_caps.py sets them."""
    for name in (
        "WIZARD_SESSION_MAX_COST_USD",
        "WIZARD_USER_MAX_COST_USD",
        "WIZARD_DEPLOYMENT_MAX_COST_USD",
        "WIZARD_MAX_SESSIONS_PER_USER",
    ):
        monkeypatch.setenv(name, "0")
    monkeypatch.delenv("WIZARD_COST_WARN_RATIO", raising=False)


@pytest.fixture(autouse=True)
def _no_admin_settings_from_another_test():
    org_settings.forget()
    yield
    org_settings.forget()


@pytest.fixture(autouse=True)
def _review_folder_of_this_test_only(monkeypatch, tmp_path):
    """Appealed uploads are kept in a folder of the test's own (upload_refusals)."""
    monkeypatch.setenv("WIZARD_UPLOAD_REVIEW_ROOT", str(tmp_path / "upload-review"))


@pytest.fixture
def db_engine():
    url = get_database_url()
    engine = create_engine(url, pool_pre_ping=True)
    # pytest_configure lets the run go on when nothing answered then; a database that
    # answers now must still be a test database before tables are made or emptied.
    problem = database_guard.reached_problem(engine, url)
    if problem:
        engine.dispose()
        pytest.exit(problem, returncode=pytest.ExitCode.USAGE_ERROR)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine):
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_engine)
    session = factory()
    try:
        yield session
    finally:
        session.query(BlueprintVersion).delete()
        session.query(RunPackage).delete()
        session.query(WizardSession).delete()
        session.query(UsageTotal).delete()
        session.query(WizardUser).delete()
        session.query(OrgSetting).delete()
        session.query(OwnerAccount).delete()
        session.query(CallTicket).delete()
        session.query(UploadAllowance).delete()
        session.query(UploadRefusal).delete()
        session.commit()
        session.close()


@pytest.fixture
def client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def api_client():
    with TestClient(app) as test_client:
        yield test_client


_FILE_EXPORTER = None


@pytest.fixture
def file_spans():
    """The ``wizard.file`` spans recorded during the test (services/aiops_files), as
    attribute dicts."""
    global _FILE_EXPORTER
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from wizard_api import telemetry

    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    if _FILE_EXPORTER is None:
        _FILE_EXPORTER = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(_FILE_EXPORTER))
    _FILE_EXPORTER.clear()

    def recorded() -> list[dict]:
        return [
            dict(s.attributes)
            for s in _FILE_EXPORTER.get_finished_spans()
            if s.name == telemetry.FILE_SPAN
        ]

    yield recorded
    _FILE_EXPORTER.clear()


@pytest.fixture
def rating_spans(file_spans):
    """The ``wizard.rating`` spans recorded during the test (services/run_rating), as
    attribute dicts. On the same exporter as ``file_spans``, cleared with it."""
    from wizard_api import telemetry

    def recorded() -> list[dict]:
        return [
            dict(s.attributes)
            for s in _FILE_EXPORTER.get_finished_spans()
            if s.name == telemetry.RATING_SPAN
        ]

    return recorded


@pytest.fixture
def review_spans(file_spans):
    """The ``wizard.review`` spans recorded during the test (services/aiops_files), as
    attribute dicts. On the same exporter as ``file_spans``, cleared with it."""
    from wizard_api import telemetry

    def recorded() -> list[dict]:
        return [
            dict(s.attributes)
            for s in _FILE_EXPORTER.get_finished_spans()
            if s.name == telemetry.REVIEW_SPAN
        ]

    return recorded


@pytest.fixture
def switches_on(monkeypatch):
    """Both switches that let a file's text go to AIOps."""
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", "1")
