"""Danh bạ bác sĩ / nhân viên y tế của cả nhà.

Bác sĩ xuất hiện nhiều lần: mỗi phiếu nhập từ Health Finwealth tạo một Practitioner riêng (chỉ có tên), bundle Synthea
lặp cùng một bác sĩ ở mỗi nguồn… → GỘP theo tên đã bỏ dấu và bỏ học hàm (BS., ThS., Dr.…), kèm lịch sử khám.

Thông tin bổ sung (điện thoại, chuyên khoa, nơi làm việc, ghi chú, yêu thích) lưu trong SỔ SQLITE (bảng
practitioner_card, tách theo tài khoản) — tách khỏi hồ sơ FHIR gốc: thông tin người dùng tự nhập không trộn lẫn
với dữ liệu bệnh viện, sửa/xoá thẻ không đụng tới hồ sơ y khoa.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone

from .. import compact
from ..names import best_name
from . import fhir_view

_TITLES = r"(?:bac si|bscki{1,2}|bsck\s?i{1,2}|bsck\s?[12]|bsnt|bs|ths|ts|pgs|gs|dr|ck\s?i{1,2}|ck\s?[12]|ys|dd|md)"
TITLE_RE = re.compile(rf"^(?:{_TITLES}(?:\.\s*|\s+|$))+")
CARD_FIELDS = ("name", "specialty", "workplace", "phone", "email", "address", "gender", "note")


def name_key(name: str | None) -> str:
    """'BS.CKII Nguyễn Văn An' / 'nguyen van an' → 'nguyen van an'."""
    k = TITLE_RE.sub("", compact.fold(name))
    k = re.sub(r"[.,;:()]", " ", k)
    return " ".join(k.split())


def group_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:10]


def info(raw: dict) -> dict:
    """Thông tin liên hệ đọc từ một Practitioner trong hồ sơ gốc."""
    quals = raw.get("qualification") if isinstance(raw.get("qualification"), list) else []
    q = quals[0] if quals and isinstance(quals[0], dict) else {}
    return {
        "name": best_name(raw.get("name"), with_titles=True),
        "gender": raw.get("gender"),
        "specialty": compact.concept_text(q.get("code")) if q else None,
        "workplace": (q.get("issuer") or {}).get("display") if q else None,
        "phones": [t.get("value") for t in raw.get("telecom") or [] if t.get("system") == "phone" and t.get("value")],
        "emails": [t.get("value") for t in raw.get("telecom") or [] if t.get("system") == "email" and t.get("value")],
        "address": fhir_view.address_text((raw.get("address") or [None])[0]),
        "ids": [fhir_view.identifier_text(i) for i in raw.get("identifier") or [] if i.get("value")],
        "note": None,
    }


def _split(text: str | None) -> list[str]:
    return [p.strip() for p in re.split(r"[,;]", text or "") if p.strip()]


def card_info(card: dict) -> dict:
    """Thẻ danh bạ (từ sổ) → cùng hình dạng với info()."""
    return {"name": card["name"], "gender": card.get("gender") or None, "specialty": card.get("specialty") or None,
            "workplace": card.get("workplace") or None, "phones": _split(card.get("phone")),
            "emails": _split(card.get("email")), "address": card.get("address") or "", "ids": [],
            "note": card.get("note") or None}


def _merge(primary: dict, others: list[dict]) -> dict:
    out = dict(primary)
    for o in others:
        for k, v in o.items():
            if not out.get(k) and v:
                out[k] = v
    return out


# ------------------------------------------------------------------ sổ SQLite
def load_cards(conn: sqlite3.Connection, owner: str) -> dict[str, dict]:
    return {r["name_key"]: dict(r) for r in conn.execute("SELECT * FROM practitioner_card WHERE owner=?", (owner,))}


def clean_form(form: dict) -> dict:
    out = {k: str(form.get(k) or "").strip() for k in CARD_FIELDS}
    if not out["name"]:
        raise ValueError("Cần nhập họ tên.")
    if len(out["name"]) > 120 or any(len(v) > 400 for v in out.values()):
        raise ValueError("Nội dung quá dài.")
    if out["gender"] not in ("male", "female"):
        out["gender"] = ""
    return out


def save_card(conn: sqlite3.Connection, owner: str, form: dict, old_key: str | None = None,
              keep_key: bool = False) -> str:
    """Thêm / sửa một thẻ. Đổi tên (khoá đổi) → chuyển thẻ cũ sang khoá mới, giữ 'yêu thích'.

    keep_key=True (mục đã gắn với hồ sơ gốc / lịch sử khám): giữ khoá cũ, chỉ đổi tên hiển thị. Khoá là thứ nối thẻ
    với bản ghi Practitioner và tên trên phiếu khám — đổi khoá thì thẻ tách khỏi lịch sử khám thành một mục riêng."""
    f = clean_form(form)
    key = name_key(f["name"])
    if not key:
        raise ValueError("Họ tên không hợp lệ.")
    if old_key and keep_key:
        key = old_key
    elif key != old_key and conn.execute(
            "SELECT 1 FROM practitioner_card WHERE owner=? AND name_key=?", (owner, key)).fetchone():
        raise ValueError(f"Danh bạ đã có «{f['name']}» — mở mục đó để sửa, tránh ghi đè thông tin đã nhập.")
    fav = 0
    for k in {key, old_key} - {None}:
        row = conn.execute("SELECT favorite FROM practitioner_card WHERE owner=? AND name_key=?", (owner, k)).fetchone()
        fav = fav or (row["favorite"] if row else 0)
    if old_key and old_key != key:
        conn.execute("DELETE FROM practitioner_card WHERE owner=? AND name_key=?", (owner, old_key))
    conn.execute(
        "INSERT INTO practitioner_card (owner, name_key, name, specialty, workplace, phone, email, address, gender, note, "
        "favorite, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (owner, name_key) DO UPDATE SET "
        "name=excluded.name, specialty=excluded.specialty, workplace=excluded.workplace, phone=excluded.phone, "
        "email=excluded.email, address=excluded.address, gender=excluded.gender, note=excluded.note, "
        "favorite=excluded.favorite, updated_at=excluded.updated_at",
        (owner, key, f["name"], f["specialty"], f["workplace"], f["phone"], f["email"], f["address"], f["gender"],
         f["note"], fav, datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return key


def delete_card(conn: sqlite3.Connection, owner: str, key: str) -> None:
    conn.execute("DELETE FROM practitioner_card WHERE owner=? AND name_key=?", (owner, key))


def set_favorite(conn: sqlite3.Connection, owner: str, key: str, name: str, on: bool) -> None:
    """Bật/tắt yêu thích; chưa có thẻ thì tạo thẻ tối thiểu (chỉ tên) để lưu cờ."""
    if on and not conn.execute("SELECT 1 FROM practitioner_card WHERE owner=? AND name_key=?", (owner, key)).fetchone():
        conn.execute("INSERT INTO practitioner_card (owner, name_key, name, favorite, updated_at) VALUES (?,?,?,1,?)",
                     (owner, key, name, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        return
    conn.execute("UPDATE practitioner_card SET favorite=?, updated_at=? WHERE owner=? AND name_key=?",
                 (1 if on else 0, datetime.now(timezone.utc).isoformat(timespec="seconds"), owner, key))


# ------------------------------------------------------------------ danh bạ gộp
def build_directory(prac_rows: list[dict], cards: dict[str, dict],
                    encounters_by_member: list[tuple[dict, list[dict]]]) -> list[dict]:
    groups: dict[str, dict] = {}
    by_ref: dict[tuple[str, str], str] = {}
    by_id: dict[str, str] = {}

    def new_group(key: str, name: str) -> dict:
        return {"key": key, "id": group_id(key), "name": name, "records": [], "visits": [], "favorite": False,
                "display_names": [], "card": None}

    for r in prac_rows:
        raw = r["resource_raw"]
        try:
            inf = info(raw)
        except (AttributeError, TypeError, IndexError):   # một bản ghi Practitioner lạ: vẫn hiện tên, không vỡ danh bạ
            inf = {"name": best_name(raw.get("name")), "gender": None, "specialty": None, "workplace": None,
                   "phones": [], "emails": [], "address": "", "ids": [], "note": None}
        key = name_key(inf["name"]) or f"id:{r['source_resource_id']}"
        g = groups.setdefault(key, new_group(key, inf["name"] or "(không tên)"))
        g["records"].append({"sid": r["source_id"], "rid": r["source_resource_id"], "info": inf, "raw": raw})
        by_ref[(r["source_id"], r["source_resource_id"])] = key
        by_id.setdefault(r["source_resource_id"], key)

    for key, card in cards.items():
        g = groups.setdefault(key, new_group(key, card["name"]))
        g["card"], g["favorite"] = card, bool(card.get("favorite"))

    for m, enc_rows in encounters_by_member:
        for r in enc_rows:
            x = compact.encounter(r)
            for p in r["resource_raw"].get("participant") or []:
                ind = p.get("individual") or {}
                rid = fhir_view.ref_id(ind)
                key = (by_ref.get((r["source_id"], rid)) or by_id.get(rid)) if rid else None
                if not key and ind.get("display"):
                    key = name_key(ind["display"])
                if not key:
                    continue
                g = groups.get(key) or groups.setdefault(key, new_group(key, ind.get("display") or key))
                if ind.get("display") and ind["display"] not in g["display_names"]:
                    g["display_names"].append(ind["display"])
                g["visits"].append({"member": m["name"], "member_id": m["id"], "date": x.get("date"),
                                    "facility": x.get("facility"), "type": x.get("type"), "reason": x.get("reason"),
                                    "sid": r["source_id"], "rid": r["source_resource_id"]})

    out = []
    for g in groups.values():
        seen, visits = set(), []
        for v in sorted(g["visits"], key=lambda v: v["date"] or "", reverse=True):
            k = (v["member_id"], v["date"], compact.fold(v["facility"]))
            if k not in seen:  # một lần đi khám nhiều phiếu → một dòng
                seen.add(k)
                visits.append(v)
        g["visits"] = visits
        card = card_info(g["card"]) if g["card"] and g["card"].get("name") else {}
        rest = [rec["info"] for rec in g["records"]]
        g["info"] = _merge(card, rest)  # thẻ do người dùng nhập được ưu tiên, hồ sơ gốc bù phần còn thiếu
        if g["card"] and g["card"].get("name"):
            g["name"] = g["card"]["name"]
        elif g["records"]:
            g["name"] = max((rec["info"]["name"] for rec in g["records"]), key=len) or g["name"]
        g["members"] = list(dict.fromkeys(v["member"] for v in visits))
        g["last_visit"] = visits[0]["date"] if visits else None
        facs = Counter(v["facility"] for v in visits if v["facility"])
        g["facility"] = g["info"].get("workplace") or (facs.most_common(1)[0][0] if facs else None)
        out.append(g)
    out.sort(key=lambda g: compact.fold(g["name"]))
    out.sort(key=lambda g: g["last_visit"] or "", reverse=True)
    out.sort(key=lambda g: not g["favorite"])
    return out


def hospital_name(facility: str | None) -> str | None:
    """'Bệnh viện Hùng Vương (128 Hồng Bàng, P.12, Q.5, TP.HCM)' / 'CarePlus Vietnam — Phòng khám Q.7 (…)' → phần tên,
    bỏ địa chỉ trong ngoặc và phần sau gạch ngang."""
    if not facility:
        return None
    n = re.split(r"\s+[—–-]\s+|\s*\(", facility, maxsplit=1)[0].strip(" ,.;")
    return n or facility.strip()


# loại hình đứng đầu tên (bỏ để gom chi nhánh cùng hệ thống) và địa danh chi nhánh đứng cuối tên
_KIND = re.compile(r"^(benh vien|bv|phong kham|pkdk|pk|da khoa|dk|quoc te|chuyen khoa|he thong y te)\b\s*")
_PLACE = re.compile(r"\s*\b(quan|q)\s*\d+$|\s*\b(tp|thanh pho)?\s*(hcm|ho chi minh|ha noi|da nang|dong nai|binh duong)$")


def hospital_key(facility: str | None) -> str | None:
    """Khoá gom theo HỆ THỐNG: 'Phòng khám Đa khoa Tâm Anh Quận 7' = 'Bệnh viện Đa khoa Tâm Anh TP. Hồ Chí Minh' =
    'tam anh'; 'VNVC Đồng Nai' = 'VNVC'; 'BV Hùng Vương' = 'Bệnh viện Hùng Vương (128 Hồng Bàng…)'."""
    n = hospital_name(facility)
    if not n:
        return None
    k = " ".join(re.sub(r"[.,;:]", " ", compact.fold(n)).split())
    while (k2 := _KIND.sub("", k)) != k and k2:
        k = k2
    # cơ sở công theo địa phương (Trung tâm Y tế Dự phòng Đồng Nai, Trạm Y tế …): địa danh LÀ tên, không bỏ
    while not k.startswith(("trung tam y te", "tram y te", "so y te")) and (k2 := _PLACE.sub("", k).strip()) != k and k2:
        k = k2
    return k


def _name_score(name: str, count: int) -> tuple:
    """Tên hiển thị của nhóm: ưu tiên 'Bệnh viện …' (cơ sở chính) > tên đầy đủ > tên viết tắt; không kèm địa danh."""
    f = compact.fold(name)
    return (f.startswith("benh vien"), not f.startswith(("bv ", "pk ")), not _PLACE.search(f), count, -len(name))


def by_hospital(groups: list[dict]) -> list[dict]:
    """Danh bạ chia theo hệ thống bệnh viện / phòng khám (gộp các chi nhánh) — theo nơi làm việc chính, hoặc nơi khám
    nhiều nhất nếu chưa nhập. Nhóm có lần khám gần nhất lên trước, 'Chưa rõ nơi làm việc' cuối; trong nhóm giữ thứ tự
    sẵn có (yêu thích → khám gần nhất)."""
    sections: dict[str, dict] = {}
    for g in groups:
        k = hospital_key(g.get("facility")) or ""
        sec = sections.setdefault(k, {"key": k, "names": Counter(), "items": [], "last": ""})
        if k:
            sec["names"][hospital_name(g["facility"])] += 1
        sec["items"].append(g)
        sec["last"] = max(sec["last"], g.get("last_visit") or "")
    out = []
    for sec in sections.values():
        ranked = sorted(sec["names"].items(), key=lambda x: _name_score(*x), reverse=True)
        sec["name"] = ranked[0][0] if ranked else "Chưa rõ nơi làm việc"
        seen = {compact.fold(sec["name"])}
        sec["branches"] = [n for n, _ in ranked[1:] if not (compact.fold(n) in seen or seen.add(compact.fold(n)))]
        sec["anchor"] = "bv-" + group_id(sec["key"] or "-")
        out.append(sec)
    out.sort(key=lambda s: s["last"], reverse=True)
    out.sort(key=lambda s: not s["key"])
    return out


def find_group(groups: list[dict], gid: str | None = None, sid: str | None = None, rid: str | None = None) -> dict | None:
    for g in groups:
        if gid and g["id"] == gid:
            return g
        if rid and any(rec["rid"] == rid and (sid is None or rec["sid"] == sid) for rec in g["records"]):
            return g
    return None
