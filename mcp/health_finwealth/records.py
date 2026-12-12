"""Nghiệp vụ: thành viên gia đình, tra hồ sơ, tổng quan, chuỗi xét nghiệm.

Một THÀNH VIÊN = một người, có thể có nhiều NGUỒN (mỗi bệnh viện / mỗi lần nhập là một
nguồn). Gộp nguồn theo (tên đã bỏ dấu, ngày sinh).
"""
from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict
from datetime import date
from typing import Any

from . import analyte_about, analytes, compact, ledger
from .evidence import cite_row
from .errors import MemberNotFound
from .names import best_name

__all__ = ["HealthRecords", "MemberNotFound", "build_members", "member_id", "public_member", "resolve_member"]


def _patient_name(p: dict) -> str:
    return best_name(p.get("name")) or "(không tên)"


def _age(birth: str | None, today: date | None = None) -> int | None:
    if not birth or len(birth) < 10:
        return None
    today = today or date.today()
    y, m, d = (int(x) for x in birth[:10].split("-"))
    return today.year - y - ((today.month, today.day) < (m, d))


def member_id(name: str, birth_date: str | None) -> str:
    """Id 8 ký tự của một thành viên (ổn định theo tên bỏ dấu + ngày sinh)."""
    return hashlib.sha1(f"{compact.fold(name)}|{birth_date or ''}".encode()).hexdigest()[:8]


def build_members(patient_rows: list[dict], today: date | None = None) -> list[dict]:
    groups: dict[tuple[str, str], dict] = {}
    for row in patient_rows:
        p = row["resource_raw"] if isinstance(row.get("resource_raw"), dict) else {}
        name = _patient_name(p)
        birth = p.get("birthDate") if isinstance(p.get("birthDate"), str) else None   # dữ liệu lạ không được làm vỡ trang
        try:
            age = _age(birth, today)
        except ValueError:
            age = None
        key = (compact.fold(name), birth or "")
        g = groups.setdefault(key, {
            "id": member_id(name, birth),
            "name": name,
            "gender": p.get("gender") if isinstance(p.get("gender"), str) else None,
            "birth_date": birth,
            "age": age,
            "deceased": bool(p.get("deceasedDateTime") or p.get("deceasedBoolean")),
            "source_ids": [],
        })
        if row["source_id"] not in g["source_ids"]:
            g["source_ids"].append(row["source_id"])
    return sorted(groups.values(), key=lambda m: m["birth_date"] or "")


def visible_members(members: list[dict], allowed_ids: list[str]) -> list[dict]:
    """Thành viên một tài khoản CHỈ XEM được thấy: đúng các id được cấp. Mỗi người chỉ giữ những lần nhập KHÔNG chứa
    người ngoài danh sách — lần nhập lẫn hồ sơ của người khác thì giấu cả lần nhập (mọi trang đọc hồ sơ theo lần nhập)."""
    allowed = set(allowed_ids)
    holders: dict[str, set[str]] = {}
    for m in members:
        for sid in m["source_ids"]:
            holders.setdefault(sid, set()).add(m["id"])
    return [{**m, "source_ids": [sid for sid in m["source_ids"] if holders[sid] <= allowed]}
            for m in members if m["id"] in allowed]


def resolve_member(members: list[dict], member: str) -> dict:
    """Nhận id 8 ký tự hoặc một phần tên (không phân biệt dấu)."""
    needle = compact.fold(member)
    for m in members:
        if m["id"] == member:
            return m
    hits = [m for m in members if needle and needle in compact.fold(m["name"])]
    if len(hits) == 1:
        return hits[0]
    names = ", ".join(f"{m['name']} ({m['id']})" for m in members)
    if not hits:
        raise MemberNotFound(f"Không có thành viên khớp '{member}'. Hiện có: {names}")
    raise MemberNotFound(f"'{member}' khớp nhiều người: " + ", ".join(f"{m['name']} ({m['id']})" for m in hits))


def public_member(m: dict) -> dict:
    return {k: v for k, v in m.items() if k != "source_ids"} | {"source_count": len(m["source_ids"])}


