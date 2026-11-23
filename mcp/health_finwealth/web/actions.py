"""Việc cần làm của cả nhà — ô đầu trang Tổng quan. Mỗi việc là MỘT câu có hành động, gắn người, có hạn và chỗ bấm.

Chỉ GHÉP từ các nơi giữ quy tắc, không tự đặt quy tắc mới:
  * tái khám — lịch hẹn ghi trên phiếu (health_view.followups): quá hẹn, hôm nay / ngày mai, trong 30 ngày tới
  * thuốc — liều hôm nay quá giờ (reminders.doses_for_day); đơn của bệnh cần theo dõi sắp hết / vừa hết
    (health_view.prescription_days); đơn còn trong đợt chưa đặt nhắc uống (chỉ chủ kho — tài khoản chỉ xem không lập
    lịch được)
  * chỉ số — ngoài ngưỡng mà chưa có lịch tái khám → hỏi bác sĩ; có lịch rồi → nhắc mang kết quả theo; chỉ số chính
    ngoài ngưỡng ở lần đo cũ → đo lại (watch.member_status)
  * bệnh cần theo dõi lâu không có phiếu khám nào nhắc tới (conditions.tracked, `recheck`)
  * mũi tiêm phiếu đã hẹn (health_view.vaccines_due)
  * bồi thường sắp hết hạn nộp / chờ bổ sung, phiếu chưa lưu (chỉ chủ kho)
Mức: urgent (làm ngay) → soon (trong tuần) → later (nên làm); cùng mức thì hạn sớm trước.
"""
from __future__ import annotations

from datetime import date

from ..dates import days_between
from ..fmt import dmy, mmyy, short_name, vnd, weekday_dmy
from . import watch

LEVELS = {"urgent": ("Làm ngay", 0), "soon": ("Trong tuần", 1), "later": ("Nên làm", 2)}
FOLLOWUP_AHEAD = 30       # tái khám trong chừng này ngày tới mới thành việc cần làm (xa hơn: ô Lịch tái khám)
RX_ENDING = 5             # đơn bệnh mạn còn ≤ chừng này ngày → nhắc lấy thuốc
RX_ENDED = 30             # đơn bệnh mạn đã hết trong chừng này ngày, chưa có đơn mới → nhắc
VACCINE_AHEAD, VACCINE_LATE = 45, 180
CLAIM_AHEAD = 7


def when(days: int | None) -> str | None:
    """Nhãn hạn: -5 → 'Quá 5 ngày', 0 → 'Hôm nay', 1 → 'Ngày mai', 4 → 'Còn 4 ngày'."""
    if days is None:
        return None
    return f"Quá {-days} ngày" if days < 0 else "Hôm nay" if days == 0 else "Ngày mai" if days == 1 else f"Còn {days} ngày"


def _join(xs: list[str], n: int = 3) -> str:
    return ", ".join(xs[:n]) + (f" +{len(xs) - n}" if len(xs) > n else "")


def _act(level: str, icon: str, title: str, detail: str = "", href: str | None = None, member: dict | None = None,
         due: str | None = None, days: int | None = None, slot: str | None = None, badge: str | None = None) -> dict:
    return {"level": level, "level_label": LEVELS[level][0], "icon": icon, "title": title, "detail": detail,
            "href": href, "member": member, "slot": slot, "due": due, "badge": badge or when(days),
            "late": days is not None and days < 0}


