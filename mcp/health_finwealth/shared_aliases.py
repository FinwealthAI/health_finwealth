"""Bảng bí danh CHUNG của cả 4 dự án, do comm-radar giữ (chủ sửa ở trang /aliases của comm-radar).

Ở đây chỉ ĐỌC qua API ``GET /internal/aliases`` (token chỉ đọc ``ALIASES_READ_TOKEN`` bên comm-radar); không đọc DB hay
file của comm-radar. Giữ một bản sao (bộ nhớ + tệp quyền 600) để comm-radar tắt thì việc che tên vẫn chạy với bản cũ.

Biến môi trường (để trống ``COMM_RADAR_ALIASES_URL`` = tắt, chỉ dùng ``MCP_MEMBER_ALIASES`` như trước):

- ``COMM_RADAR_ALIASES_URL``    vd. ``http://127.0.0.1:8710/internal/aliases``
- ``COMM_RADAR_ALIASES_TOKEN``  = ``ALIASES_READ_TOKEN`` của comm-radar
- ``COMM_RADAR_ALIASES_CACHE``  tệp bản sao (mặc định: cạnh ``LEDGER_DB``, tên ``shared-aliases.json``)
- ``COMM_RADAR_ALIASES_TTL_S``  bao lâu hỏi lại một lần (mặc định 60 giây)

Log chỉ ghi trạng thái và số đếm, không ghi tên người.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)


class SharedAliasError(Exception):
    pass


def to_alias_map(body: Any) -> dict[str, str]:
    """{entries:[{alias, names:[…]}]} → {tên: bí danh}. Bỏ mục hỏng; một tên thuộc hai bí danh thì giữ cái đầu."""
    if not isinstance(body, dict) or not isinstance(body.get("entries"), list):
        raise SharedAliasError("dữ liệu bảng bí danh không đúng dạng")
    out: dict[str, str] = {}
    for item in body["entries"]:
        if not isinstance(item, dict):
            continue
        alias = str(item.get("alias") or "").strip()
        names = item.get("names")
        if not alias or len(alias) > 40 or not isinstance(names, list):
            continue
        for raw in names:
            name = str(raw or "").strip()
            if not name or len(name) > 100 or "," in name or "=" in name:
                continue
            out.setdefault(name, alias)
    return out


def merge_aliases(shared: dict[str, str] | None, own: dict[str, str] | None) -> dict[str, str]:
    """Bảng chung + MCP_MEMBER_ALIASES theo khoá tên; bảng chung thắng khi cùng một tên. (PrivacyGuard nhận hai bảng riêng
    để bảng chung thắng cả mục khoá theo id.)"""
    return {**(own or {}), **(shared or {})}


@dataclass(frozen=True)
class SharedAliasConfig:
    url: str
    token: str
    cache_file: Path | None
    ttl_s: float = 60.0
    timeout_s: float = 2.0


def parse_shared_alias_config(environ: dict[str, str] | None = None, *, default_cache: Path | None = None) -> SharedAliasConfig | None:
    e = os.environ if environ is None else environ
    url = (e.get("COMM_RADAR_ALIASES_URL") or "").strip()
    if not url:
        return None
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("COMM_RADAR_ALIASES_URL phải là http:// hoặc https://")
    token = (e.get("COMM_RADAR_ALIASES_TOKEN") or "").strip()
    if len(token) < 24:
        raise ValueError("Có COMM_RADAR_ALIASES_URL thì cần COMM_RADAR_ALIASES_TOKEN (ALIASES_READ_TOKEN của comm-radar, ≥ 24 ký tự)")
    try:
        ttl = float(e.get("COMM_RADAR_ALIASES_TTL_S") or 60)
    except ValueError:
        ttl = 60.0
    raw_cache = (e.get("COMM_RADAR_ALIASES_CACHE") or "").strip()
    cache = Path(raw_cache) if raw_cache else default_cache
    return SharedAliasConfig(url=url, token=token, cache_file=cache, ttl_s=max(ttl, 5.0))


class SharedAliases:
    """Đọc bảng chung qua API, hỏi lại sau mỗi ``ttl_s``; lỗi thì giữ bản đang có hoặc bản sao trên đĩa."""

    def __init__(self, cfg: SharedAliasConfig, *, clock: Callable[[], float] = time.monotonic,
                 opener: Callable[..., Any] = urllib.request.urlopen):
        self.cfg = cfg
        self._clock = clock
        self._open = opener
        self._lock = threading.Lock()
        self._aliases: dict[str, str] | None = None
        self._version: Any = None
        self._checked_at: float | None = None
        self._state = ""

    def _note(self, state: str) -> None:
        if state != self._state:
            self._state = state
            log.warning("shared-aliases: %s", state)

    def _read_cache(self) -> tuple[dict[str, str], Any] | None:
        if not self.cfg.cache_file:
            return None
        try:
            body = json.loads(self.cfg.cache_file.read_text(encoding="utf-8"))
            return to_alias_map(body), body.get("version")
        except (OSError, ValueError, SharedAliasError):
            return None

    def _write_cache(self, body: dict) -> None:
        path = self.cfg.cache_file
        if not path:
            return
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"entries": body.get("entries", []), "version": body.get("version")}, fh, ensure_ascii=False)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except OSError as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            self._note(f"không ghi được bản sao ({type(exc).__name__})")

    def _fetch(self) -> tuple[dict, dict[str, str]]:
        req = urllib.request.Request(self.cfg.url, headers={"Authorization": f"Bearer {self.cfg.token}",
                                                            "Accept": "application/json"})
        try:
            with self._open(req, timeout=self.cfg.timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise SharedAliasError("comm-radar chưa có bảng bí danh") from None
            raise SharedAliasError(f"comm-radar trả mã {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise SharedAliasError("không kết nối được comm-radar") from None
        except ValueError:
            raise SharedAliasError("comm-radar trả dữ liệu không phải JSON") from None
        return body, to_alias_map(body)

    def _refresh(self) -> None:
        try:
            body, aliases = self._fetch()
            self._aliases, self._version = aliases, body.get("version")
            self._write_cache(body)
            self._note(f"đã nhận bảng ({len(aliases)} tên, phiên bản {self._version})")
        except SharedAliasError as exc:
            if self._aliases is None:
                cached = self._read_cache()
                if cached:
                    self._aliases, self._version = cached
            tail = "dùng bản sao cũ" if self._aliases is not None else "chưa có bản sao, chỉ dùng MCP_MEMBER_ALIASES (không có thì tên thật)"
            self._note(f"{exc}; {tail}")
        finally:
            self._checked_at = self._clock()

    def get(self) -> dict[str, str]:
        """{tên: bí danh} — bản mới nếu hỏi được, không thì bản sao gần nhất, không có gì thì {}."""
        with self._lock:
            if self._checked_at is None or self._clock() - self._checked_at >= self.cfg.ttl_s:
                self._refresh()
            return dict(self._aliases or {})

    def invalidate(self) -> None:
        with self._lock:
            self._checked_at = None

    def status(self) -> dict[str, Any]:
        return {"version": self._version, "names": len(self._aliases or {}), "state": self._state}
