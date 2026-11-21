"""Theo dõi từng người: đánh giá chỉ số chính so với ngưỡng, xu hướng so với lần đo trước, và gom thành MỘT trạng
thái cho mỗi thành viên kèm lý do cụ thể ("Huyết áp 154/110 cao — đo 11/08/2018, nên đo lại").

Ngưỡng lấy theo thứ tự (và giao diện luôn ghi rõ lấy từ đâu):
  1. đánh giá ghi trên phiếu (H / L / Cao / Thấp…)
  2. khoảng tham chiếu ghi trên phiếu ("3,9 - 6,4")
  3. ngưỡng tham khảo CHUNG cho người lớn (bảng dưới) — để chỉ số không có ngưỡng (vd huyết áp Synthea) vẫn được xét.
Đây là số liệu để theo dõi, không thay chẩn đoán: người có bệnh nền có mục tiêu riêng do bác sĩ đặt.
"""
from __future__ import annotations

from datetime import date
from urllib.parse import quote

from .. import compact
from .panels import group_tiles, panel_groups

STALE_DAYS = 365
SOON_DAYS = 30

HIGH = {"high", "cao", "h", "hh", "rất cao", "critical high"}
LOW = {"low", "thấp", "l", "ll", "rất thấp", "critical low"}
ABNORMAL = {"abnormal", "bất thường", "a", "aa"}
NORMAL = {"normal", "bình thường", "n"}

# (đơn vị chữ thường) → (dưới mức này = THẤP, từ mức này = HƠI CAO, từ mức này = CAO); None = không xét chiều đó
GENERIC: dict[str, dict[str, tuple]] = {
    "Đường huyết": {"mmol/l": (3.9, None, 7.0), "mg/dl": (70, None, 126)},          # ngưỡng lúc đói
    "HbA1c": {"%": (None, 5.7, 6.5)},                                                   # 5,7–6,4: tiền đái tháo đường
    "LDL-C": {"mmol/l": (None, 3.4, 4.1), "mg/dl": (None, 130, 160)},
    "Cholesterol": {"mmol/l": (None, 5.2, 6.2), "mg/dl": (None, 200, 240)},
    "Triglycerid": {"mmol/l": (None, 1.7, 2.3), "mg/dl": (None, 150, 200)},
    "BMI": {"kg/m2": (18.5, 23.0, 25.0), "kg/m^2": (18.5, 23.0, 25.0)},               # chuẩn châu Á – Thái Bình Dương
}
GENERIC_NOTE = {"Đường huyết": "ngưỡng lúc đói", "BMI": "chuẩn người châu Á"}
# Nhãn riêng cho từng chỉ số (mặc định: Cao / Hơi cao / Thấp / Trong ngưỡng)
LABELS = {"BMI": {"high": "Béo phì", "borderline": "Thừa cân", "low": "Gầy", "normal": "Bình thường"},
          "Huyết áp": {"high": "Cao", "borderline": "Bình thường cao", "low": "Thấp", "normal": "Bình thường"},
          "HbA1c": {"borderline": "Tiền ĐTĐ"}}
DEFAULT_LABELS = {"high": "Cao", "borderline": "Hơi cao", "low": "Thấp", "normal": "Trong ngưỡng", "abnormal": "Bất thường"}
# status → mức: out (ngoài ngưỡng) / borderline / ok
LEVEL = {"high": "out", "low": "out", "abnormal": "out", "borderline": "borderline", "normal": "ok"}


def _num(text) -> str:
    return f"{text:g}".replace(".", ",")


def bp_parts(value) -> tuple[float | None, float | None]:
    """Huyết áp (danh sách thành phần) → (tâm thu, tâm trương)."""
    sys_, dia = None, None
    for c in value if isinstance(value, list) else []:
        v = c.get("value") if isinstance(c, dict) else None
        if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)):
            continue
        n = compact.fold(c.get("name"))
        if "tam thu" in n or "systolic" in n:
            sys_ = float(v["value"])
        elif "tam truong" in n or "diastolic" in n:
            dia = float(v["value"])
    return sys_, dia


def _unit(o: dict) -> str:
    v = o.get("value")
    return ((v.get("unit") if isinstance(v, dict) else "") or "").strip().lower()