def member_actions(v: dict, w: dict, doses: dict | None, today: date, slot: str | None = None,
                   covered: set[str] | None = None) -> list[dict]:
    """Việc cần làm của MỘT người. v: health_view.member_view; w: watch.member_status; covered: thuốc đã có lịch nhắc
    (None = tài khoản chỉ xem → không có việc "đặt nhắc")."""
    m = v["member"]
    page = f"/thanh-vien/{m['id']}"
    out: list[dict] = []

    def add(*a, **k):
        out.append(_act(*a, member=m, slot=slot, **k))

    # --- uống thuốc hôm nay
    late = [i for s in (doses or {}).get("slots", []) for i in s["items"] if i.get("member_id") == m["id"] and i.get("late")]
    if late:
        add("urgent", "pill", f"{len(late)} liều thuốc đã quá giờ, chưa uống",
            _join([f"{i['med_name']} ({i['slot']})" for i in late]), "/nhac-thuoc", badge="Hôm nay")

    # --- tái khám
    for a in v.get("missed") or []:
        if a.get("vaccine") is not None:          # hẹn của phiếu tiêm chủng → mục tiêm chủng bên dưới
            continue
        where = " · ".join(x for x in (a.get("facility"), a.get("for") and "khám lại: " + _join(a["for"], 2)) if x)
        add("urgent", "calendar", f"Quá hẹn tái khám {dmy(a['date'])}",
            (where + " — " if where else "") + "chưa thấy quay lại nơi hẹn. Gọi đặt lại lịch; đã khám rồi thì nhập phiếu.",
            page + "/dong-thoi-gian", due=a["date"], days=a["days"])
    bring = watch.group_names(w.get("out_recent") or [], 3)
    for a in v.get("appointments") or []:
        if a["days"] is None or a["days"] > FOLLOWUP_AHEAD or a.get("vaccine") is not None:
            continue
        level = "urgent" if a["days"] <= 1 else "soon" if a["days"] <= 7 else "later"
        parts = [a.get("facility"), a.get("for") and "khám lại: " + _join(a["for"], 2),
                 bring and f"mang theo kết quả: {bring}"]
        add(level, "calendar", f"Tái khám {weekday_dmy(a['date'])}", " · ".join(x for x in parts if x),
            page + "/dong-thoi-gian", due=a["date"], days=a["days"])
    next_visit = min((a["date"] for a in v.get("appointments") or [] if a.get("vaccine") is None), default=None)

    # --- thuốc của bệnh cần theo dõi: sắp hết / vừa hết mà chưa có đơn mới
    rx = next((r for r in v.get("rx_days") or [] if r["chronic"]), None)
    if rx and rx["end"]:
        left = days_between(today, rx["end"])
        src = f"Đơn {dmy(rx['date'])}" + (f" · {rx['facility']}" if rx.get("facility") else "")
        what = _join(rx["chronic"], 2)
        covered_by_visit = next_visit is not None and next_visit <= rx["end"]
        if rx["in_course"] and left is not None and left < RX_ENDING and not covered_by_visit:
            add("urgent" if left <= 1 else "soon", "pill", f"Thuốc {what} sắp hết ({dmy(rx['end'])})",
                f"{src} — đi tái khám lấy thuốc trước khi hết.", "/nhac-thuoc", due=rx["end"], days=left)
        elif not rx["in_course"] and left is not None and -RX_ENDED <= left < 0:
            add("urgent", "pill", f"Thuốc {what} đã hết từ {dmy(rx['end'])}",
                f"{src}. Chưa thấy đơn mới — nếu bác sĩ dặn uống tiếp, đi tái khám lấy thuốc; có đơn rồi thì nhập phiếu.",
                "/nhac-thuoc", due=rx["end"], days=left)

    # --- đơn còn trong đợt chưa đặt nhắc uống (chủ kho)
    if covered is not None:
        todo = next((r for r in v.get("rx_days") or [] if r["in_course"] and any(x not in covered for x in r["refs"])), None)
        if todo:
            add("soon" if todo["chronic"] else "later", "bell", "Đặt nhắc uống thuốc",
                f"Đơn {dmy(todo['date'])}: {_join(todo['names'])}"
                + (f" — còn {todo['left']} ngày" if todo.get("left") else "") + ", chưa có lịch nhắc.", "/nhac-thuoc")

    # --- chỉ số
    if w.get("out_recent") and next_visit is None:
        last = max(x["date"] for x in w["out_recent"])
        add("soon", "alert", f"Ngoài ngưỡng: {bring}",
            f"Đo {dmy(last)}, chưa có lịch tái khám — nên hỏi bác sĩ.", watch.group_href(m["id"], w["out_recent"]))
    if w.get("lab_recent") and next_visit is None:
        last = max(x["date"] for x in w["lab_recent"])
        add("later", "flask", f"Xét nghiệm ngoài ngưỡng: {watch.group_names(w['lab_recent'], 3)}",
            f"Theo đánh giá trên phiếu {dmy(last)} — hỏi bác sĩ ở lần khám tới.", watch.group_href(m["id"], w["lab_recent"]))
    if w.get("out_old"):
        last = max(x["date"] for x in w["out_old"])
        add("later", "activity", f"Đo lại: {', '.join(x['label'] for x in w['out_old'][:3])}",
            f"Lần đo cuối {dmy(last)} ngoài ngưỡng — đã lâu, nên đo lại.", watch.group_href(m["id"], w["out_old"]))

    # --- bệnh cần theo dõi lâu chưa khám lại (không có lịch hẹn nào sắp tới)
    due = [t for t in v.get("tracked") or [] if t.get("last") and (days_between(t["last"], today) or 0) > t["recheck"]]
    if due and next_visit is None:
        oldest = min(t["last"] for t in due)
        add("soon" if any(t["tier"] == "danger" for t in due) else "later", "stethoscope",
            f"Khám định kỳ: {_join([t['label'] for t in due], 3)}",
            f"Chưa có phiếu khám nào ghi bệnh này từ {mmyy(oldest)}. Đặt lịch khám; đã khám rồi thì nhập phiếu.",
            page + "/tien-su")

    # --- tiêm chủng: hẹn ghi ở mũi tiêm + lịch hẹn của phiếu tiêm chủng (cùng ngày thì hiện một lần)
    slips = [a for a in (v.get("missed") or []) + (v.get("appointments") or []) if a.get("vaccine") is not None]
    due = [{"name": a["vaccine"] or "mũi đã hẹn", "date": a["date"],
            "note": " · ".join(x for x in (a.get("facility"), a.get("from") and f"hẹn từ phiếu tiêm {dmy(a['from'])}") if x)}
           for a in slips]
    due += [{"name": x["name"], "date": x["date"], "note": f"Mũi trước {dmy(x['last'])}." if x.get("last") else ""}
            for x in v.get("vaccines_due") or [] if x["date"] not in {a["date"] for a in slips}]
    for x in sorted(due, key=lambda x: x["date"]):
        d = days_between(today, x["date"])
        if d is None or d > VACCINE_AHEAD or d < -VACCINE_LATE:
            continue
        add("soon" if d <= 14 else "later", "syringe",
            (f"Quá hẹn tiêm {x['name']}" if d < 0 else f"Tiêm {x['name']}: {weekday_dmy(x['date'])}"),
            x["note"], page + "/tiem-chung", due=x["date"], days=d)
    return out


