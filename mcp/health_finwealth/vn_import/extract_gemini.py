"""Mode API: Gemini đọc ảnh/PDF phiếu → ExtractedDocument.

Tham số theo phép đo của Finwealth (data_source/resolution_extractor.py, 06/11/2026): đọc SỐ từ PDF scan
dùng `gemini-3.5-flash-lite` + suy nghĩ `medium`, temperature 0, ép `response_schema`. ĐỪNG tắt suy nghĩ:
3.5-flash-lite trả 400 với budget 0, và 2.x khi tắt suy nghĩ để trống số.
"""
from __future__ import annotations

import io
import mimetypes
import time
import warnings
from pathlib import Path

from .. import sealed
from ..config import env
from ..errors import ExtractionError
from .schema import ExtractedDocument

DEFAULT_MODEL = "gemini-3.5-flash-lite"
INLINE_LIMIT = 18 * 1024 * 1024
MIME_OK = {"application/pdf", "image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}

PROMPT = """\
Bạn đọc giấy tờ y tế Việt Nam (phiếu xét nghiệm, đơn thuốc, phiếu khám, giấy ra viện, siêu âm…).
Các trang/ảnh đính kèm là CÙNG MỘT lần khám. Trích dữ liệu theo đúng lược đồ JSON.

Quy tắc bắt buộc:
1. Chép NGUYÊN VĂN số liệu như trên giấy: giữ dấu phẩy/chấm thập phân, dấu < >, không làm tròn, không đổi đơn vị.
2. Lấy ĐỦ mọi dòng xét nghiệm, kể cả dòng bình thường. Không bỏ dòng nào.
3. Chỗ mờ / không chắc: KHÔNG đoán — để null và ghi vào `unreadable_notes`.
4. `flag` chỉ điền khi giấy có đánh dấu (H, L, ↑, ↓, *, in đậm/đỏ). Không tự so với ngưỡng.
5. Mã ICD-10 chỉ điền khi giấy GHI SẴN. Mã LOINC chỉ điền khi chắc chắn.
6. Ngày dạng YYYY-MM-DD (giấy VN ghi ngày/tháng/năm: 05/03/2026 là ngày 5 tháng 3).
   `document_date` hay bị sót, hãy dò KỸ trước khi để null. Trên giấy VN, ngày của phiếu thường nằm ở CUỐI trang,
   ngay TRÊN chỗ ký tên của bác sĩ / người đọc kết quả, dạng "…, ngày 05 tháng 03 năm 2026" hoặc
   "TP.HCM, 05/03/2026" (có thể viết tay hoặc lẫn với con dấu). Thứ tự dò: dòng ngày ở chỗ ký → "Ngày trả kết quả" /
   "Ngày khám" / "Ngày kê đơn" / "Ngày chụp/thực hiện" → ngày in ở đầu phiếu. KHÔNG lấy ngày sinh, ngày hẹn tái khám,
   hạn thẻ BHYT hay ngày in trang làm ngày phiếu. Nhiều trang có ngày khác nhau → lấy ngày ký kết quả của trang chính.
7. Không thêm lời khuyên, không diễn giải.
8. `situation`, `symptoms` chỉ điền điều giấy có ghi. `doctor_notes` luôn để null (dành cho người nhà thuật lại);
   lời dặn in hoặc viết tay trên giấy ghi vào `conclusion`.
"""


def _thinking_config(model: str):
    from google.genai import types

    name = model.lower().rsplit("/", 1)[-1]
    if name.startswith("gemini-2"):
        return types.ThinkingConfig(thinking_budget=1024)
    with warnings.catch_warnings():  # SDK 1.52 chưa biết "medium" nhưng vẫn gửi đúng (đo ở Finwealth)
        warnings.filterwarnings("ignore", message=".*is not a valid ThinkingLevel")
        return types.ThinkingConfig(thinking_level="medium")


def extract(files: list[Path], model: str | None = None, api_key: str | None = None) -> tuple[ExtractedDocument, dict]:
    from google import genai
    from google.genai import types

    key = api_key or env("GEMINI_API_KEY") or env("GOOGLE_API_KEY")
    if not key:
        raise ExtractionError("Thiếu GEMINI_API_KEY trong mcp/.env (mode API cần khoá Gemini).")
    model = model or env("VN_IMPORT_MODEL") or DEFAULT_MODEL
    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=180_000))

    parts, uploaded = [], []
    try:
        for f in files:
            mime = mimetypes.guess_type(f.name)[0] or ""
            if mime not in MIME_OK:
                raise ExtractionError(f"Định dạng không hỗ trợ: {f.name} ({mime or 'không rõ'}) — dùng PDF/JPG/PNG/WEBP/HEIC")
            data = sealed.read(f)                 # file gốc đã mã hoá trên đĩa → gửi nội dung gốc
            if len(data) > INLINE_LIMIT:
                up = client.files.upload(file=io.BytesIO(data), config=types.UploadFileConfig(mime_type=mime))
                uploaded.append(up)
                parts.append(up)
            else:
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        started = time.monotonic()
        resp = client.models.generate_content(
            model=model,
            contents=[*parts, PROMPT],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ExtractedDocument,
                temperature=0,
                max_output_tokens=16384,
                thinking_config=_thinking_config(model),
            ),
        )
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"Gemini lỗi: {str(exc)[:300]}") from exc
    finally:
        for up in uploaded:
            try:
                client.files.delete(name=up.name)
            except Exception:  # file tạm tự hết hạn sau 48h
                pass

    doc = getattr(resp, "parsed", None)
    if doc is None:
        try:
            doc = ExtractedDocument.model_validate_json(resp.text or "")
        except Exception as exc:
            finish = getattr((resp.candidates or [None])[0], "finish_reason", None)
            raise ExtractionError(f"Gemini trả JSON không hợp lệ (finish={finish})") from exc
    usage = getattr(resp, "usage_metadata", None)
    meta = {"model": model, "seconds": round(time.monotonic() - started, 1),
            "input_tokens": getattr(usage, "prompt_token_count", None),
            "output_tokens": getattr(usage, "candidates_token_count", None),
            "thinking_tokens": getattr(usage, "thoughts_token_count", None)}
    return doc, meta