def assess(label: str, o: dict, num: float | None, ref: str | None, parse_ref) -> dict:
    """→ {status, basis, basis_text, lo, hi}. status: high | low | abnormal | borderline | normal | None."""
    interp = compact.fold(o.get("interpretation")) if o.get("interpretation") else ""
    raw_interp = (o.get("interpretation") or "").strip().lower()
    for words, status in ((HIGH, "high"), (LOW, "low"), (ABNORMAL, "abnormal"), (NORMAL, "normal")):
        if raw_interp in words or interp in {compact.fold(w) for w in words}:
            lo, hi = parse_ref(ref)
            return {"status": status, "basis": "phieu", "basis_text": "theo đánh giá trên phiếu"
                    + (f" (tham chiếu {ref})" if ref else ""), "lo": lo, "hi": hi}
    lo, hi = parse_ref(ref)
    if num is not None and (lo is not None or hi is not None):
        status = "high" if hi is not None and num > hi else "low" if lo is not None and num < lo else "normal"
        return {"status": status, "basis": "phieu", "basis_text": f"tham chiếu trên phiếu {ref}", "lo": lo, "hi": hi}
    if label == "Huyết áp":
        s, d = bp_parts(o.get("value"))
        if s is None or d is None:
            return {"status": None, "basis": None, "basis_text": "", "lo": None, "hi": None}
        status = ("high" if s >= 140 or d >= 90 else "low" if s < 90 or d < 60
                  else "borderline" if s >= 130 or d >= 85 else "normal")
        return {"status": status, "basis": "chung", "basis_text": "ngưỡng chung: dưới 140/90 mmHg (người lớn)",
                "lo": 90.0, "hi": 140.0}
    rule = GENERIC.get(label, {}).get(_unit(o))
    if rule and num is not None:
        low, warn, high = rule
        status = ("high" if high is not None and num >= high else "low" if low is not None and num < low
                  else "borderline" if warn is not None and num >= warn else "normal")
        upper = warn if warn is not None else high
        parts = [f"từ {_num(low)}" if low is not None else "", f"dưới {_num(upper)}" if upper is not None else ""]
        note = GENERIC_NOTE.get(label)
        text = "ngưỡng chung: " + " ".join(p for p in parts if p) + f" {o['value'].get('unit') or ''}".rstrip() \
            + (f" ({note})" if note else "")
        return {"status": status, "basis": "chung", "basis_text": text, "lo": low, "hi": upper}
    return {"status": None, "basis": None, "basis_text": "", "lo": None, "hi": None}


def _distance(v: float, lo: float | None, hi: float | None) -> float:
    if hi is not None and v > hi:
        return v - hi
    if lo is not None and v < lo:
        return lo - v
    return 0.0


def delta(cur: float | None, prev: float | None, prev_date: str | None, lo, hi, unit: str) -> dict | None:
    """So với lần đo trước. dir: better (về gần ngưỡng) | worse (xa ngưỡng hơn) | flat — 'tăng' không mặc nhiên là tốt
    hay xấu: cân nặng tăng là xấu khi đang béo phì, nhưng tốt khi đang gầy."""
    if cur is None or prev is None:
        return None
    diff = cur - prev
    if abs(diff) < 1e-9:
        return {"text": f"không đổi so với {_mmyy(prev_date)}", "dir": "flat", "arrow": "＝"}
    d0, d1 = _distance(prev, lo, hi), _distance(cur, lo, hi)
    direction = "better" if d1 < d0 - 1e-9 else "worse" if d1 > d0 + 1e-9 else "flat"
    mag = f"{abs(diff):.1f}".rstrip("0").rstrip(".").replace(".", ",")
    return {"text": f"{mag} {unit} so với {_mmyy(prev_date)}".replace("  ", " "), "dir": direction,
            "arrow": "▲" if diff > 0 else "▼"}


def _mmyy(iso: str | None) -> str:
    return f"{iso[5:7]}/{iso[:4]}" if iso and len(iso) >= 7 else "lần trước"


def label_for(label: str, status: str | None) -> str:
    if not status:
        return ""
    return LABELS.get(label, {}).get(status) or DEFAULT_LABELS[status]


def days_since(iso: str | None, today: date) -> int | None:
    try:
        return (today - date.fromisoformat(str(iso)[:10])).days
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ gom thành trạng thái của MỘT người
STATUS = {  # mức → (nhãn, icon, thứ tự ưu tiên)
    "critical": ("Cần chú ý", "alert", 0),
    "warning": ("Nên theo dõi", "activity", 1),
    "stale": ("Thiếu số liệu mới", "clock", 2),
    "unknown": ("Chưa có chỉ số", "info", 3),
    "good": ("Ổn định", "check", 4),
}


