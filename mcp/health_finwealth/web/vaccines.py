"""Lộ trình tiêm chủng của MỘT người (trang /thanh-vien/{mid}/tiem-chung): đã tiêm gì (kèm tuổi lúc tiêm), cần tiêm gì
tiếp theo, từng bệnh đã đủ mũi chưa.

"Cần tiêm" lấy theo thứ tự tin cậy:
  1. HẸN TRÊN PHIẾU / SỔ — ghi chú "Hẹn mũi kế tiếp" của mũi mới nhất mỗi vắc-xin (vaccines_due) và lịch hẹn của PHIẾU
     TIÊM CHỦNG (Appointment cùng lần nhập; nội dung đọc từ lý do / kết luận của phiếu, vd "hẹn 6 trong 1 mũi 4 ngày
     08/12/2026").
  2. LỊCH THAM KHẢO cho trẻ dưới 16 tuổi (SCHEDULE): tiêm chủng mở rộng + vắc-xin dịch vụ phổ biến ở Việt Nam. Chỉ để
     biết MỐC — bệnh nào hồ sơ chưa có mũi nào, mũi kế thường tiêm lúc mấy tháng. Ngày thật theo nơi tiêm và bác sĩ.
Không có bản ghi ≠ chưa tiêm (sổ có thể chưa chụp đủ trang) → trang nói "chưa có trong hồ sơ", không nói "chưa tiêm".
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date

from .. import compact
from ..dates import parse_day

SKIP = ("not-done", "entered-in-error")

# ------------------------------------------------------------------ hẹn ghi ở mũi tiêm
NEXT_DOSE_RE = re.compile(r"Hẹn mũi kế tiếp:\s*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})")


def _iso(day: str) -> str | None:
    if "/" not in day:
        return day
    d, mo, y = (int(x) for x in day.split("/"))
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def vaccines_due(imm_rows: list[dict]) -> list[dict]:
    """Mũi tiêm kế tiếp mà phiếu đã hẹn ("Hẹn mũi kế tiếp: …" trong ghi chú của mũi MỚI NHẤT mỗi vắc-xin) — mũi mới hơn
    đã tiêm thì hẹn cũ coi như xong. → [{name, date, last, sid, rid}], sớm trước."""
    latest: dict[str, dict] = {}
    for r in imm_rows:                                          # mới → cũ
        i = compact.immunization(r)
        if i.get("status") in SKIP:
            continue
        latest.setdefault(compact.fold(i.get("name") or "vắc-xin"), {"i": i, "r": r})
    out = []
    for x in latest.values():
        for n in x["r"]["resource_raw"].get("note") or []:
            hit = NEXT_DOSE_RE.search(n.get("text") or "")
            due = _iso(hit.group(1)) if hit else None
            if due:
                out.append({"name": x["i"].get("name") or "Vắc-xin", "date": due, "last": x["i"].get("date"),
                            "sid": x["r"].get("source_id"), "rid": x["r"].get("source_resource_id")})
                break
    return sorted(out, key=lambda v: v["date"])


# ------------------------------------------------------------------ hẹn của phiếu tiêm chủng
SLIP_RE = re.compile(r"tiem chung|tiem ngua|vac-?xin|vaccin")
# "Hẹn 6 trong 1 mũi 4: 08/12/2026", "hẹn 6 trong 1 mũi 4 ngày 08/12/2026", "Hẹn tiêm Imojev mũi 2 vào 07/06/2027"
APPT_TEXT_RE = re.compile(r"hẹn\s+(?:tiêm\s+)?(.+?)\s*(?::|ngày|lúc|vào)\s*(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})",
                          re.IGNORECASE)


def slip_vaccine(enc: dict, day: str) -> str | None:
    """Lịch hẹn của một PHIẾU TIÊM CHỦNG (enc = compact.encounter của phiếu cùng lần nhập): nội dung hẹn ("6 trong 1
    mũi 4") đọc từ lý do / kết luận của phiếu, khớp đúng ngày hẹn; phiếu tiêm mà không ghi rõ → "". Không phải phiếu
    tiêm (tái khám thường) → None."""
    if not enc or not SLIP_RE.search(compact.fold(enc.get("type"))):
        return None
    for text in (enc.get("conclusion"), enc.get("reason")):
        for hit in APPT_TEXT_RE.finditer(text or ""):
            if _iso(hit.group(2)) == day:
                return hit.group(1).strip(" ,;.")
    return ""


# ------------------------------------------------------------------ lịch tham khảo (trẻ em)
SIX = r"6 ?(trong|in) ?1|6in1|hexaxim|infanrix|hexa"


@dataclass(frozen=True)
class Series:
    key: str
    label: str                                  # phòng bệnh gì
    pattern: str                                # regex trên tên vắc-xin + bệnh (đã bỏ dấu, chữ thường)
    doses: tuple[tuple[str, int], ...]          # (tên mũi, tuổi thường tiêm — tháng)
    how: str                                    # cách tiêm tóm tắt
    enough: tuple[int, int] | None = None       # (từ tháng tuổi, số mũi): bắt đầu muộn thì ít mũi hơn vẫn đủ
    every: int | None = None                    # đủ liều rồi thì nhắc lại mỗi chừng ấy tháng
    until: int | None = None                    # quá tuổi này (tháng) thì không tiêm/uống nữa
    later: bool = False                         # mũi đầu ở tuổi lớn: chưa tới tuổi thì chỉ nằm ở "các mốc sau này"
    variants: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = ()   # loại vắc-xin khác số mũi

    def slots(self, names: str) -> tuple[tuple[str, int], ...]:
        return next((d for rx, d in self.variants if re.search(rx, names)), self.doses)


SCHEDULE: list[Series] = [
    Series("lao", "Lao", r"\bbcg\b|\blao\b", (("Mũi duy nhất", 0),), "1 mũi trong tháng đầu sau sinh."),
    Series("6in1", "Bạch hầu – Ho gà – Uốn ván – Bại liệt – Hib",
           SIX + r"|5 ?(trong|in) ?1|pentaxim|tetraxim|adacel|boostrix|bach hau|ho ga|uon van|bai liet|\bhib\b|\bipv\b|\bopv\b",
           (("Mũi 1", 2), ("Mũi 2", 3), ("Mũi 3", 4), ("Nhắc 16 – 18 tháng", 16), ("Nhắc 4 – 6 tuổi", 48)),
           "6 trong 1 (hoặc 5 trong 1) lúc 2 – 3 – 4 tháng, nhắc lúc 16 – 18 tháng; nhắc bạch hầu – ho gà – uốn ván – "
           "bại liệt lúc 4 – 6 tuổi."),
    Series("vgb", "Viêm gan B", r"viem gan b\b|\bhbv\b|engerix|euvax|heberbiovac|hepavax|gene.?hbvax|" + SIX,
           (("Sơ sinh", 0), ("Mũi 2", 2), ("Mũi 3", 3), ("Mũi 4", 4)),
           "Mũi sơ sinh trong 24 giờ đầu; các mũi sau thường nằm trong 6 trong 1 lúc 2 – 3 – 4 tháng."),
    Series("rota", "Tiêu chảy do Rotavirus", r"rota", (("Liều 1", 2), ("Liều 2", 3)),
           "Uống 2 liều (Rotarix, Rotavin) hoặc 3 liều (RotaTeq) từ 6 tuần tuổi, xong trước 6 – 8 tháng tuổi.",
           until=8, variants=((r"rotateq", (("Liều 1", 2), ("Liều 2", 3), ("Liều 3", 4))),)),
    Series("phe-cau", "Phế cầu", r"phe cau|synflorix|prevenar|vaxneuvance|\bpcv|pneumo",
           (("Mũi 1", 2), ("Mũi 2", 3), ("Mũi 3", 4), ("Nhắc 12 – 15 tháng", 12)),
           "3 mũi lúc 2 – 3 – 4 tháng và 1 mũi nhắc lúc 12 – 15 tháng (bắt đầu muộn thì ít mũi hơn).", enough=(12, 2)),
    Series("nmc-b", "Não mô cầu nhóm B", r"nhom b\b|bexsero|mengoc|\bmen ?b\b", (("Mũi 1", 2), ("Mũi 2", 4), ("Nhắc", 12)),
           "2 mũi cơ bản cách nhau ít nhất 2 tháng và 1 mũi nhắc lúc 12 – 23 tháng (lịch tuỳ tuổi bắt đầu).",
           enough=(12, 2)),
    Series("nmc-acyw", "Não mô cầu A, C, Y, W", r"acyw|acwy|menquadfi|menactra|nimenrix|mencevax",
           (("Mũi 1", 9), ("Mũi 2", 12)),
           "Menactra: 2 mũi cách 3 tháng nếu bắt đầu lúc 9 – 23 tháng; MenQuadfi, Nimenrix: 1 mũi từ 12 tháng. Nhắc ở "
           "tuổi thiếu niên.", enough=(12, 1)),
    Series("cum", "Cúm mùa", r"\bcum\b|influ|vaxigrip|ivacflu|gc ?flu", (("Mũi 1", 6), ("Mũi 2", 7)),
           "Từ 6 tháng: năm đầu 2 mũi cách nhau 1 tháng, sau đó mỗi năm 1 mũi.", every=12),
    Series("soi", "Sởi – Quai bị – Rubella", r"\bsoi\b|quai bi|rubella|\bmmr\b|priorix|mvvac|m-m-r",
           (("Sởi 9 tháng", 9), ("Sởi – quai bị – rubella 12 tháng", 12), ("Nhắc 4 – 6 tuổi", 48)),
           "Sởi lúc 9 tháng, sởi – quai bị – rubella lúc 12 tháng, nhắc lúc 4 – 6 tuổi."),
    Series("thuy-dau", "Thuỷ đậu", r"thuy dau|varilrix|varivax|varicella", (("Mũi 1", 12), ("Mũi 2", 15)),
           "2 mũi từ 12 tháng, cách nhau ít nhất 3 tháng (hoặc mũi 2 lúc 4 – 6 tuổi)."),
    Series("vnnb", "Viêm não Nhật Bản", r"nhat ban|imojev|jeev|jevax", (("Mũi 1", 9), ("Nhắc", 21)),
           "Imojev: 1 mũi từ 9 tháng, nhắc sau 12 – 24 tháng. JEVAX, Jeev: 3 mũi.",
           variants=((r"jevax|jeev", (("Mũi 1", 12), ("Mũi 2", 12), ("Mũi 3", 24))),)),
    Series("vga", "Viêm gan A", r"viem gan a\b|avaxim|havrix|havax|twinrix", (("Mũi 1", 12), ("Mũi 2", 18)),
           "2 mũi từ 12 tháng, cách nhau 6 – 18 tháng."),
    Series("thuong-han", "Thương hàn", r"thuong han|typhim|typhoid", (("Mũi 1", 24),),
           "Từ 2 tuổi, nhắc mỗi 3 năm.", every=36),
    Series("sxh", "Sốt xuất huyết", r"sot xuat huyet|dengue|qdenga", (("Mũi 1", 48), ("Mũi 2", 51)),
           "Qdenga: từ 4 tuổi, 2 mũi cách nhau 3 tháng.", later=True),
    Series("hpv", "HPV (ung thư cổ tử cung và một số ung thư khác)", r"\bhpv\b|gardasil|cervarix",
           (("Mũi 1", 108), ("Mũi 2", 114)), "Từ 9 tuổi: 2 mũi cách 6 tháng nếu bắt đầu trước 15 tuổi.", later=True),
]
BY_KEY = {s.key: s for s in SCHEDULE}
_RX = {s.key: re.compile(s.pattern) for s in SCHEDULE}
CHILD_MONTHS = 16 * 12                 # lịch tham khảo chỉ áp dụng cho trẻ dưới 16 tuổi
AHEAD_DAYS = 365                       # mốc tham khảo trong 12 tháng tới → "cần tiêm tiếp theo"; xa hơn → "các mốc sau này"
OLD_HEN_DAYS = 365                     # hẹn đã qua quá 1 năm mà không thấy mũi nào → thôi nhắc


def series_of(text: str) -> list[str]:
    t = compact.fold(text)
    return [k for k, rx in _RX.items() if rx.search(t)]


# ------------------------------------------------------------------ tuổi
def months_old(birth: date, day: date) -> int:
    return (day.year - birth.year) * 12 + day.month - birth.month - (day.day < birth.day)


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def age_text(months: int) -> str:
    if months < 24:
        return f"{months} tháng" if months else "sơ sinh"
    y, r = divmod(months, 12)
    return f"{y} tuổi" + (f" {r} tháng" if r else "")


def age_label(birth: date | None, day: date | None) -> str | None:
    """Tuổi lúc tiêm: 'sơ sinh', '20 ngày tuổi', '9 tháng tuổi', '4 tuổi 2 tháng'."""
    if not birth or not day or day < birth:
        return None
    days = (day - birth).days
    if days <= 7:
        return "sơ sinh"
    if days < 31:
        return f"{days} ngày tuổi"
    mo = months_old(birth, day)
    return f"{mo} tháng tuổi" if mo < 24 else age_text(mo) if mo < 72 else f"{mo // 12} tuổi"


def dose_label(text: str | None) -> str | None:
    t = (text or "").strip()
    return f"Mũi {t}" if t.isdigit() else (t or None)


# ------------------------------------------------------------------ lộ trình
def given(imm_rows: list[dict], birth: date | None) -> list[dict]:
    """Các mũi ĐÃ tiêm, cũ → mới: ngày, tuổi lúc tiêm, tên, mũi thứ mấy, nơi tiêm, bệnh (series) khớp."""
    out = []
    for r in imm_rows:
        raw = r["resource_raw"]
        i = compact.immunization(r)
        if i.get("status") in SKIP:
            continue
        proto = (raw.get("protocolApplied") or [{}])[0] if isinstance(raw.get("protocolApplied"), list) else {}
        diseases = " ".join(t.get("text") or "" for t in proto.get("targetDisease") or [] if isinstance(t, dict))
        place = ((raw.get("performer") or [{}])[0].get("actor") or {}).get("display") if raw.get("performer") else None
        day = parse_day(i.get("date"))
        name = i.get("name") or "Vắc-xin"
        out.append({"date": i.get("date"), "name": name, "dose": dose_label(proto.get("doseNumberString")),
                    "age": age_label(birth, day), "months": months_old(birth, day) if birth and day else None,
                    "place": place if place and len(place) <= 50 else None,   # sổ chép nhiều mũi: "nơi" là cả câu mô tả
                    "series": series_of(f"{name} {diseases}"),
                    "sid": r.get("source_id"), "rid": r.get("source_resource_id")})
    return sorted(out, key=lambda d: d["date"] or "")


def appointments(imm_rows: list[dict], appt_rows: list[dict], enc_rows: list[dict], doses: list[dict],
                 today: date) -> list[dict]:
    """Mũi đã hẹn còn hiệu lực: ghi chú "Hẹn mũi kế tiếp" + lịch hẹn của phiếu tiêm chủng. Đã có mũi cùng bệnh tiêm
    SAU lúc hẹn → hẹn đã xong; hẹn đã qua mà chưa thấy mũi → quá hẹn (quá 1 năm thì thôi nhắc)."""
    items: list[dict] = []
    dose_of = {(d["sid"], d["rid"]): d["dose"] for d in doses}
    for v in vaccines_due(imm_rows):
        k = (dose_of.get((v["sid"], v["rid"])) or "").removeprefix("Mũi ")
        short = f"Mũi {int(k) + 1}" if k.isdigit() else "Mũi kế tiếp"
        what = v["name"] + (f" · mũi {int(k) + 1}" if k.isdigit() else "")
        items.append({"date": v["date"], "what": what, "short": short, "made": v["last"], "series": series_of(v["name"]),
                      "from": "ghi ở mũi tiêm " + (_dmy(v["last"]) if v.get("last") else "trước"),
                      "sid": v["sid"], "rid": v["rid"]})
    enc_of: dict[str, dict] = {}
    for r in enc_rows:
        enc_of.setdefault(r.get("source_id"), compact.encounter(r))
    for r in appt_rows:
        a = r["resource_raw"]
        day = (a.get("start") or "")[:10]
        enc = enc_of.get(r.get("source_id")) or {}
        what = slip_vaccine(enc, day) if day and a.get("status") in ("booked", "proposed", "pending", "arrived") else None
        if what is None:
            continue
        items.append({"date": day, "what": what or "Hẹn tiêm", "short": what or "Hẹn tiêm", "made": enc.get("date"),
                      "series": series_of(what),
                      "from": "phiếu tiêm " + (_dmy(enc["date"]) if enc.get("date") else "") +
                              (f" · {enc['facility']}" if enc.get("facility") else ""),
                      "sid": r.get("source_id"), "rid": r.get("source_resource_id")})
    out, seen = [], set()
    for h in sorted(items, key=lambda h: (h["date"], -len(h["series"]))):
        key = (h["date"], tuple(h["series"]) or compact.fold(h["what"]))
        if key in seen or any(o["date"] == h["date"] and set(o["series"]) & set(h["series"]) for o in out):
            continue
        seen.add(key)
        later_dose = [d for d in doses if d["date"] and h["made"] and d["date"] > h["made"]
                      and (set(d["series"]) & set(h["series"]) if h["series"] else True)]
        if later_dose:
            continue
        days = (date.fromisoformat(h["date"]) - today).days
        if days < -OLD_HEN_DAYS:
            continue
        m = re.search(r"mũi\s*(\d+)", h["what"], re.IGNORECASE)
        out.append({**h, "days": days, "overdue": days < 0, "dose_no": int(m.group(1)) if m else None})
    return out


def _dmy(day: str | None) -> str:
    d = parse_day(day)
    return d.strftime("%d/%m/%Y") if d else ""


def plan(imm_rows: list[dict], appt_rows: list[dict], enc_rows: list[dict], birth_date: str | None,
         today: date) -> dict:
    """Toàn bộ trang tiêm chủng. Trẻ dưới 16 tuổi: theo lịch tham khảo (mọi bệnh trong SCHEDULE); người lớn: chỉ các
    bệnh đã có mũi + hẹn trên phiếu + nhắc định kỳ (cúm…)."""
    birth = parse_day(birth_date)
    age_now = months_old(birth, today) if birth else None
    child = age_now is not None and age_now < CHILD_MONTHS
    doses = given(imm_rows, birth)
    hen = appointments(imm_rows, appt_rows, enc_rows, doses, today)
    series, ahead, later, gaps = [], [], [], []
    for s in SCHEDULE:
        mine = [d for d in doses if s.key in d["series"]]
        if not child and not mine:
            continue
        x = _series_state(s, mine, [h for h in hen if s.key in h["series"]], birth, age_now, today, child)
        if s.later and not mine and x["next"] and x["next"]["days"] > AHEAD_DAYS:
            later.append(x)             # HPV, sốt xuất huyết: còn xa → chỉ là mốc, không chiếm chỗ trong lộ trình
            continue
        series.append(x)
        nx = x["next"]
        if x["status"] == "none" and not x["hen"]:
            gaps.append(x)
        elif nx and nx["source"] != "hen":
            (ahead if nx["days"] <= AHEAD_DAYS else later).append(x)
    # vắc-xin không thuộc bệnh nào trong lịch: mỗi tên một nhóm
    other: dict[str, list[dict]] = {}
    for d in doses:
        if not d["series"]:
            other.setdefault(compact.fold(d["name"]), []).append(d)
    for ds in other.values():
        series.append({"key": "khac-" + compact.fold(ds[0]["name"]), "label": ds[0]["name"], "how": None,
                       "status": "done", "status_text": f"{len(ds)} mũi", "doses": ds, "names": [ds[0]["name"]],
                       "dots": [{"state": "done", "label": d["dose"] or f"Mũi {i + 1}", "date": d["date"], "age": d["age"]}
                                for i, d in enumerate(ds)],
                       "next": None, "hen": [], "missing_before": 0})
    nxt = sorted([{**h, "kind": "hen", "labels": [BY_KEY[k].label for k in h["series"]]} for h in hen] +
                 [{**x["next"], "kind": "ref", "labels": [x["label"]], "series": [x["key"]]} for x in ahead],
                 key=lambda n: n["date"])
    order = {"none": 0, "partial": 1, "late": 2, "upcoming": 3, "repeat": 4, "adult": 5, "done": 5}
    return {"child": child, "age_now": age_now, "age_text": age_text(age_now) if age_now is not None else None,
            "doses": doses, "by_visit": _by_visit(doses), "next": nxt, "hen": hen,
            "series": sorted(series, key=lambda x: (order.get(x["status"], 9), x["next"]["date"] if x["next"] else "9")),
            "gaps": gaps, "later": sorted(later, key=lambda x: x["next"]["date"] if x["next"] else "9"),
            "missing_before": [x for x in series if x["missing_before"]],
            "count": len(doses), "kinds": len({d["name"] for d in doses})}


def _series_state(s: Series, mine: list[dict], hen: list[dict], birth: date | None, age_now: int | None,
                  today: date, child: bool) -> dict:
    names = list(dict.fromkeys(d["name"] for d in mine))
    slots = s.slots(compact.fold(" ".join(names)))
    n = len(mine)
    complete = n >= len(slots) or bool(
        s.enough and n >= s.enough[1] and any((d["months"] or 0) >= s.enough[0] for d in mine))
    if not child:
        status = "repeat" if s.every else "adult"
    elif complete:
        status = "repeat" if s.every else "done"
    elif n == 0:
        status = ("late" if s.until and age_now is not None and age_now > s.until else
                  "none" if age_now is not None and age_now >= slots[0][1] else "upcoming")
    else:
        status = "partial"
    nx = None
    if hen:
        h = hen[0]
        nx = {"date": h["date"], "days": h["days"], "what": h["what"], "short": h["short"], "source": "hen",
              "from": h["from"], "overdue": h["overdue"]}
    elif status == "repeat" and mine and mine[-1]["date"]:
        d = add_months(date.fromisoformat(mine[-1]["date"]), s.every)
        what = "Nhắc hằng năm" if s.every == 12 else f"Nhắc sau {s.every // 12} năm"
        nx = {"date": d.isoformat(), "days": (d - today).days, "source": "ref", "overdue": d < today,
              "what": what, "short": what}
    elif child and birth and status in ("partial", "upcoming", "none") and n < len(slots):
        label, at = slots[n]
        d = add_months(birth, at)
        if n and mine[-1]["date"]:
            d = max(d, add_months(date.fromisoformat(mine[-1]["date"]), 1))
        nx = {"date": d.isoformat(), "days": (d - today).days, "source": "ref", "overdue": d < today,
              "what": label + (f" (thường lúc {age_text(at)})" if at else ""), "short": label}
    # hẹn "mũi 4" mà hồ sơ chưa có đủ 3 mũi trước → trang sổ chưa chụp / chưa nhập. Viêm gan B: mũi sơ sinh + các mũi
    # nằm trong 6 trong 1 → hẹn "6 trong 1 mũi 4" nghĩa là đã có 4 mũi viêm gan B trước đó.
    want = max((h["dose_no"] or 0) for h in hen) if hen else 0
    before = want if s.key == "vgb" and any(re.search(SIX, compact.fold(h["what"])) for h in hen) else want - 1
    missing = max(0, before - n) if want else 0
    dots, used = [], set()
    for i, d in enumerate(mine):
        # nhãn ghi trên sổ ("Mũi 1"); sổ ghi trùng (sởi 9 tháng và MMR 12 tháng đều "Mũi 1") → tên mũi theo lịch
        label = d["dose"] if d["dose"] and d["dose"] not in used else slots[i][0] if i < len(slots) else f"Mũi {i + 1}"
        used.add(label)
        dots.append({"state": "done", "label": label, "date": d["date"], "age": d["age"]})
    dots += [{"state": "missing", "label": slots[i][0] if i < len(slots) else f"Mũi {i + 1}"} for i in range(n, n + missing)]
    if nx:
        dots.append({"state": "next", "label": nx["short"], "date": nx["date"], "overdue": nx["overdue"],
                     "source": nx["source"]})
    if child and not complete:
        dots += [{"state": "todo", "label": lb, "at": age_text(at)} for lb, at in slots[len(dots):]]
    text = {"done": f"Đủ {n} mũi" if n >= len(slots) else "Đủ liều cơ bản",
            "repeat": f"Đã tiêm {n} mũi · nhắc định kỳ",
            "partial": f"Đã tiêm {n}/{len(slots)} mũi",
            "none": "Đã hẹn — hồ sơ chưa có mũi nào" if hen else "Chưa có trong hồ sơ",
            "upcoming": f"Từ {age_text(slots[0][1])}",
            "late": "Chưa có trong hồ sơ — nay đã quá tuổi",
            "adult": f"{n} mũi" + (f" · gần nhất {_dmy(mine[-1]['date'])}" if mine and mine[-1]["date"] else "")}[status]
    return {"key": s.key, "label": s.label, "how": s.how, "status": status, "status_text": text, "doses": mine,
            "names": names, "dots": dots, "next": nx, "hen": hen, "missing_before": missing}


def _by_visit(doses: list[dict]) -> list[dict]:
    """Lộ trình đã tiêm: mỗi NGÀY tiêm một mốc (cũ → mới), kèm tuổi lúc đó."""
    out: list[dict] = []
    for d in doses:
        if out and out[-1]["date"] == d["date"]:
            out[-1]["items"].append(d)
        else:
            out.append({"date": d["date"], "age": d["age"], "items": [d]})
    for v in out:
        v["places"] = list(dict.fromkeys(d["place"] for d in v["items"] if d["place"]))
    return out
