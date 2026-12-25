"""Application configuration loaded from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    api_token: str
    raw_root: Path
    migrations_dir: Path
    db_dsn: str | None = None
    allow_tailscale_user_header: bool = False
    allowed_tailscale_user: str = ""
    ingest_recompute_debounce_s: float = 8.0
    db_pool_min_size: int = 1
    db_pool_max_size: int = 4
    raw_bulk_max_batches: int = 100
    raw_bulk_max_decompressed_bytes: int = 10 * 1024 * 1024
    session_ttl_s: int = 604800
    session_cookie_secure: bool = True
    web_dist_dir: Path = Path("/app/web_dist")
    enable_openapi_docs: bool = False
    auth_login_rate_limit_max_failures: int = 20
    auth_login_rate_limit_window_s: int = 300

    def db_connect_kwargs(self) -> dict[str, Any]:
        """Return kwargs for `psycopg.connect(...)` without URL-encoding pitfalls."""
        if self.db_dsn:
            return {"conninfo": self.db_dsn}
        return {
            "host": self.db_host,
            "port": self.db_port,
            "dbname": self.db_name,
            "user": self.db_user,
            "password": self.db_password,
        }

    @classmethod
    def from_env(cls) -> "Settings":
        base_dir = Path(__file__).resolve().parents[1]
        pool_min = max(1, int(os.environ.get("WHOOP_DB_POOL_MIN", "1")))
        pool_max = max(pool_min, int(os.environ.get("WHOOP_DB_POOL_MAX", "4")))
        return cls(
            db_host=os.environ.get("WHOOP_DB_HOST", "whoop-db"),
            db_port=int(os.environ.get("WHOOP_DB_PORT", "5432")),
            db_name=os.environ.get("WHOOP_DB_NAME", "whoop"),
            db_user=os.environ.get("WHOOP_DB_USER", "whoop"),
            db_password=os.environ.get("WHOOP_DB_PASSWORD", ""),
            db_dsn=os.environ.get("WHOOP_DB_DSN") or None,
            api_token=os.environ.get("WHOOP_API_TOKEN", ""),
            raw_root=Path(os.environ.get("WHOOP_RAW_ROOT", "/data/raw")),
            migrations_dir=Path(
                os.environ.get("WHOOP_MIGRATIONS_DIR", str(base_dir / "migrations"))
            ),
            allow_tailscale_user_header=os.environ.get(
                "WHOOP_ALLOW_TAILSCALE_USER_HEADER", "false"
            ).lower()
            in {"1", "true", "yes"},
            allowed_tailscale_user=os.environ.get("WHOOP_ALLOWED_TAILSCALE_USER", ""),
            ingest_recompute_debounce_s=float(
                os.environ.get("WHOOP_INGEST_RECOMPUTE_DEBOUNCE_S", "8.0")
            ),
            db_pool_min_size=pool_min,
            db_pool_max_size=pool_max,
            raw_bulk_max_batches=max(
                1, int(os.environ.get("WHOOP_RAW_BULK_MAX_BATCHES", "100"))
            ),
            raw_bulk_max_decompressed_bytes=max(
                1024,
                int(
                    os.environ.get(
                        "WHOOP_RAW_BULK_MAX_DECOMPRESSED_BYTES",
                        str(10 * 1024 * 1024),
                    )
                ),
            ),
            session_ttl_s=int(os.environ.get("WHOOP_SESSION_TTL_S", "604800")),
            session_cookie_secure=os.environ.get(
                "WHOOP_SESSION_COOKIE_SECURE", "true"
            ).lower()
            in {"1", "true", "yes"},
            web_dist_dir=Path(os.environ.get("WHOOP_WEB_DIST_DIR", "/app/web_dist")),
            enable_openapi_docs=os.environ.get(
                "WHOOP_ENABLE_OPENAPI_DOCS", "false"
            ).lower()
            in {"1", "true", "yes"},
            auth_login_rate_limit_max_failures=max(
                1,
                int(os.environ.get("WHOOP_AUTH_LOGIN_MAX_FAILURES", "20")),
            ),
            auth_login_rate_limit_window_s=max(
                10,
                int(os.environ.get("WHOOP_AUTH_LOGIN_WINDOW_S", "300")),
            ),
        )
