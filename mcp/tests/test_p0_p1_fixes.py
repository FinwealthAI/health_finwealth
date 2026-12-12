"""Kiểm thử hồi quy cho các lỗi P0 (an toàn y khoa, dữ liệu, crash) và P1 (bảo mật, phân quyền, tiền/xét nghiệm)."""
from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from health_finwealth import analytes, compact, conditions, labvalues, ledger, sealed
from health_finwealth.config import Settings
from health_finwealth.records import HealthRecords
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore
from health_finwealth.vn_import import extract_openrouter, importer, validate
from health_finwealth.vn_import.fhir import build_bundle
from health_finwealth.vn_import.schema import ExtractedDocument
from health_finwealth.web import app as appmod
from health_finwealth.web import health_view
from tests.test_finwealth_costs import make_db as make_fw_db
from health_finwealth import finwealth
from tests.test_viewer_access import app, family, login, make_viewer  # noqa: F401 (fixture)

run = asyncio.run
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


# ------------------------------------------------------------------ P0.1: trang Dinh dưỡng không 500 với sữa mẹ thiếu số cữ
def test_p0_1_nutrition_breast_milk_ml_without_times_does_not_500(family):
    admin = login(app(), "nha", "matkhau-nha1")
    mid = family["be"]["id"]
    r = admin.post(f"/thanh-vien/{mid}/dinh-duong", follow_redirects=False, data={
        "since": "2026-11-20", "milk_name_0": "Sữa mẹ vắt", "milk_kind_0": "sua_me",
        "milk_ml_0": "120", "milk_times_0": "", "main_meals": "2",
    })
    assert r.status_code == 303
    page = admin.get(f"/thanh-vien/{mid}/dinh-duong")
    assert page.status_code == 200
    assert "Sữa mẹ vắt" in page.text and "120 ml/cữ" in page.text


