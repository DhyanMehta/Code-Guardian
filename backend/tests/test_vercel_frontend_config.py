import re
from pathlib import Path

import pytest

from scripts.prepare_vercel_frontend import configuration


def test_staging_frontend_rewrites_api_separately_from_all_spa_routes():
    origin = "https://codeguardian-staging.vercel.app"
    config = configuration(origin)
    assert config["buildCommand"] == "VITE_API_BASE_URL=/api npm run build"
    api_paths, *spa = config["rewrites"]
    assert api_paths == {"source": "/api/:path*", "destination": origin + "/:path*"}
    routes = (Path(__file__).resolve().parents[2] / "frontend/src/App.tsx").read_text(encoding="utf-8")
    expected = set(re.findall(r'\bpath="(/[^"\n]+)"', routes))
    assert {rule["source"] for rule in spa} == expected
    assert all(rule["destination"] == "/index.html" for rule in spa)


@pytest.mark.parametrize("origin", [
    "http://preview.vercel.app", "https://preview.vercel.app.example.com",
    "https://preview.vercel.app/api", "https://ignored@preview.vercel.app", "https://127.0.0.1",
])
def test_staging_frontend_rejects_non_origin_values(origin):
    with pytest.raises(ValueError):
        configuration(origin)
