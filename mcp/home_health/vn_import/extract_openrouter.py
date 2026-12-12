"""Mode API qua OpenRouter (API kiểu OpenAI): model thị giác đọc ảnh phiếu → ExtractedDocument.

Mặc định `nvidia/nemotron-3.5-super-vl:free`: nhận ẢNH (không nhận PDF) → PDF được đổi sang ảnh từng trang NGAY
TRÊN MÁY bằng pdftoppm (poppler-utils) trước khi gửi. Ép JSON theo lược đồ (response_format json_schema).

Riêng tư: phiếu khám là dữ liệu sức khoẻ. Mặc định yêu cầu OpenRouter CHỈ dùng nhà cung cấp KHÔNG lưu/không dùng
dữ liệu để huấn luyện (provider.data_collection = "deny"). Model miễn phí thường bắt buộc cho phép việc đó → khi ấy
OpenRouter từ chối và app báo rõ; muốn vẫn dùng thì đặt OPENROUTER_ALLOW_DATA_COLLECTION=1 (tự chịu rủi ro).
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import httpx

from .. import sealed
from ..config import env, env_flag
from ..errors import ExtractionError
from .extract_gemini import PROMPT
from .schema import ExtractedDocument

API_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
IMAGE_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_PAGES = 12
MAX_PAYLOAD = 30 * 1024 * 1024
PDF_DPI = 150


def pdf_to_images(pdf: Path, out_dir: Path, dpi: int = PDF_DPI, max_pages: int = MAX_PAGES) -> list[Path]:
    """Mỗi trang PDF → một PNG (pdftoppm, chạy trên máy — file không rời máy ở bước này). File gốc đã mã hoá
    (sealed.py) → giải mã ra out_dir (thư mục tạm, xoá ngay sau khi gửi) cho pdftoppm đọc."""
    import secrets
    tag = f"p-{secrets.token_hex(4)}"
    prefix = out_dir / tag
    blob = pdf.read_bytes()
    if sealed.is_sealed(blob):
        plain = out_dir / f"{tag}.src.pdf"
        sealed.write_atomic(plain, sealed.unseal(blob))
        pdf = plain
    try:
        subprocess.run(["pdftoppm", "-r", str(dpi), "-png", "-l", str(max_pages), str(pdf), str(prefix)],
                       check=True, capture_output=True, timeout=120)
    except FileNotFoundError as exc:
        raise ExtractionError("Đọc PDF cần pdftoppm: sudo apt install poppler-utils (hoặc gửi ảnh JPG/PNG).") from exc
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError(f"Đổi PDF {pdf.name} sang ảnh quá thời gian cho phép.") from exc
    except subprocess.CalledProcessError as exc:
        raise ExtractionError(f"Không đổi được PDF {pdf.name} sang ảnh: {exc.stderr.decode(errors='replace')[:200]}") from exc
    pages = sorted(out_dir.glob(f"{tag}-*.png"))
    if not pages:
        raise ExtractionError(f"PDF {pdf.name} không có trang nào.")
    return pages


def _data_url(path: Path, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(sealed.read(path)).decode()}"


def schema_text() -> str:
    """Lược đồ JSON đưa THẲNG vào lời nhắc. response_format chỉ ép khuôn khi sinh chữ — model KHÔNG nhìn thấy nó:
    đo với nemotron-3.5-super-vl, model đọc đúng cả bảng xét nghiệm nhưng tự đặt tên trường ('results'), bước ép
    khuôn bỏ mất toàn bộ dòng xét nghiệm. (Gemini thì nhận lược đồ qua response_schema.)"""
    return json.dumps(ExtractedDocument.model_json_schema(), ensure_ascii=False, separators=(",", ":"))


def build_content(files: list[Path], tmp: Path) -> list[dict]:
    content: list[dict] = [{"type": "text", "text": (
        "Các ảnh sau là các trang/ảnh của CÙNG MỘT lần khám. Trả về DUY NHẤT một object JSON đúng lược đồ dưới đây: "
        "dùng ĐÚNG tên trường và giá trị enum của lược đồ (vd các dòng xét nghiệm nằm trong `lab_results`, loại "
        "giấy tờ trong `document_kind`), không tự đặt tên trường khác.\n\nLƯỢC ĐỒ JSON:\n" + schema_text())}]
    pages = 0
    for f in files:
        mime = mimetypes.guess_type(f.name)[0] or ""
        if mime == "application/pdf":
            imgs = [(p, "image/png") for p in pdf_to_images(f, tmp)]
        elif mime in IMAGE_MIME:
            imgs = [(f, mime)]
        else:
            raise ExtractionError(f"Định dạng không hỗ trợ: {f.name} ({mime or 'không rõ'}) — dùng PDF/JPG/PNG/WEBP. "
                                  "Ảnh HEIC của iPhone: đổi sang JPG trước.")
        for path, m in imgs:
            pages += 1
            if pages > MAX_PAGES:
                raise ExtractionError(f"Quá {MAX_PAGES} trang/ảnh một lần — tách thành nhiều phiếu.")
            content.append({"type": "image_url", "image_url": {"url": _data_url(path, m)}})
    if sum(len(c.get("image_url", {}).get("url", "")) for c in content) > MAX_PAYLOAD:
        raise ExtractionError("Ảnh quá lớn để gửi (> 30 MB sau mã hoá) — chụp lại độ phân giải thấp hơn.")
    return content


def request_body(model: str, content: list[dict], allow_collection: bool | None = None) -> dict:
    """Thân request /chat/completions kiểu OpenAI — dùng chung cho OpenRouter và model trên máy (LM Studio).
    allow_collection=None: không gửi khối `provider` (chỉ OpenRouter hiểu)."""
    body = {
        "model": model,
        "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": content}],
        "temperature": 0,
        "max_tokens": 16384,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "extracted_document", "strict": False, "schema": ExtractedDocument.model_json_schema()}},
    }
    if allow_collection is not None:
        # require_parameters: chỉ đi tới nhà cung cấp hỗ trợ ép JSON theo lược đồ
        body["provider"] = {"require_parameters": True, "data_collection": "allow" if allow_collection else "deny"}
    return body


def usage_meta(data: dict, model: str, provider: str | None, started: float) -> dict:
    """Thông tin chạy (model, thời gian, token) từ câu trả lời kiểu OpenAI."""
    usage = data.get("usage") or {}
    return {"model": data.get("model") or model, "provider": provider, "seconds": round(time.monotonic() - started, 1),
            "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
            "thinking_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")}


def _error_text(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)[:300]
        if err:
            return str(err)[:300]
        if payload.get("message"):
            return str(payload["message"])[:300]
    return resp.text[:300]


def explain_http_error(status: int, message: str) -> str:
    low = message.lower()
    if status == 401:
        return "OpenRouter từ chối khoá (401) — kiểm tra OPENROUTER_API_KEY trong mcp/.env."
    if status == 402:
        return "Tài khoản OpenRouter hết tín dụng (402)."
    if status == 429:
        return ("OpenRouter giới hạn lượt gọi (429) — model miễn phí có hạn mức theo phút/ngày; thử lại sau ít phút. "
                f"Chi tiết: {message}")
    if status == 404 and ("data policy" in low or "privacy" in low or "no endpoints" in low):
        return ("Không có nhà cung cấp nào chạy model này mà KHÔNG lưu dữ liệu. Phiếu khám là dữ liệu sức khoẻ, nên app "
                "mặc định chặn. Muốn vẫn dùng: đặt OPENROUTER_ALLOW_DATA_COLLECTION=1 trong mcp/.env (và cho phép endpoint "
                "miễn phí ở openrouter.ai/settings/privacy), hoặc chọn model trả phí qua OPENROUTER_MODEL. "
                f"Chi tiết: {message}")
    return f"OpenRouter lỗi HTTP {status}: {message}"


def parse_output(text: str) -> ExtractedDocument:
    """Lấy object JSON từ câu trả lời (có model bọc ```json … ``` dù đã ép lược đồ)."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()   # model suy nghĩ (Qwen3…) chèn khối <think>
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    if not t.startswith("{"):
        start, end = t.find("{"), t.rfind("}")
        t = t[start:end + 1] if start >= 0 and end > start else t
    try:
        return ExtractedDocument.model_validate_json(t)
    except Exception as exc:
        raise ExtractionError(f"Model trả JSON không đúng lược đồ: {str(exc)[:200]}") from exc


