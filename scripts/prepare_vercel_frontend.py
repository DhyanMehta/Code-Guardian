"""Generate the frontend config in an isolated Vercel staging checkout."""

import argparse
import json
from pathlib import Path
import re


def configuration(backend_origin: str) -> dict:
    if not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.vercel\.app", backend_origin):
        raise ValueError("Use the exact HTTPS vercel.app origin of the staging HTTP backend.")

    spa_routes = (
        "/auth/callback", "/auth/install", "/profile", "/settings/installation",
        "/reviews/:reviewId", "/repos", "/repos/:owner/:repo", "/repos/:owner/:repo/pulls/:number",
    )
    return {
        "$schema": "https://openapi.vercel.sh/vercel.json",
        "framework": "vite",
        "buildCommand": "VITE_API_BASE_URL=/api npm run build",
        "outputDirectory": "dist",
        "rewrites": [
            {"source": "/api/:path*", "destination": f"{backend_origin}/:path*"},
            *({"source": route, "destination": "/index.html"} for route in spa_routes),
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-origin", required=True)
    parser.add_argument("--frontend-dir", type=Path, required=True)
    args = parser.parse_args()
    if not (args.frontend_dir / "package.json").is_file():
        parser.error("Select the frontend directory in the staging checkout.")
    try:
        config = configuration(args.backend_origin)
        with (args.frontend_dir / "vercel.json").open("x", encoding="utf-8") as artifact:
            json.dump(config, artifact, indent=2)
            artifact.write("\n")
    except (ValueError, FileExistsError) as exc:
        parser.error("Staging config already exists." if isinstance(exc, FileExistsError) else str(exc))


if __name__ == "__main__":
    main()