# ------------------------------------------------------------------ P0.2: hết phiên trả 401 cho fetch (không báo uống thuốc ảo)
def test_p0_2_expired_session_fetch_returns_401_and_js_checks_204(family):
    asgi = app()
    anon = TestClient(asgi, base_url="http://testserver")
    r_dose = anon.post("/nhac-thuoc/uong", data={"rid": "1", "day": "2026-11-27", "slot": "08:00", "on": "1"},
                       headers={"X-Requested-With": "fetch"}, follow_redirects=False)
    assert r_dose.status_code == 401
    r_dash = anon.post("/bang-dieu-khien", data={"action": "reorder", "order": "a,b"},
                       headers={"X-Requested-With": "fetch"}, follow_redirects=False)
    assert r_dash.status_code == 401
    # trình duyệt thường (không phải fetch) vẫn chuyển hướng tới /dang-nhap
    r_html = anon.get("/nhac-thuoc", follow_redirects=False)
    assert r_html.status_code == 303 and r_html.headers["location"].startswith("/dang-nhap")
    js = (Path(appmod.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert "r.redirected || r.status !== 204" in js
    assert "dataset.inflight" in js and "dataset.wasLate" in js


# ------------------------------------------------------------------ P0.3: giữ nguyên comparator (< / >) từ FHIR tới UI & biểu đồ
def test_p0_3_comparator_preserved_across_fhir_compact_labvalues_and_charts():
    member = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}
    doc = ExtractedDocument.model_validate({
        "document_kind": "xet_nghiem", "document_date": "2026-11-12",
        "patient": {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"},
        "lab_results": [
            {"name": "HBV DNA (Quant)", "value": "< 20", "unit": "IU/mL", "reference_range": "< 20"},
            {"name": "CRP", "value": "< 0,5", "unit": "mg/L", "reference_range": "0,5 - 5,0", "flag": "thap"},
            {"name": "AFP", "value": "> 1000", "unit": "ng/mL", "reference_range": "0 - 1000", "flag": "cao"},
        ],
    })
    norm = validate.normalize(doc, member, today=date(2026, 11, 20))
    assert not any("lại ra N" in w.message for w in norm.warnings)
    bundle = build_bundle(doc, norm, member, today=date(2026, 11, 20))
    obs_raw = [e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Observation"]
    rows = [{"source_id": "s1", "source_resource_id": r["id"], "sort_date": "2026-11-12", "resource_raw": r}
            for r in obs_raw]
    compacts = {compact.observation(r)["name"]: compact.observation(r) for r in rows}
    hbv = compacts["HBV DNA (Quant)"]
    assert hbv["value"] == {"value": 20.0, "unit": "IU/mL", "comparator": "<"}
    assert labvalues.value_text(hbv["value"]) == "< 20 IU/mL"
    assert analytes.undetected(hbv) is True

    # HBV-DNA < 20 IU/mL vẽ xuống hàng KPH (below=True, num=None) trên trục log
    class _Rec(HealthRecords):
        async def rows(self, m, resource_type, where=None, max_rows=2000):
            return rows + [{
                "source_id": "s0", "source_resource_id": "o0", "sort_date": "2025-07-14",
                "resource_raw": {"resourceType": "Observation", "id": "o0", "code": {"text": "HBV DNA (Quant)"},
                                 "valueQuantity": {"value": 4722430, "unit": "IU/mL"}},
            }]

    hist = run(health_view.lab_history(_Rec(None), {"id": "m1", "name": "Bình", "gender": "male", "source_ids": ["s1"]}))
    hbv_g = next(g for g in hist if g["key"] == "hbv-dna")
    latest = hbv_g["points"][-1]
    assert latest["value"] == "< 20 IU/mL" and latest["below"] is True and latest["num"] is None

    # outside() xét comparator
    assert labvalues.outside(20.0, None, 20.0, "<") == "normal"
    assert labvalues.outside(0.5, 0.5, 5.0, "<") == "low"
    assert labvalues.outside(1000.0, 0.0, 1000.0, ">") == "high"
    assert labvalues.outside(100.0, None, 50.0, "<") is None


# ------------------------------------------------------------------ P0.4: conditions.NOT_DISEASE không nuốt bệnh thật
def test_p0_4_conditions_keeps_confirmed_diagnoses_with_negative_or_risk_qualifiers():
    confirmed = [
        ("Viêm gan B mạn HBeAg âm tính", ["B18.1"], "viem_gan_b"),
        ("Viêm gan B mạn HBeAg âm tính", [], "viem_gan_b"),
        ("Ung thư vú thụ thể nội tiết âm tính", ["C50.9"], "ung_thu"),
        ("Ung thư vú thụ thể nội tiết âm tính", [], "ung_thu"),
        ("Lao phổi AFB âm tính", ["A15.0"], "lao"),
        ("Lao phổi AFB âm tính", [], "lao"),
        ("Tăng huyết áp nguy cơ tim mạch cao", ["I10"], "tha"),
        ("Tăng huyết áp nguy cơ tim mạch cao", [], "tha"),
        ("Rung nhĩ nguy cơ đột quỵ cao", ["I48"], "rung_nhi"),
    ]
    for name, codes, expected in confirmed:
        got = conditions.classify(name, codes)
        assert got is not None and got.key == expected, (name, codes, got)

    # vẫn loại đúng các dòng không phải bệnh & không nhận nhầm mã không phải ICD / viết tắt "k" = không
    for name, codes in [
        ("Tầm soát ung thư cổ tử cung", ["Z12.4"]),
        ("U lành tính tuyến giáp", []),
        ("Nguy cơ tiền sản giật < 34 tuần", []),
        ("HBsAg âm tính", []),
        ("Phân k máu", []),
        ("C-reactive protein tăng", ["C-REACTIVE"]),
    ]:
        assert conditions.classify(name, codes) is None, (name, codes)


# ------------------------------------------------------------------ P0.5: names_match không trộn nhầm người thân
def test_p0_5_names_match_blocks_distinct_vietnamese_names_and_partial_surnames():
    # thiếu tên gọi hoặc hai tên khác nhau → phải CHẶN kể cả khi lenient=True
    for a, b in [
        ("Nguyễn", "Nguyễn Văn Bình"),
        ("Nguyễn Văn", "Nguyễn Văn Bình"),
        ("Nguyễn Văn An", "Nguyễn Văn Anh"),
        ("Nguyễn Thị Thanh Hà", "Nguyễn Thị Thanh Hải"),
        ("Nguyễn Văn Hùng", "Nguyễn Văn Dũng"),
        ("Trần Thị Lan", "Trần Thị Lam"),
        ("Lê Văn Minh", "Lê Văn Mạnh"),
    ]:
        assert not validate.names_match(a, b, lenient=False), (a, b)
        assert not validate.names_match(a, b, lenient=True), (a, b)

    # các trường hợp hợp lệ vẫn khớp
    assert validate.names_match("Nguyễn Bình", "Nguyễn Văn Bình", lenient=False)
    assert validate.names_match("TRAN TN BINH", "Trần Tấn Bình", lenient=True)
    assert validate.names_match("PHAN THỊ MỸ HUYN", "Phan Thị Mỹ Huyền", lenient=True)
    assert validate.names_match("Trần Tấn B", "Trần Tấn Bình", lenient=True)


# ------------------------------------------------------------------ P1.1: Finwealth không rò rỉ sang tài khoản kho riêng khác
def test_p1_1_finwealth_isolated_to_configured_owner_and_hides_server_path(tmp_path, monkeypatch, request):
    from tests.fake_wallet import TOKEN, export_of, serve
    fw_path = make_fw_db(tmp_path / "vi_gia.db")
    fake = serve(monkeypatch, request, lambda: export_of(fw_path))
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin", full_name="Chủ nhà")
        users.create(conn, "rieng", "matkhau-rieng1", role="user", full_name="Kho riêng")
    # tài khoản kho riêng nhập đúng tên người được bảo hiểm trong Finwealth
    bundle = json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [{
        "fullUrl": "urn:uuid:p1",
        "resource": {"resourceType": "Patient", "id": "p1", "name": [{"text": "Trần Tấn Bình"}], "birthDate": "1960-02-10"},
    }]}).encode()
    run(LocalStore("rieng").upload_bundle(bundle))

    asgi = app()
    rieng = login(asgi, "rieng", "matkhau-rieng1")
    page = rieng.get("/boi-thuong?nam=2026")
    assert page.status_code == 200
    assert "PJICO" not in page.text and "Nguyễn Văn Lạ" not in page.text and "lấy từ <b>Finwealth</b>" not in page.text

    # chủ sở hữu (nha = settings.mcp_owner) vẫn thấy bình thường
    nha = login(asgi, "nha", "matkhau-nha1")
    assert "lấy từ <b>Finwealth</b>" in nha.get("/boi-thuong?nam=2026").text

    # địa chỉ MCP và token không lộ ra HTML khi Ví lỗi
    fake.status = 401
    finwealth.clear_cache()
    err_page = nha.get("/boi-thuong?nam=2026").text
    assert "Token MCP của Ví" in err_page
    assert TOKEN not in err_page and fake.url not in err_page


# ------------------------------------------------------------------ P1.2: check_files chặn thư mục kho/nháp, MCP_IMPORT_DIR, pdf_to_images an toàn
def test_p1_2_check_files_blocks_vault_sealed_files_and_honors_import_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "data" / "family.db")
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.setenv("HF_DB_KEY", "khoa-test-du-dai-hon-32-ky-tu-123456")

    # file mã hoá của người dùng khác nằm trong data/files/ → bị chặn tuyệt đối ở chế độ external (MCP)
    vault_file = ledger.files_dir("upload-other") / "01-phieu.png"
    ledger.write_private(vault_file, PNG)
    assert sealed.is_sealed(vault_file.read_bytes())
    with pytest.raises(importer.ImportFailed, match="không được phép"):
        importer.check_files([str(vault_file)], external=True)

    # file mã hoá HFS1 đem ra ngoài → không được giải mã bởi check_files(external=True)
    copied = tmp_path / "copied.png"
    copied.write_bytes(vault_file.read_bytes())
    with pytest.raises(importer.ImportFailed, match="không phải ảnh hoặc PDF"):
        importer.check_files([str(copied)], external=True)

    # MCP_IMPORT_DIR giới hạn đúng thư mục cho phép
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    ok_img = inbox / "ok.png"
    ok_img.write_bytes(PNG)
    outside_img = tmp_path / "outside.png"
    outside_img.write_bytes(PNG)
    monkeypatch.setenv("MCP_IMPORT_DIR", str(inbox))
    assert importer.check_files([str(ok_img)], external=True) == [ok_img.resolve()]
    with pytest.raises(importer.ImportFailed, match="không được phép"):
        importer.check_files([str(outside_img)], external=True)


