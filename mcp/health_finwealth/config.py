"""Cấu hình lấy từ biến môi trường (hoặc file .env cạnh thư mục mcp/). Mọi module đọc cờ bật/tắt qua `env_flag`."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .shared_aliases import SharedAliasConfig, parse_shared_alias_config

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


IMAGE_MODES = ("local", "cloud", "auto")
# Bỏ trống IMAGE_MODE thì giữ cách cũ (nhánh cá nhân hoá): web cho chọn mọi nhà cung cấp đã cấu hình,
# MCP / dòng lệnh dùng model trên máy nếu có cấu hình, không thì AI đám mây.
IMAGE_MODE_DEFAULT = ""


def image_mode() -> str:
    """IMAGE_MODE (dùng chung tên với central-brain): ảnh / PDF phiếu khám được gửi tới đâu.
    local = chỉ model trên máy, không bao giờ gửi ảnh ra ngoài; cloud = gửi lên AI đám mây đã cấu hình;
    auto = model trên máy nếu đang chạy, không thì đám mây. Giá trị lạ → local (an toàn)."""
    raw = env("IMAGE_MODE").lower() or IMAGE_MODE_DEFAULT
    if raw and raw not in IMAGE_MODES:
        import logging
        logging.getLogger(__name__).warning("IMAGE_MODE=%s không hợp lệ (local | cloud | auto), dùng local.", raw)
        return "local"
    return raw


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def parse_aliases(raw: str) -> dict[str, str]:
    """MCP_MEMBER_ALIASES: 'a1b2c3d4=Bố,e5f60718=Mẹ' (vế trái là id 8 ký tự hoặc họ tên)."""
    out: dict[str, str] = {}
    for item in raw.split(","):
        if "=" not in item:
            continue
        k, _, v = item.partition("=")
        k, v = k.strip(), v.strip()
        if k and v:
            out[k] = v
    return out


@dataclass(frozen=True)
class Settings:
    http_host: str
    http_port: int
    mcp_auth_token: str
    allowed_hosts: list[str] = field(default_factory=list)
    # tài khoản mà MCP (Claude/Cursor) đọc/ghi
    mcp_owner: str = ""
    # chế độ riêng tư MCP: "strict" (ẩn danh, chặn nhập phiếu/số thẻ) | "off" (đủ tên thật & tool nhập phiếu)
    mcp_privacy_mode: str = "off"
    # bí danh thành viên cho chế độ strict: {id 8 ký tự hoặc họ tên → bí danh}
    mcp_member_aliases: dict[str, str] = field(default_factory=dict)
    # ẩn luôn các tool bảo hiểm / bồi thường / chi phí trong chế độ strict
    mcp_privacy_hide_insurance: bool = False
    # bảo hiểm chỉ ghi ở Ví: set_insurance / update_claim chỉ có trên MCP khi bật (mặc định tắt)
    mcp_allow_insurance_write: bool = False
    # ẩn luôn tên cơ sở khám trong chế độ strict
    mcp_privacy_hide_facility: bool = False
    # token CHỈ ĐỌC cho /mcp (quy ước MCP nội bộ): chỉ thấy tool readOnlyHint — cấp cho client tự động (central-brain)
    mcp_read_token: str = ""
    # bảng bí danh chung của 4 dự án (comm-radar giữ, đọc qua API); None = tắt — xem shared_aliases.py
    shared_aliases: SharedAliasConfig | None = None
    # get_evidence gửi ảnh / PDF phiếu gốc qua MCP: None = theo chế độ (off: có; strict: không — ảnh không che được tên)
    mcp_evidence_files: bool | None = None
    # địa chỉ web Health để chứng từ có link bấm được (vd http://100.x.y.z:8765); trống = chỉ đường dẫn (/nguon/…)
    web_url: str = ""

    @property
    def mcp_hosts(self) -> list[str]:
        """Host được phép gọi MCP (chống DNS rebinding): MCP_ALLOWED_HOSTS, mặc định đúng địa chỉ đang nghe."""
        return self.allowed_hosts or [f"{self.http_host}:{self.http_port}"]

    @property
    def mcp_strict(self) -> bool:
        return (self.mcp_privacy_mode or "off").strip().lower() != "off"

    @classmethod
    def from_env(cls) -> "Settings":
        load_env()
        hosts = [h.strip() for h in env("MCP_ALLOWED_HOSTS").split(",") if h.strip()]
        mode = (env("MCP_PRIVACY_MODE", "strict") or "strict").lower()
        if mode not in {"strict", "off"}:
            raise ValueError(f"MCP_PRIVACY_MODE phải là 'strict' hoặc 'off' (nhận: {mode!r})")
        return cls(
            http_host=env("MCP_HOST", "127.0.0.1"),
            http_port=int(env("MCP_PORT", "8765")),
            mcp_auth_token=env("MCP_AUTH_TOKEN"),
            mcp_read_token=env("MCP_READ_TOKEN"),
            allowed_hosts=hosts,
            mcp_owner=env("MCP_OWNER"),
            mcp_privacy_mode=mode,
            mcp_member_aliases=parse_aliases(env("MCP_MEMBER_ALIASES")),
            mcp_privacy_hide_insurance=env_flag("MCP_PRIVACY_HIDE_INSURANCE"),
            mcp_allow_insurance_write=env_flag("MCP_ALLOW_INSURANCE_WRITE"),
            mcp_privacy_hide_facility=env_flag("MCP_PRIVACY_HIDE_FACILITY"),
            mcp_evidence_files=env_flag("MCP_EVIDENCE_FILES") if env("MCP_EVIDENCE_FILES") else None,
            web_url=env("HF_WEB_URL"),
            shared_aliases=parse_shared_alias_config(
                {k: env(k) for k in ("COMM_RADAR_ALIASES_URL", "COMM_RADAR_ALIASES_TOKEN", "COMM_RADAR_ALIASES_CACHE",
                                     "COMM_RADAR_ALIASES_TTL_S")},
                default_cache=Path(env("LEDGER_DB") or Path(__file__).resolve().parents[1] / "data" / "family.db").parent
                / "shared-aliases.json"),
        )
