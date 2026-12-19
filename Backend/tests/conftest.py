import os
import sys
import tempfile
from pathlib import Path

# Environnement de test isolé : base SQLite et dossier de données temporaires
_tmp = tempfile.mkdtemp(prefix="lucidai_test_")
os.environ.update({
    "ENVIRONMENT": "test",
    "SECRET_KEY": "test-secret-key-0123456789-abcdefghijklmnop",
    "DATABASE_URL": f"sqlite:///{_tmp}/test.db",
    "DATA_DIR": f"{_tmp}/data",
    "LLM_ENABLED": "false",
    "RATE_LIMIT_ENABLED": "false",
    "MAISHAPAY_PUBLIC_KEY": "pk_test_public",
    "MAISHAPAY_SECRET_KEY": "sk_test_TOP_SECRET_VALUE",
    "AUDIT_ROUND_AMOUNT_THRESHOLD": "10000",
    "AUDIT_ROUND_AMOUNT_MULTIPLE": "1000",
    "AUDIT_APPROVAL_THRESHOLD": "5000",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="session")
def client():
    from main import app
    with TestClient(app) as c:
        yield c


_counter = {"n": 0}


@pytest.fixture
def make_user(client):
    def _make(name="user"):
        _counter["n"] += 1
        email = f"{name}{_counter['n']}@example.com"
        r = client.post("/api/v1/auth/register",
                        json={"email": email, "password": "Motdepasse-solide-42", "full_name": name})
        assert r.status_code == 200, r.text
        data = r.json()
        return {"email": email, "token": data["token"], "user": data["user"],
                "h": {"Authorization": f"Bearer {data['token']}"}}
    return _make
