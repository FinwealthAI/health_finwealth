"""Theo dõi từng người: đánh giá chỉ số chính so với ngưỡng, xu hướng so với lần đo trước, và gom thành MỘT trạng
thái cho mỗi thành viên kèm lý do cụ thể ("Huyết áp 154/110 cao — đo 11/08/2018, nên đo lại").

Ngưỡng lấy theo thứ tự (và giao diện luôn ghi rõ lấy từ đâu):
  1. đánh giá ghi trên phiếu (H / L / Cao / Thấp…)
  2. khoảng tham chiếu ghi trên phiếu ("3,9 - 6,4")
  3. ngưỡng tham khảo CHUNG cho người lớn (bảng dưới) — để chỉ số không có ngưỡng (vd huyết áp Synthea) vẫn được xét.
Đây là số liệu để theo dõi, không thay chẩn đoán: người có bệnh nền có mục tiêu riêng do bác sĩ đặt.
"""
from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import quote

from .. import labvalues
from ..dates import days_between
from ..fmt import dmy, mmyy, num
from .panels import group_tiles, panel_groups

STALE_DAYS = 365
SOON_DAYS = 30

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


def _unit(o: dict) -> str:
    return (labvalues.unit(o.get("value")) or "").strip().lower()


NO_ASSESSMENT = {"status": None, "basis": None, "basis_text": "", "lo": None, "hi": None}


def assess(label: str, o: dict, value: float | None, ref: str | None, gender: str | None = None) -> dict:
    """→ {status, basis, basis_text, lo, hi}. status: high | low | abnormal | borderline | normal | None.
    Thứ tự: đánh giá trên phiếu → khoảng tham chiếu trên phiếu → ngưỡng chung (GENERIC / huyết áp)."""
    lo, hi = labvalues.parse_range(ref, gender=gender)
    status = labvalues.interp_status(o.get("interpretation"))
    if status:
        return {"status": status, "basis": "phieu", "basis_text": "theo đánh giá trên phiếu"
                + (f" (tham chiếu {ref})" if ref else ""), "lo": lo, "hi": hi}
    status = labvalues.outside(value, lo, hi, labvalues.comparator(o.get("value")))
    if status:
        return {"status": status, "basis": "phieu", "basis_text": f"tham chiếu trên phiếu {ref}", "lo": lo, "hi": hi}
    if label == "Huyết áp":
        s, d = labvalues.bp_parts(o.get("value"))
        if s is None or d is None:
            return NO_ASSESSMENT
        status = ("high" if s >= 140 or d >= 90 else "low" if s < 90 or d < 60
                  else "borderline" if s >= 130 or d >= 85 else "normal")
        return {"status": status, "basis": "chung", "basis_text": "ngưỡng chung: dưới 140/90 mmHg (người lớn)",
                "lo": 90.0, "hi": 140.0}
    rule = GENERIC.get(label, {}).get(_unit(o))
    if rule and value is not None:
        low, warn, high = rule
        status = ("high" if high is not None and value >= high else "low" if low is not None and value < low
                  else "borderline" if warn is not None and value >= warn else "normal")
        upper = warn if warn is not None else high
        parts = [f"từ {num(low)}" if low is not None else "", f"dưới {num(upper)}" if upper is not None else ""]
        note = GENERIC_NOTE.get(label)
        text = "ngưỡng chung: " + " ".join(p for p in parts if p) + f" {labvalues.unit(o.get('value')) or ''}".rstrip() \
            + (f" ({note})" if note else "")
        return {"status": status, "basis": "chung", "basis_text": text, "lo": low, "hi": upper}
    return NO_ASSESSMENT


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
        return {"text": f"không đổi so với {mmyy(prev_date)}", "dir": "flat", "arrow": "＝"}
    d0, d1 = _distance(prev, lo, hi), _distance(cur, lo, hi)
    direction = "better" if d1 < d0 - 1e-9 else "worse" if d1 > d0 + 1e-9 else "flat"
    return {"text": f"{num(round(abs(diff), 1))} {unit} so với {mmyy(prev_date)}".replace("  ", " "), "dir": direction,
            "arrow": "▲" if diff > 0 else "▼"}


def label_for(label: str, status: str | None) -> str:
    if not status:
        return ""
    return LABELS.get(label, {}).get(status) or DEFAULT_LABELS[status]


