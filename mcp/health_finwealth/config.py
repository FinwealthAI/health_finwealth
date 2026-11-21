"""Cấu hình lấy từ biến môi trường (hoặc file .env cạnh thư mục mcp/). Mọi module đọc cờ bật/tắt qua `env_flag`."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env(path: Path = ENV_FILE) -> None:
    """Nạp KEY=VALUE từ .env, không ghi đè biến đã có trong môi trường."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_flag(name: str, default: bool = False) -> bool:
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

    @property
    def mcp_hosts(self) -> list[str]:
        """Host được phép gọi MCP (chống DNS rebinding): MCP_ALLOWED_HOSTS, mặc định đúng địa chỉ đang nghe."""
        return self.allowed_hosts or [f"{self.http_host}:{self.http_port}"]

    @classmethod
    def from_env(cls) -> "Settings":
        load_env()
        hosts = [h.strip() for h in env("MCP_ALLOWED_HOSTS").split(",") if h.strip()]
        return cls(
            http_host=env("MCP_HOST", "127.0.0.1"),
            http_port=int(env("MCP_PORT", "8765")),
            mcp_auth_token=env("MCP_AUTH_TOKEN"),
            allowed_hosts=hosts,
            mcp_owner=env("MCP_OWNER"),
        )