def test_p1_2_pdf_to_images_safe_prefix_for_dotdot_and_glob_names(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    weird_pdf = tmp_path / "...pdf"   # stem là ".."
    weird_pdf.write_bytes(b"%PDF-1.4\n")
    bracket_pdf = tmp_path / "phieu[1].pdf"
    bracket_pdf.write_bytes(b"%PDF-1.4\n")

    seen_prefixes = []

    def fake_run(cmd, **kw):
        prefix = Path(cmd[-1])
        seen_prefixes.append(prefix)
        assert prefix.parent.resolve() == out_dir.resolve()
        (out_dir / f"{prefix.name}-1.png").write_bytes(PNG)

    monkeypatch.setattr(extract_openrouter.subprocess, "run", fake_run)
    assert len(extract_openrouter.pdf_to_images(weird_pdf, out_dir)) == 1
    assert len(extract_openrouter.pdf_to_images(bracket_pdf, out_dir)) == 1
    assert len({p.name for p in seen_prefixes}) == 2


# ------------------------------------------------------------------ P1.3: CSRF đăng nhập/đăng xuất, open redirect /\, Secure cookie, /mcp/*
def test_p1_3_csrf_open_redirect_secure_cookie_and_mcp_guard(family):
    asgi = app()

    # Open redirect /\evil.com và ký tự điều khiển
    assert appmod.safe_path("/\\evil.com") == "/"
    assert appmod.safe_path("/ok\\evil") == "/"
    assert appmod.safe_path("/ok\r\nSet-Cookie: a=1") == "/"
    assert appmod.safe_path("//evil.com") == "/"
    assert appmod.safe_path("/thanh-vien/abc?x=1") == "/thanh-vien/abc?x=1"

    # Login CSRF: Origin khác hoặc Sec-Fetch-Site: cross-site bị 403; trang HTML dùng Referrer-Policy: same-origin
    # để trình duyệt không gửi Origin: null khi submit form cùng trang
    c = TestClient(asgi, base_url="http://testserver")
    assert c.get("/dang-nhap").headers.get("referrer-policy") == "same-origin"
    r_bad_in = c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1"},
                      headers={"Origin": "https://evil.example"})
    assert r_bad_in.status_code == 403
    assert "utf-8" in (r_bad_in.headers.get("content-type") or "").lower()
    assert c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1"},
                  headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403

    # Logout CSRF: trả 403 VÀ KHÔNG xoá phiên đang đăng nhập
    admin = login(asgi, "nha", "matkhau-nha1")
    r_bad_out = admin.post("/dang-xuat", headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r_bad_out.status_code == 403
    assert "set-cookie" not in {k.lower() for k in r_bad_out.headers}
    assert admin.get("/khac", follow_redirects=False).status_code == 200   # phiên vẫn sống

    # HTTPS → cookie hf_session có cờ Secure
    https_c = TestClient(asgi, base_url="https://testserver")
    r_https = https_c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1"}, follow_redirects=False)
    assert r_https.status_code == 303
    assert "secure" in r_https.headers.get("set-cookie", "").lower()

    # /mcp/* subpath cũng phải qua TokenAuth
    assert c.get("/mcp/subpath").status_code == 401
    assert c.post("/mcp/extra").status_code == 401


def test_p1_3_locked_mcp_owner_is_rejected(family):
    from health_finwealth.server import build_server
    with ledger.connect() as conn:
        users.set_locked(conn, "nha", True)
    mcp = build_server(Settings(http_host="127.0.0.1", http_port=8765, mcp_auth_token="tok", mcp_owner="nha"))
    res = run(mcp.call_tool("list_import_drafts", {}))
    text = str(res)
    assert "khoá" in text


# ------------------------------------------------------------------ P1.4: tài khoản chỉ xem không thấy thẻ/hạn mức bảo hiểm chủ kho
def test_p1_4_viewer_does_not_see_vault_owners_insurance_cards_or_limits(family):
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_noi", family["ong_noi"])
    with ledger.connect() as conn:
        ledger.upsert_coverage(conn, owner="nha", member_name=family["ong_noi"]["name"],
                               birth_date="1958-02-01", kind="tu_nhan", insurer="PJICO Bí Mật",
                               card_number="HD-SECRET-999", annual_limit=50_000_000,
                               valid_from="2026-01-01", valid_to="2026-12-31")
    # chủ kho vẫn thấy đầy đủ
    owner_page = admin.get(f"/thanh-vien/{family['ong_noi']['id']}").text
    assert "PJICO Bí Mật" in owner_page and "HD-SECRET-999" in owner_page
    # tài khoản chỉ xem KHÔNG thấy thẻ bảo hiểm, số HĐ hay hạn mức của chủ kho
    viewer = login(asgi, "ongba_noi", "matkhau-xem1")
    viewer_page = viewer.get(f"/thanh-vien/{family['ong_noi']['id']}").text
    assert "PJICO Bí Mật" not in viewer_page and "HD-SECRET-999" not in viewer_page
    assert 'id="bao-hiem"' not in viewer_page


# ------------------------------------------------------------------ P1.5: parse_money, labvalues, MultiPartException 400
def test_p1_5_parse_money_and_labvalues_and_multipart_limit(family):
    # parse_money không nhân 100 khi hoá đơn điện tử có ,00 / .00
    assert ledger.parse_money("1.250.000,00 đ") == 1_250_000
    assert ledger.parse_money("1,250,000.00 VND") == 1_250_000
    assert ledger.parse_money("500.000,00") == 500_000
    assert ledger.parse_money("1.250.000 đ") == 1_250_000
    assert ledger.parse_money("80%") == 80

    # labvalues: số phân cách hàng nghìn nhiều nhóm, chặn NaN/Inf, giữ mơ hồ 1.234,5
    assert labvalues.to_number("4.722.430") == 4_722_430.0
    assert labvalues.to_number("4,722,430") == 4_722_430.0
    assert labvalues.to_number("nan") is None and labvalues.to_number("inf") is None
    assert labvalues.to_number("1.234,5") is None
    assert labvalues.parse_number("4.722.430") == (None, 4_722_430.0)

    # khoảng tham chiếu hai giới, có tiền tố, số âm
    assert labvalues.parse_range("Nam: 62-106; Nữ: 44-80", gender="female") == (44.0, 80.0)
    assert labvalues.parse_range("Nam: 62-106; Nữ: 44-80", gender="male") == (62.0, 106.0)
    assert labvalues.parse_range("Nam: 62-106; Nữ: 44-80", gender=None) == (None, None)
    assert labvalues.parse_range("BT: < 5,2") == (None, 5.2)
    assert labvalues.parse_range("> -2") == (-2.0, None)

    # định tính dương tính đứng sau chỉ số
    assert labvalues.is_positive("7657 Dương tính") is True
    assert labvalues.is_positive("S/CO 12.5 POSITIVE") is True
    assert labvalues.is_positive("Non-reactive") is False
    assert labvalues.is_positive("Không phản ứng") is False

    # vượt quá MAX_UPLOAD_FILES trả 400 tiếng Việt, không 500
    admin = login(app(), "nha", "matkhau-nha1")
    too_many = [("files", (f"p{i}.png", PNG, "image/png")) for i in range(importer.MAX_UPLOAD_FILES + 1)]
    r = admin.post("/nhap-phieu", data={"member": family["be"]["id"], "ai": "none"}, files=too_many)
    assert r.status_code == 400 and "vượt quá giới hạn" in r.text
