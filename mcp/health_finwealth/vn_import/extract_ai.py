"""Chọn nhà cung cấp AI đọc phiếu (mode API).

Giao diện web: người dùng CHỌN trên trang Nhập phiếu / trang soát (providers() liệt kê lựa chọn kèm tình trạng).
MCP / dòng lệnh: theo cấu hình:
  VN_IMPORT_PROVIDER=local | openrouter | gemini
    bỏ trống → có LOCAL_LLM_MODEL/LOCAL_LLM_URL: model trên máy (ảnh không rời máy) → có OPENROUTER_API_KEY:
    OpenRouter → có GEMINI_API_KEY: Gemini
  Trên máy:   LOCAL_LLM_URL (mặc định LM Studio http://127.0.0.1:1234/v1), LOCAL_LLM_MODEL (bỏ trống = tự chọn)
  OpenRouter: OPENROUTER_API_KEY, OPENROUTER_MODEL (mặc định nvidia/nemotron-3.5-super-vl:free)
  Gemini:     GEMINI_API_KEY (hoặc GOOGLE_API_KEY), VN_IMPORT_MODEL
"""
from __future__ import annotations

import os
from pathlib import Path

from . import extract_gemini, extract_local, extract_openrouter
from .extract_gemini import ExtractionError
from .schema import ExtractedDocument

__all__ = ["ExtractionError", "available", "default_choice", "extract", "provider", "providers"]
IDS = ("local", "openrouter", "gemini")


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _or_model() -> str:
    return os.environ.get("OPENROUTER_MODEL", "").strip() or extract_openrouter.DEFAULT_MODEL


def provider() -> str | None:
    """Theo CẤU HÌNH (MCP, dòng lệnh): 'local' | 'openrouter' | 'gemini' | None."""
    chosen = os.environ.get("VN_IMPORT_PROVIDER", "").strip().lower()
    has_local = bool(os.environ.get("LOCAL_LLM_MODEL", "").strip() or os.environ.get("LOCAL_LLM_URL", "").strip())
    if chosen == "local" or (not chosen and has_local):
        return "local"
    has_or = bool(os.environ.get("OPENROUTER_API_KEY", "").strip())
    has_gm = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    if chosen == "openrouter":
        return "openrouter" if has_or else None
    if chosen == "gemini":
        return "gemini" if has_gm else None
    return "openrouter" if has_or else "gemini" if has_gm else None


def available() -> bool:
    return provider() is not None


def label(p: str | None = None) -> str:
    p = p or provider()
    if p == "local":
        return f"model trên máy này · {extract_local.configured_model() or 'tự chọn trong LM Studio'}"
    if p == "openrouter":
        return f"OpenRouter · {_or_model()}"
    if p == "gemini":
        return f"Gemini · {os.environ.get('VN_IMPORT_MODEL') or extract_gemini.DEFAULT_MODEL}"
    return ""


def providers() -> list[dict]:
    """Lựa chọn cho giao diện: [{id, title, model, available, note, private}]. Model trên máy luôn được liệt kê (dò
    LM Studio, ~tức thì khi tắt); OpenRouter liệt kê khi có khoá; Gemini khi có khoá."""
    ok, model, note = extract_local.probe()
    out = [{"id": "local", "title": "Model trên máy này", "model": model or "LM Studio", "available": ok, "private": True,
            "note": note or "Ảnh phiếu không rời khỏi máy · khoảng 1–2 phút mỗi phiếu"}]
    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        m = _or_model()
        free, allow = m.endswith(":free"), _flag("OPENROUTER_ALLOW_DATA_COLLECTION")
        note = ("Miễn phí · nhà cung cấp CÓ THỂ dùng dữ liệu phiếu để huấn luyện" if free and allow else
                "Bản miễn phí chỉ chạy khi cho phép dùng dữ liệu (OPENROUTER_ALLOW_DATA_COLLECTION=1)" if free else
                "Trả phí theo lượt · yêu cầu không lưu dữ liệu")
        out.append({"id": "openrouter", "title": "OpenRouter", "model": m, "available": not free or allow,
                    "private": False, "note": note + (" · khoảng 30–60 giây" if not free or allow else "")})
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        out.append({"id": "gemini", "title": "Gemini", "model": os.environ.get("VN_IMPORT_MODEL") or extract_gemini.DEFAULT_MODEL,
                    "available": True, "private": False, "note": "API trả phí của Google · không dùng dữ liệu để huấn luyện"})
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
    if p == "local":
        doc, meta = extract_local.extract(files, model=model)
    elif p == "openrouter":
        doc, meta = extract_openrouter.extract(files, model=model)
    elif p == "gemini":
        doc, meta = extract_gemini.extract(files, model=model)
    else:
        raise ExtractionError("Chưa cấu hình AI đọc phiếu: mở LM Studio (model trên máy), hoặc đặt OPENROUTER_API_KEY / "
                              "GEMINI_API_KEY trong mcp/.env.")
    return doc, {**meta, "via": p}