def extract(files: list[Path], model: str | None = None, api_key: str | None = None,
            transport: httpx.BaseTransport | None = None) -> tuple[ExtractedDocument, dict]:
    key = api_key or env("OPENROUTER_API_KEY")
    if not key:
        raise ExtractionError("Thiếu OPENROUTER_API_KEY trong mcp/.env.")
    model = model or env("OPENROUTER_MODEL") or DEFAULT_MODEL
    with tempfile.TemporaryDirectory(prefix="hf-pages-") as tmp:   # ảnh trang PDF: xoá ngay sau khi gửi
        os.chmod(tmp, 0o700)
        body = request_body(model, build_content(files, Path(tmp)), env_flag("OPENROUTER_ALLOW_DATA_COLLECTION"))
    started = time.monotonic()
    try:
        with httpx.Client(timeout=240, transport=transport) as client:
            resp = client.post(API_URL, json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        raise ExtractionError(f"Không kết nối được OpenRouter ({exc.__class__.__name__}).") from exc
    if resp.status_code >= 400:
        raise ExtractionError(explain_http_error(resp.status_code, _error_text(resp)))
    data = resp.json()
    if data.get("error"):
        raise ExtractionError(explain_http_error(int((data["error"] or {}).get("code") or 500),
                                                 str((data["error"] or {}).get("message"))[:300]))
    choice = (data.get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content") or ""
    if not text:
        raise ExtractionError(f"Model không trả nội dung (finish={choice.get('finish_reason')}).")
    return parse_output(text), usage_meta(data, model, data.get("provider"), started)

