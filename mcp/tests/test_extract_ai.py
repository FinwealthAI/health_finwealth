"""AI đọc phiếu qua OpenRouter: chọn nhà cung cấp, payload (ảnh, PDF → ảnh, ép lược đồ, CHẶN lưu dữ liệu mặc định),
đọc câu trả lời, và thông báo lỗi dễ hiểu. Không gọi mạng (httpx.MockTransport)."""
import json
import shutil

import httpx
import pytest

from home_health.vn_import.schema import ExtractedDocument

from home_health.vn_import import extract_ai, extract_openrouter as orx


@pytest.fixture(autouse=True)
def _chon_nha_cung_cap_kieu_cu(monkeypatch):
    """Các test ở đây thử cách chọn nhà cung cấp khi KHÔNG đặt IMAGE_MODE (bỏ trống). Bản chia sẻ coi bỏ trống là local;
    IMAGE_MODE có test riêng ở test_image_mode.py."""
    from home_health import config
    monkeypatch.setattr(config, "IMAGE_MODE_DEFAULT", "")


DOC_JSON = {"document_kind": "xet_nghiem", "document_date": "2026-11-12",
            "patient": {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"},
            "lab_results": [{"name": "Glucose", "value": "8,4", "unit": "mmol/L", "reference_range": "3,9 - 6,4"}]}
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def tiny_pdf(pages: int = 2) -> bytes:
    kids = " ".join(f"{3 + i} 0 R" for i in range(pages))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>"]
    objs += ["<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>"] * pages
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj {o} endobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


@pytest.fixture
def keys(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "VN_IMPORT_PROVIDER", "OPENROUTER_MODEL",
              "OPENROUTER_ALLOW_DATA_COLLECTION"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_provider_selection(keys):
    assert extract_ai.provider() is None and not extract_ai.available()
    keys.setenv("GEMINI_API_KEY", "g")
    assert extract_ai.provider() == "gemini"
    keys.setenv("OPENROUTER_API_KEY", "o")
    assert extract_ai.provider() == "openrouter"                       # có khoá OpenRouter → ưu tiên
    assert extract_ai.label() == "OpenRouter · nvidia/nemotron-3.5-super-vl:free"
    keys.setenv("VN_IMPORT_PROVIDER", "gemini")
    assert extract_ai.provider() == "gemini"
    keys.delenv("GEMINI_API_KEY")
    assert extract_ai.provider() is None                               # ép gemini mà thiếu khoá → không đoán bừa
    with pytest.raises(extract_ai.ExtractionError):
        extract_ai.extract([])


def _capture(response: dict | None = None, status: int = 200):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(status, json=response if response is not None else {
            "model": "nvidia/nemotron-3.5-super-vl:free", "provider": "Nvidia",
            "choices": [{"message": {"content": "```json\n" + json.dumps(DOC_JSON, ensure_ascii=False) + "\n```"}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 300}})
    return seen, httpx.MockTransport(handler)


def test_images_sent_as_data_urls_with_schema_and_no_data_collection(keys, tmp_path):
    keys.setenv("OPENROUTER_API_KEY", "sk-test")
    img = tmp_path / "phieu.png"
    img.write_bytes(PNG)
    seen, transport = _capture()
    doc, meta = orx.extract([img], transport=transport)
    body = seen["body"]
    assert seen["auth"] == "Bearer sk-test" and body["model"] == "nvidia/nemotron-3.5-super-vl:free"
    assert body["provider"]["data_collection"] == "deny" and body["provider"]["require_parameters"] is True
    assert body["response_format"]["type"] == "json_schema" and "lab_results" in json.dumps(body["response_format"])
    imgs = [c for c in body["messages"][1]["content"] if c["type"] == "image_url"]
    assert len(imgs) == 1 and imgs[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert body["temperature"] == 0 and "NGUYÊN VĂN" in body["messages"][0]["content"]
    # lược đồ phải nằm TRONG lời nhắc: response_format chỉ ép khuôn, model không thấy → tự đặt tên trường, mất dòng XN
    prompt = body["messages"][1]["content"][0]["text"]
    assert '"lab_results"' in prompt and '"reference_range"' in prompt and "xet_nghiem" in prompt
    assert doc.lab_results[0].value == "8,4" and meta["input_tokens"] == 1200        # bóc được JSON bọc ```json
    keys.setenv("OPENROUTER_ALLOW_DATA_COLLECTION", "1")
    seen, transport = _capture()
    orx.extract([img], transport=transport)
    assert seen["body"]["provider"]["data_collection"] == "allow"                     # chỉ khi người dùng bật


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="cần poppler-utils")
def test_pdf_pages_become_images_and_temp_files_are_removed(keys, tmp_path, monkeypatch):
    keys.setenv("OPENROUTER_API_KEY", "sk-test")
    pdf = tmp_path / "ket qua.pdf"
    pdf.write_bytes(tiny_pdf(2))
    made = []
    real = orx.pdf_to_images
    monkeypatch.setattr(orx, "pdf_to_images", lambda f, d, **kw: made.extend(real(f, d, **kw)) or made)
    seen, transport = _capture()
    orx.extract([pdf], transport=transport)
    imgs = [c for c in seen["body"]["messages"][1]["content"] if c["type"] == "image_url"]
    assert len(imgs) == 2 and all(c["image_url"]["url"].startswith("data:image/png;base64,") for c in imgs)
    assert made and not any(p.exists() for p in made)                                # ảnh trang đã xoá


def test_rejects_unsupported_files_and_missing_key(keys, tmp_path):
    heic = tmp_path / "a.heic"
    heic.write_bytes(b"x")
    keys.setenv("OPENROUTER_API_KEY", "k")
    with pytest.raises(orx.ExtractionError, match="HEIC"):
        orx.extract([heic], transport=_capture()[1])
    keys.delenv("OPENROUTER_API_KEY")
    with pytest.raises(orx.ExtractionError, match="OPENROUTER_API_KEY"):
        orx.extract([heic])


@pytest.mark.parametrize("status,message,expect", [
    (404, "No endpoints found matching your data policy", "OPENROUTER_ALLOW_DATA_COLLECTION"),
    (429, "Rate limit exceeded: free-models-per-day", "giới hạn lượt gọi"),
    (401, "No auth credentials found", "kiểm tra OPENROUTER_API_KEY"),
    (402, "Insufficient credits", "hết tín dụng"),
])
def test_http_errors_are_explained(keys, tmp_path, status, message, expect):
    keys.setenv("OPENROUTER_API_KEY", "k")
    img = tmp_path / "a.png"
    img.write_bytes(PNG)
    _, transport = _capture({"error": {"code": status, "message": message}}, status=status)
    with pytest.raises(orx.ExtractionError, match=expect):
        orx.extract([img], transport=transport)


def test_bad_model_output_is_reported(keys, tmp_path):
    keys.setenv("OPENROUTER_API_KEY", "k")
    img = tmp_path / "a.png"
    img.write_bytes(PNG)
    _, transport = _capture({"choices": [{"message": {"content": "Xin lỗi, tôi không đọc được."}}]})
    with pytest.raises(orx.ExtractionError, match="lược đồ"):
        orx.extract([img], transport=transport)
    assert orx.parse_output('Kết quả: {"document_kind": "khac", "patient": {"name": "A"}} hết.').document_kind == "khac"


def test_manual_draft_can_be_read_by_ai_from_review_page(keys, tmp_path, monkeypatch):
    """Phiếu đã tạo ở chế độ nhập tay (trang mở trước khi có khoá AI, hoặc chọn 'Không dùng AI') vẫn gọi AI đọc được,
    với AI người dùng chọn; AI lỗi lúc tải lên thì ảnh vẫn được giữ trong bản nháp."""
    from starlette.testclient import TestClient

    from home_health import ledger
    from home_health.config import Settings
    from home_health.store import users
    from home_health.vn_import import extract_local, importer
    from home_health.vn_import.schema import ExtractedDocument, PatientOnDocument
    from home_health.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    lm = {"up": False}   # KHÔNG dò LM Studio thật trên máy chạy test
    monkeypatch.setattr(extract_local, "probe", lambda *a, **k: (True, "qwen/qwen3.6-35b-a3b", "") if lm["up"]
                        else (False, "", "LM Studio chưa chạy"))
    with ledger.connect() as conn:
        users.create(conn, "nha_a", "matkhau-a1", role="admin")
    img = tmp_path / "phieu.png"
    img.write_bytes(PNG)
    member = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}
    draft = importer.create_draft(ExtractedDocument(document_kind="khac", patient=PatientOnDocument(name=member["name"])),
                                  member, [img], mode="tay", owner="nha_a")
    settings = Settings(http_host="testserver", http_port=80,
                        mcp_auth_token="t", allowed_hosts=["testserver"], mcp_owner="nha_a")
    client = TestClient(appmod.build(settings), base_url="http://testserver")
    client.post("/dang-nhap", data={"username": "nha_a", "password": "matkhau-a1"})
    url = f"/nhap-phieu/{draft['id']}"
    page = client.get(url).text
    assert "Đọc bằng AI đã chọn" not in page and "Chưa có AI nào dùng được" in page   # chưa có AI → chỉ hướng dẫn
    keys.setenv("OPENROUTER_API_KEY", "k")
    keys.setenv("OPENROUTER_ALLOW_DATA_COLLECTION", "1")
    lm["up"] = True
    page = client.get(url).text
    assert "Để AI đọc phiếu này" in page and "Đọc bằng AI đã chọn" in page
    assert 'value="local"' in page and 'value="openrouter"' in page and "Riêng tư" in page
    seen = {}

    def fake_extract(files, model=None, provider_id=None):
        seen["files"], seen["via"] = [f.name for f in files], provider_id
        return ExtractedDocument.model_validate(DOC_JSON), {"model": "qwen/qwen3.6-35b-a3b", "seconds": 12.3, "via": provider_id}
    monkeypatch.setattr(extract_ai, "extract", fake_extract)
    r = client.post(url, data={"action": "ai", "ai": "local"}, follow_redirects=False)
    assert r.status_code == 303 and seen == {"files": ["phieu.png"], "via": "local"}
    assert r.cookies.get("hf_ai") == "local"                                             # nhớ lựa chọn
    d = importer.load_draft(draft["id"], "nha_a")
    assert d["mode"] == "api" and d["meta"]["seconds"] == 12.3 and d["document"]["lab_results"][0]["value"] == "8,4"
    page = client.get(url).text
    assert "AI đã đọc phiếu này" in page and "model trên máy" in page and "12.3 giây" in page
    assert "Đọc lại bằng AI khác" in page

    def broken(files, model=None, provider_id=None):
        raise extract_ai.ExtractionError("OpenRouter giới hạn lượt gọi (429)")
    monkeypatch.setattr(extract_ai, "extract", broken)
    r = client.post(url, data={"action": "ai", "ai": "openrouter"})
    assert r.status_code == 200 and "giới hạn lượt gọi" in r.text                       # lỗi AI hiện ngay trên trang soát
    assert importer.load_draft(draft["id"], "nha_a")["document"]["lab_results"]          # bản nháp không bị xoá trắng

    # tải phiếu MỚI mà AI lỗi (LM Studio vừa tắt…) → vẫn có bản nháp giữ ảnh, lỗi hiện trên trang soát
    def down(files, model=None, provider_id=None):
        raise extract_ai.ExtractionError("LM Studio chưa chạy — mở LM Studio")
    monkeypatch.setattr(extract_ai, "extract", down)
    r = client.post("/nhap-phieu", data={"member": "__new__", "new_name": "Trần Thị Mai", "ai": "local"},
                    files={"files": ("p.png", PNG, "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert "chưa đọc được phiếu" in page and "LM Studio chưa chạy" in page and "Ảnh vẫn được giữ" in page

    # «Tự nhận theo phiếu»: không chọn người, AI đọc tên trên phiếu → chưa có ai khớp → gợi ý người mới để soát
    def reads_vinh(files, model=None, provider_id=None):
        return ExtractedDocument.model_validate({"document_kind": "xet_nghiem", "document_date": "2026-11-03",
                                                 "patient": {"name": "TRAN TN BINH", "birth_date": "1961-04-21",
                                                             "gender": "male"}}), {"model": "m", "seconds": 1}
    monkeypatch.setattr(extract_ai, "extract", reads_vinh)
    r = client.post("/nhap-phieu", data={"member": "__auto__", "ai": "none"},
                    files={"files": ("p.png", PNG, "image/png")}, follow_redirects=False)
    assert r.status_code == 400 and "Tự nhận người bệnh cần" in r.text                  # tự nhận mà không có AI → báo rõ
    r = client.post("/nhap-phieu", data={"member": "__auto__", "ai": "local"},
                    files={"files": ("p2.png", PNG + b"2", "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    d = importer.load_draft(r.headers["location"].rsplit("/", 1)[-1], "nha_a")
    assert d["member"]["auto"] and d["member"]["existing"] is False
    assert d["member"]["name"] == "Tran Tn Binh" and d["member"]["birth_date"] == "1961-04-21"
    assert any("NGƯỜI MỚI" in w["message"] for w in d["warnings"])
    page = client.get(r.headers["location"]).text
    assert "Duyệt phiếu của Tran Tn Binh" in page and "Tự nhận theo tên trên phiếu" in page
    assert not [w for w in d["warnings"] if w["level"] == "nghiem_trong" and "thành viên" in w["message"]]  # chỉ nhắc, không chặn


def test_provider_options_and_default_choice(keys, monkeypatch):
    from home_health.vn_import import extract_local
    monkeypatch.setattr(extract_local, "probe", lambda *a, **k: (False, "", "LM Studio chưa chạy"))
    keys.setenv("OPENROUTER_API_KEY", "k")
    opts = extract_ai.providers()
    assert [(o["id"], o["available"]) for o in opts] == [("local", False), ("openrouter", False)]   # :free chưa cho phép
    assert "OPENROUTER_ALLOW_DATA_COLLECTION" in opts[1]["note"]
    keys.setenv("OPENROUTER_ALLOW_DATA_COLLECTION", "1")
    monkeypatch.setattr(extract_local, "probe", lambda *a, **k: (True, "qwen/qwen3.6-35b-a3b", ""))
    opts = extract_ai.providers()
    assert [o["available"] for o in opts] == [True, True] and "CÓ THỂ" in opts[1]["note"] and opts[0]["private"]
    assert extract_ai.default_choice(opts, "local") == "local"                           # nhớ lần trước
    assert extract_ai.default_choice(opts, "none") == "none"
    assert extract_ai.default_choice(opts, "gemini") == "local"                          # lần trước không còn → riêng tư trước
    assert extract_ai.default_choice(opts, None) == "local"
    assert extract_ai.default_choice([{"id": "local", "available": False, "private": True},
                                      {"id": "openrouter", "available": True}], None) == "openrouter"   # máy tắt → theo cấu hình
    assert extract_ai.default_choice([{"id": "local", "available": False}], None) == "none"


# ------------------------------------------------------------------ model trên máy (LM Studio) + làm sạch định dạng
from home_health.vn_import import extract_local, tidy as tidy_mod  # noqa: E402
from home_health.vn_import.schema import ExtractedDocument  # noqa: E402


def test_tidy_vietnamese_dates_and_flags_stuck_to_values():
    doc = ExtractedDocument.model_validate({
        "document_kind": "xet_nghiem", "document_date": "03/11/2026", "follow_up_date": "2026/12/01",
        "patient": {"name": "Trần Tấn Bình", "birth_date": "21/04/1961"},
        "lab_results": [{"name": "Glucose", "value": "8,4 H"}, {"name": "Kali", "value": "3.22 L"},
                        {"name": "TG", "value": "264 ↑", "flag": "bat_thuong"}, {"name": "CRP", "value": "< 5"},
                        {"name": "HIV", "value": "Âm tính"}, {"name": "HbA1c", "value": "7,6"}]})
    t = tidy_mod.tidy(doc)
    assert (t.document_date, t.follow_up_date, t.patient.birth_date) == ("2026-11-03", "2026-12-01", "1961-04-21")
    assert [(r.value, r.flag) for r in t.lab_results] == [("8,4", "cao"), ("3.22", "thap"), ("264", "bat_thuong"),
                                                          ("< 5", None), ("Âm tính", None), ("7,6", None)]
    assert doc.lab_results[0].value == "8,4 H"                                      # không sửa bản gốc
    assert tidy_mod.iso_date("31/02/2026") == "31/02/2026" and tidy_mod.iso_date("1961") == "1961"   # sai/thiếu → để kiểm tra báo


def test_vietnamese_birth_date_no_longer_blocks_as_wrong_member(tmp_path, monkeypatch):
    from home_health.vn_import import importer
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    doc = ExtractedDocument.model_validate({"document_kind": "xet_nghiem", "document_date": "03/11/2026",
                                            "patient": {"name": "TRAN TÂN BINH", "birth_date": "21/04/1961"},
                                            "lab_results": [{"name": "Glucose", "value": "97.2", "unit": "mg/dl"}]})
    d = importer.create_draft(doc, {"name": "Trần Tấn Bình", "birth_date": "1961-04-21"}, [], mode="api", owner="a")
    assert not [w for w in d["warnings"] if w["level"] == "nghiem_trong"], d["warnings"]
    assert d["document"]["patient"]["birth_date"] == "1961-04-21"


def _lmstudio(content: str, models=None, finish="stop", seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v0/models":
            return httpx.Response(200, json={"data": models if models is not None else [
                {"id": "text-embedding-x", "type": "embeddings", "state": "loaded"},
                {"id": "qwen/qwen3.6-35b-a3b", "type": "vlm", "state": "loaded"}]})
        if seen is not None:
            seen["body"] = json.loads(request.content)
            seen["url"] = str(request.url)
        return httpx.Response(200, json={"model": "qwen/qwen3.6-35b-a3b", "usage": {"prompt_tokens": 3995},
                                         "choices": [{"finish_reason": finish, "message": {"content": content}}]})
    return httpx.MockTransport(handler)


def test_local_provider_picks_loaded_vision_model_and_never_sends_provider_fields(keys, tmp_path):
    for k in ("LOCAL_LLM_URL", "LOCAL_LLM_MODEL", "LOCAL_LLM_REASONING_EFFORT"):
        keys.delenv(k, raising=False)
    keys.setenv("OPENROUTER_API_KEY", "o")
    assert extract_ai.provider() == "openrouter"
    keys.setenv("VN_IMPORT_PROVIDER", "local")
    assert extract_ai.provider() == "local" and "trên máy" in extract_ai.label()
    keys.delenv("VN_IMPORT_PROVIDER")
    keys.setenv("LOCAL_LLM_MODEL", "qwen/qwen3.6-35b-a3b")
    assert extract_ai.provider() == "local"                                         # có cấu hình local → ưu tiên (riêng tư)
    keys.delenv("LOCAL_LLM_MODEL")
    img = tmp_path / "a.png"
    img.write_bytes(PNG)
    seen = {}
    doc, meta = extract_local.extract([img], transport=_lmstudio(
        "<think>đọc bảng…</think>" + json.dumps(DOC_JSON, ensure_ascii=False), seen=seen))
    assert seen["url"] == "http://127.0.0.1:1234/v1/chat/completions"
    assert seen["body"]["model"] == "qwen/qwen3.6-35b-a3b" and "provider" not in seen["body"]   # tự chọn VLM đang nạp
    assert seen["body"]["reasoning_effort"] == "none"
    assert '"lab_results"' in seen["body"]["messages"][1]["content"][0]["text"]                 # lược đồ trong lời nhắc
    assert doc.lab_results[0].value == "8,4" and meta["provider"] == "máy này"                 # bỏ khối <think>

    keys.setenv("LOCAL_LLM_REASONING_EFFORT", "auto")
    seen_auto = {}
    extract_local.extract([img], transport=_lmstudio(json.dumps(DOC_JSON, ensure_ascii=False), seen=seen_auto))
    assert "reasoning_effort" not in seen_auto["body"]


def test_local_provider_errors_are_explained(keys, tmp_path):
    for k in ("LOCAL_LLM_URL", "LOCAL_LLM_MODEL", "LOCAL_LLM_REASONING_EFFORT"):
        keys.delenv(k, raising=False)
    img = tmp_path / "a.png"
    img.write_bytes(PNG)
    with pytest.raises(orx.ExtractionError, match="chưa có model đọc được ảnh"):
        extract_local.extract([img], transport=_lmstudio("{}", models=[{"id": "emb", "type": "embeddings"}]))
    with pytest.raises(orx.ExtractionError, match="hết độ dài"):
        extract_local.extract([img], transport=_lmstudio('{"document_kind"', finish="length"))

    def lm_str_error(request):
        if request.url.path == "/api/v0/models":
            return httpx.Response(200, json={"data": [{"id": "qwen/qwen4-35b-a3b", "type": "vlm", "state": "loaded"}]})
        return httpx.Response(500, json={"error": "Conflicting thinking settings"})

    with pytest.raises(orx.ExtractionError, match="HTTP 500: Conflicting thinking settings"):
        extract_local.extract([img], transport=httpx.MockTransport(lm_str_error))

    def down(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(orx.ExtractionError, match="Start Server"):
        extract_local.extract([img], transport=httpx.MockTransport(down))
