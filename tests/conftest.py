import pytest
from fastapi.testclient import TestClient

from app.api.routes import get_claim_analyzer, get_claims_store
from app.main import app
from app.store.claims_store import InMemoryClaimsStore


@pytest.fixture
def store():
    return InMemoryClaimsStore()


@pytest.fixture
def client(store):
    app.dependency_overrides[get_claims_store] = lambda: store
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.pop(get_claims_store, None)
    app.dependency_overrides.pop(get_claim_analyzer, None)


def use_analyzer(analyzer) -> None:
    app.dependency_overrides[get_claim_analyzer] = lambda: analyzer