class HealthRecords:
    """Hồ sơ của MỘT tài khoản nhìn theo thành viên. Mọi trang web, MCP và trình nhập phiếu đọc hồ sơ qua đây."""

    def __init__(self, client):  # store.local.LocalStore
        self.client = client

    async def members(self) -> list[dict]:
        return build_members(await self.client.query_all("Patient"))

    async def member(self, ref: str) -> dict:
        """Một thành viên theo id 8 ký tự hoặc một phần tên."""
        return resolve_member(await self.members(), ref)

    def ledger_key(self, m: dict) -> str:
        """Khoá của thành viên trong sổ (bảo hiểm, bồi thường, nhắc thuốc) — cùng tài khoản với kho hồ sơ."""
        return ledger.member_key(m["name"], m.get("birth_date"), self.client.owner)

    async def _targets(self, member: str | None) -> list[dict]:
        members = await self.members()
        if not member or compact.fold(member) in {"all", "tat ca", "ca nha"}:
            return members
        return [resolve_member(members, member)]

    async def rows(self, m: dict, resource_type: str, where: dict | None = None, max_rows: int = 2000) -> list[dict]:
        """Bản ghi một loại của thành viên (gộp mọi nguồn), mới → cũ. MỘT truy vấn cho mọi lần nhập của người đó
        (trước đây mỗi lần nhập một truy vấn: trang Uống thuốc chạy ~1.400 truy vấn trên DB mã hoá)."""
        sids = list(m["source_ids"])
        if not sids:
            return []
        rows = await self.client.query_all(resource_type, {**(where or {}), "source_id": sids},
                                           max_rows=max_rows * len(sids))
        rows.sort(key=lambda r: r.get("sort_date") or "", reverse=True)
        return rows

    async def records(
        self,
        record_type: str,
        member: str | None = None,
        since: str | None = None,
        until: str | None = None,
        keyword: str | None = None,
        limit: int = 50,
        cite: bool = False,
    ) -> dict:
        """cite=True (MCP): mỗi mục mang `evidence` = mã phiếu/dòng đã chép ra nó (evidence.py)."""
        if record_type not in compact.RECORD_TYPES:
            raise ValueError(f"record_type phải là một trong: {', '.join(compact.RECORD_TYPES)}")
        resource_type, fn = compact.RECORD_TYPES[record_type]
        where: dict[str, Any] = {}
        dates = [f"ge{since}"] if since else []
        if until:
            dates.append(f"le{until}")
        if dates:
            where["date"] = dates if len(dates) > 1 else dates[0]
        out = []
        for m in await self._targets(member):
            pairs = [(fn(r), r) for r in await self.rows(m, resource_type, where)]
            if keyword:   # lọc TRƯỚC khi gắn mã chứng từ: mã không được khớp nhầm từ khoá
                pairs = [(i, r) for i, r in pairs if compact.matches_keyword(i, keyword)]
            items = [cite_row(i, r) if cite else i for i, r in pairs]
            out.append({
                "member": m["name"],
                "member_id": m["id"],
                "total": len(items),
                "items": items[:limit],
                "truncated": len(items) > limit,
            })
        return {"record_type": record_type, "results": out}

    async def overview(self, member: str, today: date | None = None, cite: bool = False) -> dict:
        """`today`: mốc tính thuốc còn dùng (mặc định hôm nay). cite=True: mỗi mục mang `evidence` (evidence.py)."""
        tag = cite_row if cite else (lambda item, _row: item)
        m = await self.member(member)
        conds, meds, allergies, obs, encs, imms = await asyncio.gather(
            self.rows(m, "Condition"),
            self.rows(m, "MedicationRequest"),
            self.rows(m, "AllergyIntolerance"),
            self.rows(m, "Observation"),
            self.rows(m, "Encounter"),
            self.rows(m, "Immunization"),
        )
        conditions = [tag(compact.condition(r), r) for r in conds]
        active = [c for c in conditions if compact.condition_active(c)]
        # chẩn đoán của từng lần khám (phiếu không ghi tình trạng): mới nhất, mỗi tên một lần
        recent, seen = [], set()
        for c in conditions:
            if c.get("clinical_status") is None and c.get("name") and compact.fold(c["name"]) not in seen:
                seen.add(compact.fold(c["name"]))
                recent.append(c)
        day = (today or date.today()).isoformat()
        medications = [tag(compact.medication(r, day), r) for r in meds]
        latest: dict[str, dict] = {}
        for r in obs:  # đã xếp mới → cũ: lần đầu gặp mỗi chỉ số là giá trị mới nhất
            o = compact.observation(r)
            k = analytes.key(o)
            if k not in latest:
                latest[k] = tag(o, r)
        vitals = [o for o in latest.values() if o.get("category") == "vital-signs"]
        labs = [o for o in latest.values() if o.get("category") != "vital-signs"]
        return {
            "member": public_member(m),
            "active_conditions": active,
            "recent_visit_diagnoses": recent[:15],
            "past_condition_count": sum(1 for c in conditions if c.get("clinical_status") and not compact.condition_active(c)),
            "active_medications": [x for x in medications if compact.medication_current(x)],
            "allergies": [tag(compact.allergy(r), r) for r in allergies],
            "latest_vitals": vitals[:15],
            "latest_labs": sorted(labs, key=lambda o: o.get("date") or "", reverse=True)[:30],
            "recent_encounters": [tag(compact.encounter(r), r) for r in encs[:5]],
            "immunizations": [tag(compact.immunization(r), r) for r in imms[:10]],
            "record_counts": {
                "conditions": len(conds), "medications": len(meds), "observations": len(obs),
                "encounters": len(encs), "immunizations": len(imms),
            },
        }

    async def lab_tests(self, member: str, cite: bool = False) -> dict:
        """cite=True: giá trị gần nhất mang `evidence` (phiếu của lần đo đó)."""
        m = await self.member(member)
        tests: dict[str, dict] = {}
        for r in await self.rows(m, "Observation"):  # mới → cũ
            o = compact.observation(r)
            key = analytes.key(o)
            t = tests.setdefault(key, {"name": analytes.display_name(o), "key": key, "code": o.get("code"),
                                       "category": o.get("category"), "count": 0,
                                       "last_date": o.get("date"), "last_value": o.get("value"), "names_on_reports": []})
            if cite and t["count"] == 0:
                cite_row(t, r)
            t["count"] += 1
            t["code"] = t["code"] or o.get("code")
            if o.get("name") and o["name"] not in t["names_on_reports"]:
                t["names_on_reports"].append(o["name"])
        for t in tests.values():
            if t["names_on_reports"] == [t["name"]]:
                del t["names_on_reports"]
        return {"member": m["name"], "member_id": m["id"],
                "tests": sorted(tests.values(), key=lambda t: (-t["count"], t["name"] or ""))}

    async def lab_trend(self, member: str, test: str, since: str | None = None, cite: bool = False) -> dict:
        """cite=True: mỗi điểm mang `evidence` (phiếu của lần đo đó)."""
        m = await self.member(member)
        where = {"date": f"ge{since}"} if since else None
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in await self.rows(m, "Observation", where):  # mới → cũ
            o = compact.observation(r)
            if test != o.get("code") and not analytes.matches(o, test) \
                    and not compact.matches_keyword({"n": o.get("name")}, test):
                continue
            groups[analytes.key(o)].append((o, r))
        series: dict[str, dict] = {}
        for k, pairs in groups.items():
            obs = [o for o, _ in pairs]
            # cả chuỗi về đơn vị của lần đo mới nhất (ngưỡng tham chiếu mới nhất vẫn đúng); giữ giá trị gốc khi có đổi
            unit = analytes.series_unit(obs)
            s = series[k] = {"name": analytes.display_name(obs[0]), "code": next((o["code"] for o in obs if o.get("code")), None),
                             "points": []}
            names = list(dict.fromkeys(o.get("name") for o in obs if o.get("name")))
            if names != [s["name"]]:
                s["names_on_reports"] = names
            ref = next((o["reference_range"] for o in obs if o.get("reference_range")), None)
            if ref:
                s["reference_range"] = ref
            about = analyte_about.about(obs[0])
            if about:
                s["about"] = about
            for o, row in pairs:
                point = {"date": o.get("date"), "value": o.get("value")}
                if unit and analytes.unit_of(o) != unit:
                    x = analytes.convert(o, unit)
                    if x is not None:
                        label = next((analytes.unit_label(p) for p in obs if analytes.unit_of(p) == unit), unit)
                        conv_val: dict[str, Any] = {"value": float(f"{x:.4g}"), "unit": label}
                        if isinstance(o.get("value"), dict) and o["value"].get("comparator"):
                            conv_val["comparator"] = o["value"]["comparator"]
                        point = {"date": o.get("date"), "value": conv_val, "original": o.get("value")}
                if o.get("interpretation"):
                    point["interpretation"] = o["interpretation"]
                if cite:
                    cite_row(point, row)
                s["points"].append(point)
        result = []
        for s in series.values():
            s["points"].sort(key=lambda p: p["date"] or "")
            s["count"] = len(s["points"])
            result.append(s)
        result.sort(key=lambda s: -s["count"])
        if not result:
            return {"member": m["name"], "test": test, "series": [],
                    "hint": "Không thấy xét nghiệm khớp — gọi list_lab_tests để xem tên/mã có sẵn"}
        return {"member": m["name"], "member_id": m["id"], "test": test, "series": result[:5],
                "other_matches": len(result) - 5 if len(result) > 5 else 0}
