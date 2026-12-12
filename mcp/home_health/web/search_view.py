"""Ô TÌM trong hồ sơ một người: gõ "gan", "ALT", "siêu âm", "metformin"… → cơ quan, chỉ số, bệnh, phiếu kết quả và
thuốc khớp, mỗi thứ một đường dẫn tới đúng trang. So khớp bỏ dấu, không phân biệt hoa thường; chỉ tìm trong dữ liệu
đã có của người đó (organ_view.collect), không gọi AI."""
from __future__ import annotations

import re

from .. import compact, organs

LIMIT = 30


def _has(q: str, *texts: str | None) -> bool:
    return any(q in compact.fold(t) for t in texts if isinstance(t, str) and t)


def search(data: dict, query: str) -> dict:
    """data: kết quả organ_view.collect. Trả {q, organs, labs, problems, reports, meds, total}."""
    q = compact.fold(query or "").strip()
    out = {"q": (query or "").strip(), "organs": [], "labs": [], "problems": [], "reports": [], "meds": [], "total": 0}
    if len(q) < 2:
        return out
    word = re.compile(rf"\b{re.escape(q)}")
    hit_organs = [o for o in organs.ORGANS
                  if word.search(compact.fold(o.label)) or word.search(o.key.replace("-", " "))
                  or (o._words and o._words.search(q))]
    out["organs"] = hit_organs
    keys = {o.key for o in hit_organs}
    labs = [g for g in data["labs"]
            if _has(q, g.get("name"), g.get("key"), g.get("code"))
            or any(k in keys and kind == "main" for k, kind in g.get("organs") or [])]
    labs.sort(key=lambda g: (not g["last"]["flag"], g.get("name") or ""))
    out["labs"] = labs[:LIMIT]
    out["problems"] = [p for p in data["problems"]
                       if _has(q, p.get("name"), p.get("code")) or keys & set(p.get("organs") or [])][:LIMIT]
    out["reports"] = [r for r in data["reports"]
                      if _has(q, r.get("name"), r.get("detail"), r.get("kind")) or keys & set(r.get("organs") or [])][:LIMIT]
    seen: dict[str, dict] = {}
    for row in data.get("med_rows") or []:
        x = compact.medication(row)
        name = x.get("name")
        if name and _has(q, name, x.get("reason")):
            k = compact.fold(name)
            if k not in seen or (x.get("date") or "") > (seen[k].get("date") or ""):
                seen[k] = {**x, "sid": row.get("source_id"), "rid": row.get("source_resource_id")}
    out["meds"] = sorted(seen.values(), key=lambda x: x.get("date") or "", reverse=True)[:LIMIT]
    out["total"] = sum(len(out[k]) for k in ("organs", "labs", "problems", "reports", "meds"))
    return out
