"""Trang soát bản nháp: mở rồi bấm "Lưu bản sửa" không được làm mất gì của phiếu.

Phiếu tiêm chủng từng mất hết mũi tiêm khi lưu trên web vì form không có nhóm `immunizations`. Test ở đây mở trang soát
thật với một phiếu điền ĐỦ mọi trường của lược đồ, gửi lại đúng những gì trình duyệt sẽ gửi, rồi so bản nháp trước và
sau — thiếu ô trên trang hay thiếu trường trong forms.parse đều đỏ. Dữ liệu là người GIẢ."""
from html.parser import HTMLParser

import pytest
from starlette.testclient import TestClient
from starlette.datastructures import FormData

from health_finwealth.vn_import.schema import ExtractedDocument
from health_finwealth.web import forms

MEMBER = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}
IMM = {"vaccine": "Bexsero", "disease": "Não mô cầu B", "date": "2026-03-10", "dose": "Mũi 3", "dose_ml": "0,5",
       "lot": "AB123", "manufacturer": "Ý", "route_site": "TB/đùi trái", "next_due": "2026-04-10",
       "note": "Sốt nhẹ thì chườm ấm"}
FULL = {
    "document_kind": "phieu_kham", "document_date": "2026-03-10", "facility": "PK A", "department": "Khoa Nhi",
    "doctor": "BS. Trần C", "visit_kind": "ngoai_tru", "reason": "Ho, sốt", "situation": "Sốt từ tối 08/03",
    "symptoms": "Ho khan\nKhông khó thở", "doctor_notes": "Phổi không ran", "conclusion": "Uống đủ nước",
    "follow_up_date": "2026-03-17", "unreadable_notes": "Chữ ký mờ",
    "patient": {"name": "NGUYỄN VĂN BÌNH", "birth_date": "1960-03-05", "gender": "male", "patient_code": "BN001"},
    "diagnoses": [{"name": "Viêm họng cấp", "icd10": "J02", "is_primary": True, "is_chronic": True}],
    "lab_results": [{"name": "Glucose", "value": "5,6", "unit": "mmol/L", "reference_range": "3.9 - 6.4",
                     "flag": "cao", "group": "Sinh hoá", "loinc": "2345-7", "method_or_note": "lúc đói"}],
    "vital_signs": [{"kind": "can_nang", "value": "60", "unit": "kg"}],
    "medications": [{"name": "Paracetamol 500mg", "active_ingredient": "Paracetamol", "dosage": "Uống khi sốt",
                     "quantity": "10 viên", "duration_days": 5}],
    "imaging_or_procedures": [{"name": "X-quang ngực thẳng", "findings": "Bóng tim bình thường", "conclusion": "Bình thường"}],
    "immunizations": [IMM, {**IMM, "vaccine": "Vaxigrip Tetra", "disease": "Cúm", "dose": "Nhắc lại", "lot": "CD456"}],
    "billing": {"invoice_number": "HD01", "invoice_date": "2026-03-10", "total_amount": "350.000",
                "insurance_paid": "100.000", "patient_paid": "250.000",
                "lines": [{"description": "Khám bệnh", "amount": "250.000"}]},
}


