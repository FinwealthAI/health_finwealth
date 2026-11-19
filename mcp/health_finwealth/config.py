"""Cấu hình lấy từ biến môi trường (hoặc file .env cạnh thư mục mcp/)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def _load_env_file(path: Path = ENV_FILE) -> None:
    """Nạp KEY=VALUE từ .env, không ghi đè biến đã có trong môi trường."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    http_host: str
    http_port: int
    mcp_auth_token: str
    allowed_hosts: list[str] = field(default_factory=list)
    # tài khoản mà MCP (Claude/Cursor) đọc/ghi
    mcp_owner: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        _load_env_file()
        hosts = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
        return cls(
            http_host=os.environ.get("MCP_HOST", "127.0.0.1"),
            http_port=int(os.environ.get("MCP_PORT", "8765")),
            mcp_auth_token=os.environ.get("MCP_AUTH_TOKEN", "").strip(),
            allowed_hosts=hosts,
            mcp_owner=os.environ.get("MCP_OWNER", "").strip(),
        )
