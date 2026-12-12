"""Chọn nhà cung cấp AI đọc phiếu (mode API).

Giao diện web: người dùng CHỌN trên trang Nhập phiếu / trang soát (providers() liệt kê lựa chọn kèm tình trạng).
MCP / dòng lệnh: theo cấu hình:
  VN_IMPORT_PROVIDER=local | openrouter | gemini
    bỏ trống → có LOCAL_LLM_MODEL/LOCAL_LLM_URL: model trên máy (ảnh không rời máy) → có OPENROUTER_API_KEY:
    OpenRouter → có GEMINI_API_KEY: Gemini
  Trên máy:   LOCAL_LLM_URL (mặc định LM Studio http://127.0.0.1:1234/v1), LOCAL_LLM_MODEL (bỏ trống = tự chọn)
  OpenRouter: OPENROUTER_API_KEY, OPENROUTER_MODEL (mặc định nvidia/nemotron-3.5-super-vl:free)
  Gemini:     GEMINI_API_KEY (hoặc GOOGLE_API_KEY), VN_IMPORT_MODEL

IMAGE_MODE (tên chung với central-brain) quyết định ảnh phiếu có được rời máy không:
  local → chỉ model trên máy; OpenRouter / Gemini hiện là không dùng được, gọi tới thì báo lỗi kèm cách đổi.
  cloud → AI đám mây (VN_IMPORT_PROVIDER chọn OpenRouter hay Gemini; local chỉ khi đặt VN_IMPORT_PROVIDER=local).
  auto  → model trên máy nếu đang chạy, không thì đám mây; ghi log đã dùng đường nào.
  bỏ trống → như cũ (xem trên).
Ảnh gửi lên đám mây đi NGUYÊN BẢN: không che được chữ trong ảnh (họ tên, ngày sinh, số thẻ BHYT…).
"""
from __future__ import annotations

from pathlib import Path

import logging

from ..config import env, env_flag, image_mode
from ..errors import ExtractionError
from . import extract_gemini, extract_local, extract_openrouter
from .schema import ExtractedDocument

__all__ = ["ExtractionError", "available", "default_choice", "extract", "provider", "providers"]
IDS = ("local", "openrouter", "gemini")
CLOUD = ("openrouter", "gemini")
log = logging.getLogger(__name__)
LOCAL_ONLY_NOTE = ("IMAGE_MODE=local: ảnh phiếu không gửi lên AI đám mây. Muốn dùng, đặt IMAGE_MODE=cloud hoặc auto "
                   "trong mcp/.env")


def _or_model() -> str:
    return env("OPENROUTER_MODEL") or extract_openrouter.DEFAULT_MODEL


def _gemini_key() -> str:
    return env("GEMINI_API_KEY") or env("GOOGLE_API_KEY")


def _gemini_model() -> str:
    return env("VN_IMPORT_MODEL") or extract_gemini.DEFAULT_MODEL


def _cloud(chosen: str) -> str | None:
    has_or = bool(env("OPENROUTER_API_KEY"))
    has_gm = bool(_gemini_key())
    if chosen == "openrouter":
        return "openrouter" if has_or else None
    if chosen == "gemini":
        return "gemini" if has_gm else None
    return "openrouter" if has_or else "gemini" if has_gm else None


def provider() -> str | None:
    """Theo CẤU HÌNH (MCP, dòng lệnh): 'local' | 'openrouter' | 'gemini' | None. Tôn trọng IMAGE_MODE."""
    chosen = env("VN_IMPORT_PROVIDER").lower()
    mode = image_mode()
    if mode == "local":
        return "local"
    if mode == "cloud":
        return "local" if chosen == "local" else _cloud(chosen)
    if mode == "auto":
        if chosen == "local" or extract_local.probe()[0]:
            return "local"
        cloud = _cloud(chosen)
        if cloud:
            log.info("IMAGE_MODE=auto: model trên máy không chạy, đọc phiếu bằng %s (ảnh gửi lên đám mây)", cloud)
        return cloud or "local"
    has_local = bool(env("LOCAL_LLM_MODEL") or env("LOCAL_LLM_URL"))
    if chosen == "local" or (not chosen and has_local):
        return "local"
    return _cloud(chosen)


