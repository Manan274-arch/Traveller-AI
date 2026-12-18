from datetime import UTC, datetime
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from api.routes import runs
from db.session import get_db
from src.core.config import settings
from test_api import db


def test_production_spa_and_same_origin_api(monkeypatch, db):
    root = Path(__file__).resolve().parents[1]
    dist = root / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        pytest.skip("Build the frontend to verify production serving.")

    origin = "https://traveller-ai.example"
    monkeypatch.setattr(settings, "serve_frontend", True)
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    monkeypatch.setattr(settings, "cors_origins", [origin])
    app = run_path(str(root / "api" / "main.py"))["app"]
    app.dependency_overrides[get_db] = lambda: db
    api = settings.api_prefix
    write_headers = {"Origin": origin, "X-Traveller-CSRF": "1"}
    draft = {"requirements": {"destination": "Jaipur"}}

    with TestClient(app, base_url=origin) as owner, TestClient(app, base_url=origin) as other:
        landing = owner.get("/", headers={"Accept": "text/html"})
        assert landing.status_code == 200
        assert landing.content == (dist / "index.html").read_bytes()
        assert owner.get("/", headers={"Accept": "application/json"}).json()["name"] == settings.app_name
        bundle = next((dist / "assets").glob("index-*.js"))
        assert owner.get(f"/assets/{bundle.name}").content == bundle.read_bytes()
        assert owner.get("/amber-fort.jpg").headers["content-type"] == "image/jpeg"
        assert owner.get("/assets/missing.js").status_code == 404
        assert owner.get("/.env").status_code == 404
        assert owner.get(f"{api}/health").json() == {"status": "ok"}
        assert f"{api}/trips" in owner.get("/openapi.json").json()["paths"]
        assert owner.get("/docs").status_code == 200
        missing = owner.get(f"{api}/missing", headers={"Accept": "text/html"})
        assert missing.status_code == 404 and missing.json() == {"detail": "Not Found"}

        assert owner.post(f"{api}/trips", json=draft, headers={"Origin": origin}).status_code == 403
        assert owner.post(f"{api}/trips", json=draft, headers={**write_headers, "Origin": "https://other.example"}).status_code == 403
        create = owner.post(f"{api}/trips", json=draft, headers=write_headers)
        assert create.status_code == 201
        cookie = create.headers["set-cookie"].lower()
        assert cookie.startswith("__host-traveller_session=")
        assert all(attribute in cookie for attribute in ("secure", "httponly", "samesite=lax", "path=/"))
        assert "domain=" not in cookie
        trip_id = create.json()["id"]
        for path in (f"/trips/{trip_id}", f"/trips/{trip_id}/itinerary"):
            assert owner.get(path).text == landing.text
        trip_path = f"{api}/trips/{trip_id}"
        assert owner.get(trip_path).status_code == 200
        assert other.get(trip_path).status_code == 404
        assert owner.get(f"{api}/trips?limit=999").status_code == 422

        # Seed a completed mocked run in disposable test storage. The real
        # event handler performs ownership checks and honors Last-Event-ID.
        run_id = uuid4()
        db.get.return_value = SimpleNamespace(
            id=run_id, trip_id=UUID(trip_id),
            status="completed", stages=["research", "persistence"],
            outcome={"status": "generated"}, updated_at=datetime.now(UTC),
        )
        monkeypatch.setattr(runs, "sessionmaker", lambda **kwargs: lambda: db)
        db.__enter__.return_value = db
        events = f"{trip_path}/runs/{run_id}/events"
        assert other.get(events).status_code == 404
        stream = owner.get(events, headers={"Last-Event-ID": "1"})
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert stream.headers["x-accel-buffering"] == "no"
        assert "id: 1\n" not in stream.text
        assert 'id: 2\nevent: stage\ndata: {"stage": "persistence"}' in stream.text
        assert 'id: 3\nevent: completed\ndata: {"status": "generated"}' in stream.text
