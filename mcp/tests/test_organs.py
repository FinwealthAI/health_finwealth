"""Xem theo cơ quan (organs.py, web/organ_view.py): chỉ số / bệnh / phiếu nào thuộc cơ quan nào, trang cơ quan,
xếp tay chỉ số lạ, gợi ý của AI trên máy chỉ dùng sau khi duyệt, tài khoản chỉ xem không xếp được. Dữ liệu giả."""
import asyncio
import json

import pytest
from starlette.testclient import TestClient

from health_finwealth import ledger, organs
from health_finwealth.records import HealthRecords
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore

run = asyncio.run


# ------------------------------------------------------------------ bảng phân loại
def test_lab_mapping_main_related_vitals_and_unknown_names():
    assert ("gan", "main") in organs.labs_of("alt", "ALT")
    assert ("gan", "related") in organs.labs_of("plt", "Tiểu cầu")
    assert ("mau", "main") in organs.labs_of("plt", "Tiểu cầu")
    assert organs.labs_of("85354-9", "Huyết áp", "huyet_ap") == [("tim-mach", "main")]
    assert organs.labs_of("m2bpgi", "M2BPGi") == [("gan", "main")]          # ngoài danh mục, khớp từ khoá
    assert organs.labs_of("fev1/fvc", "FEV1/FVC") == [("phoi", "main")]
    assert organs.labs_of("xyz", "Chỉ số lạ XYZ") == []
    assert organs.labs_of("xyz", "Chỉ số lạ XYZ", extra={"xyz": "than"}) == [("than", "main")]
    assert organs.labs_of("xyz", "Chỉ số lạ XYZ", extra={"xyz": organs.OTHER}) == []


def test_text_mapping_by_icd_then_words_without_false_friends():
    assert organs.text_of("Viêm gan B mạn", ["B18.1"]) == ["gan", "nhiem-trung"]
    assert "gan" in organs.text_of("Siêu âm ổ bụng tổng quát")
    assert "than" in organs.text_of("Siêu âm ổ bụng tổng quát")
    assert organs.text_of("Thoát vị đĩa đệm L4-L5") == ["xuong-khop"]
    assert "than" not in organs.text_of("Rối loạn thần kinh thực vật")       # thần ≠ thận
    assert "than-kinh" in organs.text_of("Rối loạn thần kinh thực vật")
    assert "phoi" not in organs.text_of("Phối hợp điều trị")                  # phối ≠ phổi
    assert "sinh-san" not in organs.text_of("Trạng thái ổn định")             # trạng thái ≠ thai
    assert "tieu-hoa" not in organs.text_of("Điều trị nội khoa")              # điều trị ≠ trĩ
    assert "phoi" in organs.text_of("X-quang tim phổi thẳng")
    assert "tim-mach" in organs.text_of("Tăng huyết áp", ["I10"])


def test_find_organ_by_key_or_name():
    assert organs.find("gan").key == "gan"
    assert organs.find("Phổi").key == "phoi"
    assert organs.find("tim mạch").key == "tim-mach"
    assert organs.find("thận").key == "than"
    assert organs.find("không có") is None


def test_parse_ai_suggestions_keeps_only_known_names_and_keys():
    text = 'Đây: {"items": [{"name": "Chỉ số lạ XYZ", "organ": "than", "reason": "liên quan lọc cầu thận"},' \
           ' {"name": "Bịa ra", "organ": "gan"}, {"name": "ABC", "organ": "da-lieu"}, {"name": "DEF", "organ": "khac"}]}'
    got = organs.parse_suggestions(text, ["Chỉ số lạ XYZ", "ABC", "DEF"])
    assert got == {"Chỉ số lạ XYZ": ("than", "liên quan lọc cầu thận"), "DEF": ("khac", "")}
    assert organs.parse_suggestions("không phải json", ["ABC"]) == {}


def test_suggest_sends_only_names_to_local_model():
    import httpx
    seen = {}

    def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen-local"}]})
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"items": [{"name": "Chỉ số lạ XYZ", "organ": "than", "reason": "thận"}]}, ensure_ascii=False)}}]})
    got = organs.suggest(["Chỉ số lạ XYZ"], transport=httpx.MockTransport(handler))
    assert got == {"Chỉ số lạ XYZ": ("than", "thận")}
    prompt = seen["body"]["messages"][0]["content"]
    assert "Chỉ số lạ XYZ" in prompt and seen["body"]["model"] == "qwen-local"