def days_since(iso: str | None, today: date) -> int | None:
    return days_between(iso, today)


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

    out_recent = [x for x in metrics if x.get("level") == "out" and not x.get("stale")]
    out_old = [x for x in metrics if x.get("level") == "out" and x.get("stale")]
    border = [x for x in metrics if x.get("level") == "borderline" and not x.get("stale")]
    # xét nghiệm ngoài nhóm chỉ số chính mà phiếu đánh dấu ngoài ngưỡng (tiểu cầu, men gan, M2BPGi…)
    notable = view.get("notable") or []
    lab_recent = [x for x in notable if not x.get("stale")]
    lab_old = [x for x in notable if x.get("stale")]
    if out_recent:
        reasons.append({"sev": "critical", "icon": "alert", "href": group_href(m["id"], out_recent),
                        "text": f"Ngoài ngưỡng: {group_names(out_recent)}"})
    if lab_recent:
        reasons.append({"sev": "warning", "icon": "flask", "href": group_href(m["id"], lab_recent),
                        "text": f"Xét nghiệm ngoài ngưỡng trên phiếu: {group_names(lab_recent, 4)}"})
    if border:
        reasons.append({"sev": "warning", "icon": "activity", "href": group_href(m["id"], border),
                        "text": f"Giáp ngưỡng: {group_names(border)}"})
    if out_old or lab_old:
        reasons.append({"sev": "warning", "icon": "clock", "href": group_href(m["id"], out_old + lab_old),
                        "text": f"Ngoài ngưỡng ở lần đo cũ: {group_names(out_old + lab_old, 4)} — nên đo lại"})

    mine = [i for s in (doses or {}).get("slots", []) for i in s["items"] if i.get("member_id") == m["id"]]
    late = [i for i in mine if i.get("late")]
    if late:
        reasons.append({"sev": "warning", "icon": "pill", "href": "/nhac-thuoc",
                        "text": f"{len(late)} liều thuốc hôm nay đã quá giờ chưa uống"})
    soon = (today + timedelta(days=SOON_DAYS)).isoformat()
    for a in [a for a in view.get("appointments") or [] if a["date"] <= soon][:2]:
        reasons.append({"sev": "info", "icon": "calendar", "text": f"Lịch hẹn {dmy(a['date'])}: {a['what']}"})

    dates = [x["date"] for x in metrics + notable if x.get("date")] + list(view.get("visit_dates") or [])
    last = max(dates) if dates else None
    age = days_since(last, today)
    stale_all = age is not None and age > STALE_DAYS
    if stale_all:
        reasons.append({"sev": "info", "icon": "clock",
                        "text": f"Số liệu gần nhất từ {dmy(last)} — cập nhật khi có lần khám mới"})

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
            "taken_today": sum(1 for i in mine if i.get("taken")),
            "out_recent": out_recent, "lab_recent": lab_recent, "border": border, "out_old": out_old, "lab_old": lab_old}


# ------------------------------------------------------------------ gọi tên một nhóm chỉ số (lý do, việc cần làm)
def _one(x: dict) -> str:
    return (f"{x['label']} ({x['status_label'].lower()}"
            + (", đang xấu đi" if (x.get("delta") or {}).get("dir") == "worse" else "") + ")")


def group_parts(xs: list[dict]) -> list[str]:
    """Một dòng cho mỗi NHÓM: chỉ số cùng nhóm (tinh dịch đồ, công thức máu…) nêu một lần: 'Tinh dịch đồ (3 chỉ số)'."""
    return [_one(g["items"][0]) if g["panel"] is None else f"{g['panel']['name']} ({len(g['items'])} chỉ số)"
            for g in panel_groups(xs)]


def group_names(xs: list[dict], n: int | None = None) -> str:
    ps = group_parts(xs)
    if n is None or len(ps) <= n:
        return " · ".join(ps)
    return " · ".join(ps[:n]) + f" và {len(ps) - n} mục khác"


def group_href(mid: str, xs: list[dict]) -> str:
    """Một chỉ số → trang chỉ số đó; một nhóm → trang nhóm; nhiều → danh sách xét nghiệm của người đó."""
    lab = f"/thanh-vien/{mid}/xet-nghiem/"
    groups = panel_groups(xs)
    if len(groups) == 1 and groups[0]["panel"] is not None:
        return f"/thanh-vien/{mid}/nhom-xet-nghiem/{groups[0]['panel']['key']}"
    return lab + quote(xs[0]["key"], safe="") if len(xs) == 1 else lab.rstrip("/")