def available() -> bool:
    return provider() is not None


def label(p: str | None = None) -> str:
    p = p or provider()
    if p == "local":
        return f"model trên máy này · {extract_local.configured_model() or 'tự chọn trong LM Studio'}"
    if p == "openrouter":
        return f"OpenRouter · {_or_model()}"
    if p == "gemini":
        return f"Gemini · {_gemini_model()}"
    return ""


def providers() -> list[dict]:
    """Lựa chọn cho giao diện: [{id, title, model, available, note, private}]. Model trên máy luôn được liệt kê (dò
    LM Studio, ~tức thì khi tắt); OpenRouter liệt kê khi có khoá; Gemini khi có khoá."""
    ok, model, note = extract_local.probe()
    out = [{"id": "local", "title": "Model trên máy này", "model": model or "LM Studio", "available": ok, "private": True,
            "note": note or "Ảnh phiếu không rời khỏi máy · khoảng 1–2 phút mỗi phiếu"}]
    if env("OPENROUTER_API_KEY"):
        m = _or_model()
        free, allow = m.endswith(":free"), env_flag("OPENROUTER_ALLOW_DATA_COLLECTION")
        note = ("Miễn phí · nhà cung cấp CÓ THỂ dùng dữ liệu phiếu để huấn luyện" if free and allow else
                "Bản miễn phí chỉ chạy khi cho phép dùng dữ liệu (OPENROUTER_ALLOW_DATA_COLLECTION=1)" if free else
                "Trả phí theo lượt · yêu cầu không lưu dữ liệu")
        out.append({"id": "openrouter", "title": "OpenRouter", "model": m, "available": not free or allow,
                    "private": False, "note": note + (" · khoảng 30–60 giây" if not free or allow else "")})
    if _gemini_key():
        out.append({"id": "gemini", "title": "Gemini", "model": _gemini_model(),
                    "available": True, "private": False, "note": "API trả phí của Google · không dùng dữ liệu để huấn luyện"})
    if image_mode() == "local":
        for o in out:
            if o["id"] in CLOUD:
                o["available"], o["note"] = False, LOCAL_ONLY_NOTE
    return out


def default_choice(options: list[dict], remembered: str | None = None) -> str:
    """Lựa chọn mặc định: lần trước (cookie) nếu còn dùng được → lựa chọn RIÊNG TƯ (model trên máy) đang chạy →
    theo cấu hình → cái đầu tiên dùng được → 'none'."""
    ok = [o["id"] for o in options if o["available"]]
    private = next((o["id"] for o in options if o["available"] and o.get("private")), None)
    for cand in (remembered, private, provider()):
        if cand == "none" or cand in ok:
            return cand
    return ok[0] if ok else "none"


def extract(files: list[Path], model: str | None = None, provider_id: str | None = None) -> tuple[ExtractedDocument, dict]:
    p = provider_id or provider()
    if p in CLOUD and image_mode() == "local":
        raise ExtractionError(LOCAL_ONLY_NOTE + ".")
    if p == "local":
        try:
            doc, meta = extract_local.extract(files, model=model)
        except ExtractionError as e:
            if image_mode() == "local":
                raise ExtractionError(f"{e} — Không đọc được phiếu vì model trên máy không chạy và IMAGE_MODE=local "
                                      "(ảnh không gửi lên đám mây). Mở model trên máy, hoặc đặt IMAGE_MODE=cloud / auto "
                                      "trong mcp/.env.") from e
            raise
    elif p == "openrouter":
        doc, meta = extract_openrouter.extract(files, model=model)
    elif p == "gemini":
        doc, meta = extract_gemini.extract(files, model=model)
    else:
        raise ExtractionError("Chưa cấu hình AI đọc phiếu: mở LM Studio (model trên máy), hoặc đặt OPENROUTER_API_KEY / "
                              "GEMINI_API_KEY trong mcp/.env.")
    doc.doctor_notes = None     # AI chỉ thấy ảnh, không nghe được lời bác sĩ: mục này chỉ người nhà điền
    return doc, {**meta, "via": p}