def test_suggest_without_local_model_gives_a_plain_error():
    import httpx

    def handler(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(ValueError, match="model trên máy"):
        organs.suggest(["ABC"], transport=httpx.MockTransport(handler))


# ------------------------------------------------------------------ trang web, dữ liệu giả
def bundle(*resources) -> bytes:
    return json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in resources]}, ensure_ascii=False).encode()


def obs(oid, name, value, unit, day, code=None, flag=None, ref="urn:uuid:p1"):
    o = {"resourceType": "Observation", "id": oid, "status": "final", "subject": {"reference": ref},
         "code": {"text": name, **({"coding": [{"system": "http://loinc.org", "code": code}]} if code else {})},
         "valueQuantity": {"value": value, "unit": unit}, "effectiveDateTime": day,
         "category": [{"coding": [{"code": "laboratory"}]}]}
    if flag:
        o["interpretation"] = [{"coding": [{"code": flag}]}]
    return o


FAKE = bundle(
    {"resourceType": "Patient", "id": "p1", "name": [{"text": "Nguyễn Văn Giả"}], "birthDate": "1980-01-02"},
    obs("o1", "ALT (GPT)", 88, "U/L", "2026-10-01", "1742-6", "H"),
    obs("o2", "ALT (GPT)", 40, "U/L", "2026-04-01", "1742-6"),
    obs("o3", "HbA1c", 5.6, "%", "2026-10-01", "4548-4"),
    obs("o4", "M2BPGi", 0.8, "COI", "2026-10-01"),
    obs("o5", "Chỉ số lạ XYZ", 3, "U", "2026-10-01"),
    {"resourceType": "Condition", "id": "c1", "subject": {"reference": "urn:uuid:p1"},
     "code": {"text": "Viêm gan B mạn", "coding": [{"system": "http://hl7.org/fhir/sid/icd-10", "code": "B18.1"}]},
     "clinicalStatus": {"coding": [{"code": "active"}]}, "recordedDate": "2026-10-01"},
    {"resourceType": "Condition", "id": "c2", "subject": {"reference": "urn:uuid:p1"},
     "code": {"text": "Thoát vị đĩa đệm"}, "recordedDate": "2026-09-01"},
    {"resourceType": "DiagnosticReport", "id": "r1", "status": "final", "subject": {"reference": "urn:uuid:p1"},
     "code": {"text": "Siêu âm ổ bụng tổng quát"}, "conclusion": "Gan nhiễm mỡ độ 1", "effectiveDateTime": "2026-10-01"},
    {"resourceType": "MedicationRequest", "id": "mr1", "status": "active", "intent": "order",
     "subject": {"reference": "urn:uuid:p1"}, "medicationCodeableConcept": {"text": "Tenofovir giả 300mg"},
     "authoredOn": "2026-10-01", "reasonCode": [{"text": "Viêm gan B mạn"}]},
)


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "organs.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin", full_name="Quản trị")
    run(LocalStore("nha").upload_bundle(FAKE))
    m = run(HealthRecords(LocalStore("nha")).members())[0]
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    asgi = appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="tok",
                                 allowed_hosts=["testserver"], mcp_owner="nha"))
    c = TestClient(asgi, base_url="http://testserver")
    assert c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1"}, follow_redirects=False).status_code == 303
    return c, m, asgi


def test_organ_index_and_liver_page(web):
    c, m, _ = web
    r = c.get(f"/thanh-vien/{m['id']}/co-quan")
    assert r.status_code == 200, r.text[:500]
    assert "Gan, mật" in r.text and "Chỉ số lạ XYZ" in r.text       # XYZ chưa xếp
    assert "M2BPGi</b>" not in r.text                                 # M2BPGi tự vào gan, không nằm ở mục chưa xếp
    r = c.get(f"/thanh-vien/{m['id']}/co-quan/gan")
    assert r.status_code == 200, r.text[:500]
    for text in ("ALT", "M2BPGi", "Viêm gan B mạn", "Siêu âm ổ bụng tổng quát", "Gan nhiễm mỡ độ 1"):
        assert text in r.text, text
    assert "HbA1c" not in r.text and "Thoát vị" not in r.text
    assert "HbA1c" in c.get(f"/thanh-vien/{m['id']}/co-quan/chuyen-hoa").text
    assert "Thoát vị đĩa đệm" in c.get(f"/thanh-vien/{m['id']}/co-quan/xuong-khop").text
    assert c.get(f"/thanh-vien/{m['id']}/co-quan/khong-co").status_code == 400