class _Form(HTMLParser):
    """Những gì trình duyệt gửi khi bấm nút trong <form id="luu">: ô nhập, ô ẩn, ô đánh dấu đã tick, lựa chọn đang chọn,
    nội dung textarea — bỏ phần <template> (dòng mẫu cho nút "thêm dòng")."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.fields: list[tuple[str, str]] = []
        self._in_form = self._in_template = False
        self._select: str | None = None
        self._select_value: str | None = None
        self._textarea: str | None = None
        self._text = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == "luu":
            self._in_form = True
        if not self._in_form:
            return
        if tag == "template":
            self._in_template = True
        if self._in_template or not a.get("name") and tag not in ("option",):
            return
        if tag == "input":
            kind = a.get("type", "text")
            if kind in ("checkbox", "radio"):
                if "checked" in a:
                    self.fields.append((a["name"], a.get("value", "on")))
            elif kind not in ("submit", "button", "file"):
                self.fields.append((a["name"], a.get("value") or ""))
        elif tag == "select":
            self._select, self._select_value = a["name"], None
        elif tag == "option" and self._select and not self._in_template:
            if self._select_value is None or "selected" in a:
                self._select_value = a.get("value", "")
        elif tag == "textarea":
            self._textarea, self._text = a["name"], ""

    def handle_endtag(self, tag):
        if tag == "template":
            self._in_template = False
        elif tag == "form":
            self._in_form = False
        elif tag == "select" and self._select:
            self.fields.append((self._select, self._select_value or ""))
            self._select = None
        elif tag == "textarea" and self._textarea:
            self.fields.append((self._textarea, self._text))
            self._textarea = None

    def handle_data(self, data):
        if self._textarea and not self._in_template:
            self._text += data


@pytest.fixture
def site(tmp_path, monkeypatch):
    from health_finwealth import ledger
    from health_finwealth.config import Settings
    from health_finwealth.store import users
    from health_finwealth.vn_import import extract_local, importer
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    monkeypatch.setattr(extract_local, "probe", lambda *a, **k: (False, "", "LM Studio chưa chạy"))
    with ledger.connect() as conn:
        users.create(conn, "nha_a", "matkhau-a1", role="admin")
    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", allowed_hosts=["testserver"],
                        mcp_owner="nha_a")
    client = TestClient(appmod.build(settings), base_url="http://testserver")
    client.post("/dang-nhap", data={"username": "nha_a", "password": "matkhau-a1"})

    def open_and_save(doc: dict) -> tuple[dict, dict]:
        draft = importer.create_draft(ExtractedDocument.model_validate(doc), MEMBER, [], mode="tay", owner="nha_a")
        before = importer.load_draft(draft["id"], "nha_a")["document"]
        page = client.get(f"/nhap-phieu/{draft['id']}")
        assert page.status_code == 200
        form = _Form()
        form.feed(page.text)
        data: dict[str, list[str]] = {}
        for k, v in [*form.fields, ("action", "save")]:
            data.setdefault(k, []).append(v)
        r = client.post(f"/nhap-phieu/{draft['id']}", data=data, follow_redirects=False)
        assert r.status_code == 303, r.text[:300]
        return before, importer.load_draft(draft["id"], "nha_a")["document"]
    return open_and_save


def test_opening_and_saving_keeps_every_field_of_every_section(site):
    before, after = site(FULL)
    assert ExtractedDocument.model_validate(after) == ExtractedDocument.model_validate(before)
    assert len(after["immunizations"]) == 2 and after["immunizations"][0]["next_due"] == "2026-04-10"


def test_saving_a_vaccination_slip_on_the_web_keeps_its_doses(site):
    before, after = site({"document_kind": "tiem_chung", "document_date": "2026-03-10", "facility": "Trung tâm tiêm chủng",
                          "patient": {"name": "NGUYỄN VĂN BÌNH"}, "immunizations": [IMM]})
    assert after["immunizations"] == before["immunizations"] and after["immunizations"][0]["vaccine"] == "Bexsero"


def test_every_row_section_of_the_schema_is_on_the_form():
    lists = {k for k, f in ExtractedDocument.model_fields.items() if getattr(f.annotation, "__origin__", None) is list}
    assert lists <= set(forms.LIST_SECTIONS)


def test_new_vaccine_row_needs_a_name():
    form = FormData([("document_kind", "tiem_chung"), ("immunizations.0.vaccine", "MMR II"),
                     ("immunizations.0.date", "2026-03-10"), ("immunizations.3.lot", "X1")])
    with pytest.raises(ValueError, match="Dòng 2 mục «Tiêm chủng» thiếu: vaccine"):
        forms.parse(form)
    doc = forms.parse(FormData([("immunizations.0.vaccine", "MMR II"), ("immunizations.0._delete", "on"),
                                ("immunizations.1.vaccine", "Cúm")]))
    assert [x.vaccine for x in doc.immunizations] == ["Cúm"]
