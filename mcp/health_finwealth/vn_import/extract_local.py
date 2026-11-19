"""Mode API bằng model CHẠY TRÊN MÁY (LM Studio, hoặc server bất kỳ theo chuẩn OpenAI): ảnh phiếu KHÔNG rời khỏi máy.

  LOCAL_LLM_URL    mặc định http://127.0.0.1:1234/v1 (LM Studio → Developer → Start Server)
  LOCAL_LLM_MODEL  bỏ trống = tự chọn model đọc ảnh (loại "vlm") đang nạp trong LM Studio
  LOCAL_LLM_TIMEOUT giây, mặc định 900 — model lớn chạy chia GPU/CPU có thể mất vài phút một phiếu

Dùng chung lời nhắc + lược đồ với OpenRouter (extract_openrouter): lược đồ nằm TRONG lời nhắc, response_format ép khuôn.
"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import httpx

from . import extract_openrouter as orx
from .extract_gemini import PROMPT, ExtractionError
from .schema import ExtractedDocument

DEFAULT_URL = "http://127.0.0.1:1234/v1"


def base_url() -> str:
    return (os.environ.get("LOCAL_LLM_URL", "").strip() or DEFAULT_URL).rstrip("/")


def configured_model() -> str:
    return os.environ.get("LOCAL_LLM_MODEL", "").strip()


def _connect_hint(url: str) -> str:
    return (f"Không kết nối được model trên máy ở {url} — mở LM Studio, nạp một model đọc được ảnh (vd Qwen-VL, Gemma 3) "
            "và bật Developer → Start Server.")


def probe(timeout: float = 1.5, transport: httpx.BaseTransport | None = None) -> tuple[bool, str, str]:
    """Dò nhanh cho giao diện: (dùng được?, model, ghi chú). LM Studio tắt → trả về ngay (cổng từ chối kết nối)."""
    url = base_url()
    root = url[:-3] if url.endswith("/v1") else url
    want = configured_model()
    try:
        with httpx.Client(timeout=timeout, transport=transport) as c:
            r = c.get(f"{root}/api/v0/models")
            if r.status_code == 404:  # server chuẩn OpenAI nhưng không phải LM Studio: chỉ có /v1/models
                ids = [m.get("id") for m in c.get(f"{url}/models").json().get("data") or []]
                model = want or (ids[0] if ids else "")
                return bool(model), model, "" if model else "Server chưa có model nào"
            models = r.json().get("data") or []
    except (httpx.HTTPError, ValueError):
        return False, want, "LM Studio chưa chạy — mở LM Studio, nạp model rồi bật Developer → Start Server"
    if want:
        m = next((x for x in models if x.get("id") == want), None)
        if not m:
            return False, want, f"LM Studio không có model {want}"
        return True, want, "" if m.get("state") == "loaded" else "model chưa nạp — LM Studio sẽ tự nạp, lần đầu chậm hơn"
    vlm = [x for x in models if x.get("type") == "vlm"]
    loaded = [x for x in vlm if x.get("state") == "loaded"]
    if loaded:
        return True, loaded[0]["id"], ""
    if vlm:
        return True, vlm[0]["id"], "model chưa nạp — LM Studio sẽ tự nạp, lần đầu chậm hơn"
    return False, "", "LM Studio chưa có model đọc được ảnh (loại VLM)"


def pick_model(url: str | None = None, transport: httpx.BaseTransport | None = None) -> str:
    """LOCAL_LLM_MODEL, hoặc model đọc ảnh ĐANG NẠP trong LM Studio (API /api/v0/models có cột type = vlm)."""
    if configured_model():
        return configured_model()
    url = url or base_url()
    root = url[:-3] if url.endswith("/v1") else url
    try:
        with httpx.Client(timeout=10, transport=transport) as c:
            models = c.get(f"{root}/api/v0/models").json().get("data") or []
    except (httpx.HTTPError, ValueError) as exc:
        raise ExtractionError(_connect_hint(url) + " (hoặc đặt LOCAL_LLM_MODEL)") from exc
    vlm = [m for m in models if m.get("type") == "vlm"]
    loaded = [m for m in vlm if m.get("state") == "loaded"]
    if loaded or vlm:
        return (loaded or vlm)[0]["id"]
    raise ExtractionError("LM Studio chưa có model đọc được ảnh (loại VLM). Tải một model như Qwen2.5-VL / Qwen3-VL / "
                          "Gemma 3 rồi nạp, hoặc đặt LOCAL_LLM_MODEL.")


def extract(files: list[Path], model: str | None = None,
            transport: httpx.BaseTransport | None = None) -> tuple[ExtractedDocument, dict]:
    url = base_url()
    model = model or pick_model(url, transport)
    with tempfile.TemporaryDirectory(prefix="hf-pages-") as tmp:
        os.chmod(tmp, 0o700)
        content = orx.build_content(files, Path(tmp))
    body = {"model": model, "temperature": 0, "max_tokens": 16384,
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "extracted_document", "strict": False, "schema": ExtractedDocument.model_json_schema()}}}
    timeout = float(os.environ.get("LOCAL_LLM_TIMEOUT", "").strip() or 900)
    started = time.monotonic()
    try:
        with httpx.Client(timeout=timeout, transport=transport) as c:
            resp = c.post(f"{url}/chat/completions", json=body,
                          headers={"Authorization": f"Bearer {os.environ.get('LOCAL_LLM_KEY', 'lm-studio')}"})
    except httpx.TimeoutException as exc:
        raise ExtractionError(f"Model trên máy chạy quá {timeout:.0f} giây — tăng LOCAL_LLM_TIMEOUT hoặc dùng model nhỏ hơn.") from exc
    except httpx.HTTPError as exc:
        raise ExtractionError(_connect_hint(url)) from exc
    if resp.status_code >= 400:
        raise ExtractionError(f"Model trên máy lỗi HTTP {resp.status_code}: {orx._error_text(resp)}")
    data = resp.json()
    choice = (data.get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content") or ""
    if not text:
        raise ExtractionError(f"Model trên máy không trả nội dung (finish={choice.get('finish_reason')}).")
    if choice.get("finish_reason") == "length":
        raise ExtractionError("Model trên máy dừng giữa chừng vì hết độ dài trả lời — phiếu quá dài, tách thành nhiều ảnh.")
    doc = orx.parse_output(text)
    usage = data.get("usage") or {}
    return doc, {"model": data.get("model") or model, "provider": "máy này", "seconds": round(time.monotonic() - started, 1),
                 "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                 "thinking_tokens": None}
