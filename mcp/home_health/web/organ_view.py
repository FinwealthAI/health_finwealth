"""Trang THEO CƠ QUAN của một người (gan, thận, tim mạch…): bệnh, chỉ số, phiếu kết quả / thủ thuật, thuốc của
cơ quan đó trên một trang — để khi bác sĩ hỏi "gan thế nào" là mở đúng một chỗ. Phân loại ở organs.py.

Dùng chung cho web (organs.html, organ.html) và MCP (get_organ_summary)."""
from __future__ import annotations

import asyncio

from .. import compact, organs
from ..records import HealthRecords
from . import fhir_view
from .health_view import lab_history
from .history import HISTORY_TYPES, build_history

REPORT_TYPES = ("DiagnosticReport", "Procedure", "DocumentReference")


def _report_items(rows: dict[str, list[dict]]) -> list[dict]:
    out = []
    for t in REPORT_TYPES:
        for r in rows.get(t, []):
            if t == "DiagnosticReport":
                x = compact.diagnostic_report(r)
                name, kind, detail = x.get("name"), "Phiếu kết quả", x.get("conclusion")
            elif t == "Procedure":
                x = compact.procedure(r)
                name, kind, detail = x.get("name"), "Thủ thuật", x.get("reason")
            else:
                x = compact.document(r)
                att = (fhir_view.attachments(r["resource_raw"]) or [{}])[0]
                name = " — ".join(v for v in (x.get("type"), att.get("title")) if v)
                kind, detail = "Tài liệu", x.get("description")
            if not name:
                continue
            codes = compact.concept_codes(r["resource_raw"].get("code"))
            keys = organs.text_of(" ".join(v for v in (name, detail) if isinstance(v, str)), codes)
            if keys:
                out.append({"name": name, "kind": kind, "detail": detail if isinstance(detail, str) else None,
                            "date": x.get("date"), "organs": keys, "sid": r["source_id"],
                            "rid": r["source_resource_id"]})
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    return out


def _condition_codes(rows: list[dict]) -> dict[str, list[str]]:
    codes: dict[str, list[str]] = {}
    for r in rows:
        name = compact.condition(r).get("name")
        if name:
            codes.setdefault(compact.fold(name), []).extend(compact.concept_codes(r["resource_raw"].get("code")))
    return codes


def _lab_organs(g: dict, extra: dict[str, str]) -> list[tuple[str, str]]:
    kind = organs.vital_kind(g.get("code"), g.get("name")) if g.get("vital") else None
    if g.get("vital") and not kind:
        return []
    return organs.labs_of(g["key"], g.get("name"), kind, extra)


async def collect(records: HealthRecords, m: dict, extra: dict[str, str]) -> dict:
    """Mọi thứ của một người, đã gắn cơ quan: {labs, problems, reports, unassigned}."""
    labs, batches = await asyncio.gather(lab_history(records, m),
                                         asyncio.gather(*[records.rows(m, t) for t in HISTORY_TYPES]))
    rows = dict(zip(HISTORY_TYPES, batches))
    hist = build_history(rows)
    codes = _condition_codes(rows.get("Condition", []))
    for p in hist["problems"]:
        p["organs"] = organs.text_of(p["name"], codes.get(compact.fold(p["name"]), []))
    unassigned = []
    for g in labs:
        g["organs"] = _lab_organs(g, extra)
        if not g["organs"] and not g.get("vital") and g["key"] not in extra:
            unassigned.append(g)
    return {"labs": labs, "problems": hist["problems"], "reports": _report_items(rows), "unassigned": unassigned,
            "history": hist, "med_rows": rows.get("MedicationRequest", [])}


def index(data: dict) -> list[dict]:
    """Thẻ từng cơ quan: số bệnh đang có, chỉ số (ngoài ngưỡng lần gần nhất), phiếu; cơ quan có dữ liệu lên trước."""
    out = []
    for o in organs.ORGANS:
        labs = [g for g in data["labs"] if (o.key, "main") in g["organs"]]
        probs = [p for p in data["problems"] if o.key in p["organs"]]
        reps = [r for r in data["reports"] if o.key in r["organs"]]
        dates = [g["last"]["date"] for g in labs] + [p["last"] for p in probs] + [r["date"] for r in reps]
        out.append({"organ": o, "n_labs": len(labs), "flagged": [g for g in labs if g["last"]["flag"]],
                    "active": [p for p in probs if p["active"]], "n_problems": len(probs), "n_reports": len(reps),
                    "last": max((d for d in dates if d), default=None),
                    "has_data": bool(labs or probs or reps)})
    out.sort(key=lambda x: not x["has_data"])
    return out


def with_data(cards: list[dict]) -> list[dict]:
    """Thẻ cơ quan cho trang một người: chỉ cơ quan có dữ liệu, cơ quan có chỉ số ngoài ngưỡng / bệnh đang có lên trước."""
    out = [c for c in cards if c["has_data"]]
    out.sort(key=lambda c: (not c["flagged"], not c["active"], c["organ"].label))
    return out


def page(data: dict, okey: str) -> dict | None:
    o = organs.BY_KEY.get(okey)
    if o is None:
        return None
    main = [g for g in data["labs"] if (okey, "main") in g["organs"]]
    related = [g for g in data["labs"] if (okey, "related") in g["organs"]]
    order = {a: i for i, a in enumerate(o.labs + o.related)}
    for lst in (main, related):
        lst.sort(key=lambda g: (not g["last"]["flag"], order.get(g["key"], 999), g["name"] or ""))
    probs = [p for p in data["problems"] if okey in p["organs"]]
    meds: list[str] = []
    for p in probs:
        for name in p.get("meds") or []:
            if name not in meds:
                meds.append(name)
    return {"organ": o, "main": main, "related": related, "problems": probs,
            "reports": [r for r in data["reports"] if okey in r["organs"]], "meds": meds,
            "flagged": [g for g in main if g["last"]["flag"]]}