def member_status(view: dict, doses: dict | None = None, today: date | None = None) -> dict:
    """view: kết quả member_view. doses: doses_for_day (cả nhà) — lọc theo người. → {level, label, icon, rank,
    reasons:[{sev, icon, text, href?}], summary}"""
    today = today or date.today()
    m = view["member"]
    metrics = view.get("metrics") or []
    reasons: list[dict] = []
    lab = f"/thanh-vien/{m['id']}/xet-nghiem/"

    out_recent = [x for x in metrics if x.get("level") == "out" and not x.get("stale")]
    out_old = [x for x in metrics if x.get("level") == "out" and x.get("stale")]
    border = [x for x in metrics if x.get("level") == "borderline" and not x.get("stale")]
    # Một dòng cho mỗi NHÓM (số liệu cụ thể đã nằm trong ô chỉ số bên dưới — không lặp lại)
    def one(x: dict) -> str:
        return (f"{x['label']} ({x['status_label'].lower()}"
                + (", đang xấu đi" if (x.get("delta") or {}).get("dir") == "worse" else "") + ")")

    def parts(xs: list[dict]) -> list[str]:
        """Chỉ số cùng nhóm (tinh dịch đồ, công thức máu…) nêu một lần: 'Tinh dịch đồ (3 chỉ số)'."""
        return [one(g["items"][0]) if g["panel"] is None else f"{g['panel']['name']} ({len(g['items'])} chỉ số)"
                for g in panel_groups(xs)]

    def names(xs: list[dict]) -> str:
        return " · ".join(parts(xs))

    def href(xs: list[dict]) -> str:
        groups = panel_groups(xs)
        if len(groups) == 1 and groups[0]["panel"] is not None:
            return f"/thanh-vien/{m['id']}/nhom-xet-nghiem/{groups[0]['panel']['key']}"
        return lab + quote(xs[0]["key"], safe="") if len(xs) == 1 else lab.rstrip("/")

    def names_n(xs: list[dict], n: int = 4) -> str:
        ps = parts(xs)
        return " · ".join(ps[:n]) + (f" và {len(ps) - n} mục khác" if len(ps) > n else "")
    # xét nghiệm ngoài nhóm chỉ số chính mà phiếu đánh dấu ngoài ngưỡng (tiểu cầu, men gan, M2BPGi…)
    notable = view.get("notable") or []
    lab_recent = [x for x in notable if not x.get("stale")]
    lab_old = [x for x in notable if x.get("stale")]
    if out_recent:
        reasons.append({"sev": "critical", "icon": "alert", "href": href(out_recent),
                        "text": f"Ngoài ngưỡng: {names(out_recent)}"})
    if lab_recent:
        reasons.append({"sev": "warning", "icon": "flask", "href": href(lab_recent),
                        "text": f"Xét nghiệm ngoài ngưỡng trên phiếu: {names_n(lab_recent)}"})
    if border:
        reasons.append({"sev": "warning", "icon": "activity", "href": href(border),
                        "text": f"Giáp ngưỡng: {names(border)}"})
    if out_old or lab_old:
        reasons.append({"sev": "warning", "icon": "clock", "href": href(out_old + lab_old),
                        "text": f"Ngoài ngưỡng ở lần đo cũ: {names_n(out_old + lab_old)} — nên đo lại"})

    mine = [i for s in (doses or {}).get("slots", []) for i in s["items"] if i.get("member_id") == m["id"]]
    late = [i for i in mine if i.get("late")]
    if late:
        reasons.append({"sev": "warning", "icon": "pill", "href": "/nhac-thuoc",
                        "text": f"{len(late)} liều thuốc hôm nay đã quá giờ chưa uống"})
    soon = (date.fromordinal(today.toordinal() + SOON_DAYS)).isoformat()
    for a in [a for a in view.get("appointments") or [] if a["date"] <= soon][:2]:
        reasons.append({"sev": "info", "icon": "calendar", "text": f"Lịch hẹn {_dmy(a['date'])}: {a['what']}"})

    dates = [x["date"] for x in metrics + notable if x.get("date")] + list(view.get("visit_dates") or [])
    last = max(dates) if dates else None
    age = days_since(last, today)
    stale_all = age is not None and age > STALE_DAYS
    if stale_all:
        reasons.append({"sev": "info", "icon": "clock",
                        "text": f"Số liệu gần nhất từ {_dmy(last)} — cập nhật khi có lần khám mới"})

    if out_recent:
        level = "critical"
    elif border or out_old or late or lab_recent or lab_old:
        level = "warning"
    elif stale_all:
        level = "stale"
    elif not metrics and not notable:
        level = "unknown"
    else:
        level = "good"
    if level == "good":
        reasons.insert(0, {"sev": "good", "icon": "check",
                           "text": "Các chỉ số đo gần nhất đều trong ngưỡng"})
    label, icon, rank = STATUS[level]
    # ô chỉ số — điều đáng chú ý LÊN ĐẦU: chỉ số chính ngoài ngưỡng (mới), xét nghiệm khác ngoài ngưỡng trên phiếu (mới,
    # quan trọng trước), giáp ngưỡng, ngoài ngưỡng ở lần đo cũ, rồi phần còn lại (giữ thứ tự KEY_METRICS trong cùng mức)
    rest = [x for x in metrics if x not in out_recent + border + out_old]
    tiles = group_tiles(out_recent + lab_recent + border + out_old + lab_old + rest)
    return {"level": level, "label": label, "icon": icon, "rank": rank, "reasons": reasons, "tiles": tiles,
            "last": last, "late_doses": len(late), "doses_today": len(mine),
            "taken_today": sum(1 for i in mine if i.get("taken"))}


def _dmy(iso: str | None) -> str:
    if not iso or len(iso) < 10:
        return iso or "?"
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"
