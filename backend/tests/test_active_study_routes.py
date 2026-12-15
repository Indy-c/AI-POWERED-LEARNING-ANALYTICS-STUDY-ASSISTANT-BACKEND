from fastapi.testclient import TestClient

from app.main import app


def test_retired_study_features_are_not_exposed():
    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]
        assert "/documents/{document_id}/tutor" not in paths
        assert "/analytics/study/report" not in paths
        assert "/analytics/study/report/export" not in paths
        assert "/analytics/study" in paths
        assert "/study/plan" in paths
        assert not any(p.startswith(("/reports", "/admin/reports")) for p in paths)
        assert "/admin/actions" in paths
        assert client.post("/reports").status_code == 404
        assert client.get("/admin/reports").status_code == 404
