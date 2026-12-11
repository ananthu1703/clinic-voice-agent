from fastapi.testclient import TestClient

from app.main import app


def test_health_reports_database_ok() -> None:
    # Needs the dev database: docker compose up -d
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