def test_manual_place_and_undo(web):
    c, m, _ = web
    key = "chi so la xyz"
    r = c.post(f"/thanh-vien/{m['id']}/co-quan", data={"action": "set", "key": key, "name": "Chỉ số lạ XYZ",
                                                        "organ": "than"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Chỉ số lạ XYZ" in c.get(f"/thanh-vien/{m['id']}/co-quan/than").text
    c.post(f"/thanh-vien/{m['id']}/co-quan", data={"action": "forget", "key": key})
    assert "Chỉ số lạ XYZ" not in c.get(f"/thanh-vien/{m['id']}/co-quan/than").text


def test_ai_suggestion_waits_for_approval(web, monkeypatch):
    c, m, _ = web
    asked = {}

    def fake(names, transport=None):
        asked["names"] = names
        return {"Chỉ số lạ XYZ": ("than", "liên quan thận")}
    monkeypatch.setattr(organs, "suggest", fake)
    r = c.post(f"/thanh-vien/{m['id']}/co-quan", data={"action": "ai"})
    assert r.status_code == 200 and "AI gợi ý" in r.text, r.text[:400]
    assert asked["names"] == ["Chỉ số lạ XYZ"]                          # chỉ tên, chỉ chỉ số chưa xếp
    assert "Chỉ số lạ XYZ" not in c.get(f"/thanh-vien/{m['id']}/co-quan/than").text   # chưa duyệt → chưa dùng
    c.post(f"/thanh-vien/{m['id']}/co-quan", data={"action": "approve", "key": "chi so la xyz"})
    assert "Chỉ số lạ XYZ" in c.get(f"/thanh-vien/{m['id']}/co-quan/than").text


def test_ai_offline_shows_message_not_error(web, monkeypatch):
    c, m, _ = web

    def down(names, transport=None):
        raise ValueError("Không kết nối được model trên máy")
    monkeypatch.setattr(organs, "suggest", down)
    r = c.post(f"/thanh-vien/{m['id']}/co-quan", data={"action": "ai"})
    assert r.status_code == 200 and "Không kết nối được model trên máy" in r.text


def test_viewer_sees_organs_but_cannot_place(web):
    c, m, asgi = web
    r = c.post("/nguoi-dung", follow_redirects=False, data={
        "action": "create", "kind": "viewer", "username": "xem", "full_name": "xem", "password": "matkhau-xem1",
        "password2": "matkhau-xem1", "member_ids": [m["id"]]})
    assert r.status_code == 303
    v = TestClient(asgi, base_url="http://testserver")
    assert v.post("/dang-nhap", data={"username": "xem", "password": "matkhau-xem1"}, follow_redirects=False).status_code == 303
    r = v.get(f"/thanh-vien/{m['id']}/co-quan/gan")
    assert r.status_code == 200 and "ALT" in r.text
    page = v.get(f"/thanh-vien/{m['id']}/co-quan")
    assert page.status_code == 200 and "Nhờ AI" not in page.text
    r = v.post(f"/thanh-vien/{m['id']}/co-quan", data={"action": "set", "key": "chi so la xyz", "organ": "than"})
    assert r.status_code == 403


def test_person_page_puts_attention_then_organs_then_the_rest(web):
    c, m, _ = web
    html = c.get(f"/thanh-vien/{m['id']}").text
    i_watch, i_organs, i_more = html.index('id="theo-doi"'), html.index('id="co-quan"'), html.index("Xem kiểu khác")
    assert i_watch < i_organs < i_more                                   # 3 tầng: cần chú ý → cơ quan → còn lại
    grid = html[i_organs:html.index("Tất cả cơ quan")]
    assert f'/thanh-vien/{m["id"]}/co-quan/gan' in grid and "1 ngoài ngưỡng" in grid
    assert "/co-quan/phoi" not in grid                                   # chỉ cơ quan có dữ liệu
    assert f'action="/thanh-vien/{m["id"]}/tim"' in html                 # ô tìm
    assert '<details class="fold" id="bao-hiem">' in html                # bảo hiểm thu gọn


def test_search_finds_organ_labs_conditions_reports_and_meds(web):
    c, m, _ = web
    r = c.get(f"/thanh-vien/{m['id']}/tim", params={"q": "gan"})
    assert r.status_code == 200
    for text in (f"/thanh-vien/{m['id']}/co-quan/gan", "ALT (GPT)", "Viêm gan B mạn", "Siêu âm ổ bụng tổng quát",
                 "Tenofovir giả 300mg"):
        assert text in r.text, text
    assert "HbA1c" not in r.text and "Thoát vị" not in r.text
    alt = c.get(f"/thanh-vien/{m['id']}/tim", params={"q": "alt"}).text
    assert "ALT (GPT)" in alt and "Viêm gan" not in alt
    assert "Tenofovir giả 300mg" in c.get(f"/thanh-vien/{m['id']}/tim", params={"q": "tenofo"}).text
    assert "Không thấy gì" in c.get(f"/thanh-vien/{m['id']}/tim", params={"q": "khongcogi"}).text
    assert "Gõ ít nhất 2 chữ" in c.get(f"/thanh-vien/{m['id']}/tim", params={"q": "a"}).text


def test_print_sheet_for_doctor(web):
    c, m, _ = web
    assert f"/thanh-vien/{m['id']}/co-quan/gan/in" in c.get(f"/thanh-vien/{m['id']}/co-quan/gan").text
    r = c.get(f"/thanh-vien/{m['id']}/co-quan/gan/in")
    assert r.status_code == 200
    for text in ("tóm tắt để đưa bác sĩ", "Viêm gan B mạn", "ALT (GPT)", "<b>88 U/L</b>", "40 U/L", "Gan nhiễm mỡ độ 1",
                 "Dị ứng", "data-print"):
        assert text in r.text, text
    assert "HbA1c" not in r.text
    assert c.get(f"/thanh-vien/{m['id']}/co-quan/khong-co/in").status_code == 400


def test_viewer_can_search_and_print(web):
    c, m, asgi = web
    c.post("/nguoi-dung", data={"action": "create", "kind": "viewer", "username": "xem", "full_name": "xem",
                                "password": "matkhau-xem1", "password2": "matkhau-xem1", "member_ids": [m["id"]]})
    v = TestClient(asgi, base_url="http://testserver")
    v.post("/dang-nhap", data={"username": "xem", "password": "matkhau-xem1"})
    assert "ALT (GPT)" in v.get(f"/thanh-vien/{m['id']}/tim", params={"q": "gan"}).text
    assert v.get(f"/thanh-vien/{m['id']}/co-quan/gan/in").status_code == 200
    assert v.get(f"/thanh-vien/{m['id']}").status_code == 200


# ------------------------------------------------------------------ MCP
def _mcp(**kw):
    from health_finwealth.config import Settings
    from health_finwealth.server import build_server
    return build_server(Settings(http_host="127.0.0.1", http_port=8765, mcp_auth_token="tok", mcp_owner="nha", **kw))


def _tool(mcp, name, **kw):
    return json.loads(run(mcp.call_tool(name, kw)).content[0].text)


def test_mcp_organ_summary_with_evidence(web):
    _, m, _ = web
    out = _tool(_mcp(), "get_organ_summary", member=m["id"], organ="gan")
    assert out["organ"]["key"] == "gan"
    assert [c["name"] for c in out["conditions"]] == ["Viêm gan B mạn"]
    alt = next(x for x in out["labs"] if x["key"] == "alt")
    assert alt["value"].startswith("88") and alt["flag"] is True and len(alt["points"]) == 2
    assert all("evidence" in x for x in out["conditions"] + out["labs"] + out["reports"])
    assert out["reports"][0]["conclusion"] == "Gan nhiễm mỡ độ 1"
    assert out["evidence_index"]
    assert "HbA1c" not in json.dumps(out, ensure_ascii=False)
    bad = _tool(_mcp(), "get_organ_summary", member=m["id"], organ="da liễu")
    assert "error" in bad and any(o["key"] == "phoi" for o in bad["organs"])


def test_mcp_organ_summary_strict_hides_name(web):
    _, m, _ = web
    mcp = _mcp(mcp_privacy_mode="strict", mcp_member_aliases={"Nguyễn Văn Giả": "Bố"})
    who = _tool(mcp, "list_family_members")["members"][0]["id"]
    out = _tool(mcp, "get_organ_summary", member=who, organ="gan")
    text = json.dumps(out, ensure_ascii=False)
    assert out["organ"]["key"] == "gan" and out["labs"], text[:300]
    assert "Nguyễn Văn Giả" not in text and "1980" not in text


def test_mcp_organ_tool_is_read_only():
    names = {t.name for t in run(_mcp().list_tools())}
    ro = {t.name for t in run(_mcp_ro().list_tools())}
    assert "get_organ_summary" in names and "get_organ_summary" in ro


def _mcp_ro():
    from health_finwealth.config import Settings
    from health_finwealth.server import build_server
    return build_server(Settings(http_host="127.0.0.1", http_port=8765, mcp_auth_token="tok", mcp_owner="nha"),
                        read_only=True)