def owner_actions(claims: list[dict] | None, drafts: int) -> list[dict]:
    """Việc trong sổ của chủ kho: hồ sơ bồi thường sắp hết hạn nộp / chờ bổ sung, phiếu chưa lưu."""
    out = []
    for c in claims or []:
        who = short_name(c.get("member_name"))
        if c.get("status") == "chua_nop" and c.get("days_left") is not None and c["days_left"] <= CLAIM_AHEAD:
            out.append(_act("urgent" if c["days_left"] <= 3 else "soon", "receipt", f"Nộp hồ sơ bồi thường {c['insurer']}",
                            f"{who} · khám {dmy(c.get('visit_date'))} · {vnd(c.get('amount_claimed'))}", "/boi-thuong",
                            due=c.get("deadline"), days=c["days_left"]))
        elif c.get("status") == "cho_bo_sung":
            out.append(_act("soon", "receipt", f"Bổ sung giấy tờ bồi thường {c['insurer']}",
                            f"{who} · khám {dmy(c.get('visit_date'))} — công ty bảo hiểm đang chờ bổ sung.", "/boi-thuong"))
    if drafts:
        out.append(_act("later", "file", f"{drafts} phiếu chưa lưu vào hồ sơ",
                        "Soát và lưu để hồ sơ đủ, nhắc tái khám và uống thuốc đúng.", "/nhap-phieu"))
    return out


def sort(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda a: (LEVELS[a["level"]][1], a["due"] or "9999"))
