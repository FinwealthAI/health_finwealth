"""Bảng điều khiển tuỳ biến ở trang Tổng quan.

Mỗi tài khoản MỘT bố cục, lưu trong sổ SQLite (bảng `dashboard`): danh sách ô {id, kind, w, member?, test?}.
Thêm / bỏ / đổi cỡ / kéo-thả sắp xếp. Chưa chỉnh gì → bố cục mặc định.
"""
from __future__ import annotations

import asyncio
import json
import secrets
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from .. import ledger
from ..dates import now_iso
from ..records import HealthRecords
from . import charts, reminders, watch
from .fhir_view import TYPE_LABEL
from .health_view import chart, lab_history, member_view, sparkline_points
from .panels import group_tiles


@dataclass(frozen=True)
class Kind:
    title: str
    icon: str
    scope: str  # family | member
    w: str      # 1 | 2 | full
    desc: str


WIDGETS: dict[str, Kind] = {
    "stats": Kind("Tổng quan nhanh", "dashboard", "family", "full",
                  "Thành viên, lần khám 12 tháng, chỉ số ngoài ngưỡng, liều thuốc hôm nay"),
    "meds_today": Kind("Uống thuốc hôm nay", "pill", "family", "1", "Các liều trong ngày, bấm để đánh dấu đã uống"),
    "appointments": Kind("Lịch hẹn 30 ngày tới", "calendar", "family", "1", "Lịch tái khám của cả nhà"),
    "abnormal": Kind("Chỉ số ngoài ngưỡng", "alert", "family", "1", "Lần đo gần nhất nằm ngoài khoảng tham chiếu"),
    "visits_chart": Kind("Lần khám 12 tháng qua", "bars", "family", "2", "Biểu đồ cột theo tháng, chia theo thành viên"),
    "claims": Kind("Bồi thường", "receipt", "family", "1", "Hồ sơ đang mở, tiền gia đình trả và bảo hiểm hoàn"),
    "allergies": Kind("Dị ứng cả nhà", "alert", "family", "1", "Dị ứng đang có của từng người"),
    "recent_visits": Kind("Lần khám gần đây", "hospital", "family", "1", "Các lần khám mới nhất của cả nhà"),
    "members": Kind("Theo dõi từng người", "users", "family", "full",
                    "Trạng thái từng người: ai cần chú ý, vì sao, chỉ số chính so với ngưỡng"),
    "metrics": Kind("Chỉ số chính", "activity", "member", "1", "Huyết áp, đường huyết, mỡ máu… kèm xu hướng"),
    "chart": Kind("Biểu đồ xu hướng", "chart", "member", "2", "Một xét nghiệm / chỉ số theo thời gian"),
    "meds": Kind("Thuốc trong đơn gần đây", "pill", "member", "1", "Thuốc đang dùng theo đơn"),
    "problems": Kind("Bệnh đang theo dõi", "clipboard", "member", "1", "Bệnh mạn tính, link tới tiền sử bệnh"),
    "immunizations": Kind("Tiêm chủng", "syringe", "member", "1", "Các loại vắc-xin đã tiêm"),
    "records": Kind("Tóm tắt hồ sơ", "folder", "member", "1", "Số bản ghi theo loại"),
}
WIDTHS = ("1", "2", "full")
MAX_WIDGETS = 24
# "Theo dõi từng người" có TRANG RIÊNG (/theo-doi, mục menu "Theo dõi") — không nằm trên bảng Tổng quan nữa
# (bố cục đã lưu có ô này cũng được lọc bỏ khi đọc). Tổng quan bắt đầu bằng số liệu nhanh của cả nhà.
OWN_PAGE = {"members"}
DEFAULT_LAYOUT = [("stats", "full"), ("meds_today", "1"), ("appointments", "1"), ("claims", "1"),
                  ("visits_chart", "2"), ("recent_visits", "1")]
TRACKING_LAYOUT = [("members", "full")]
# Tài khoản CHỈ XEM: bảng cố định (không tuỳ chỉnh — đó là thao tác sửa), chỉ các ô dựng từ hồ sơ của người được xem.
# Không có "Uống thuốc hôm nay" / "Bồi thường": hai ô đó đọc sổ của chủ kho (lịch nhắc, bồi thường), không phải hồ sơ.
VIEWER_LAYOUT = [("stats", "full"), ("abnormal", "1"), ("appointments", "1"), ("recent_visits", "1"),
                 ("allergies", "1"), ("visits_chart", "2")]
VIEWER_KINDS = {k for k, _ in VIEWER_LAYOUT} | {"metrics"}
VIEWER_METRICS_MAX = 6


def new_widget(kind: str, member: str | None = None, test: str | None = None, w: str | None = None,
               wid: str | None = None) -> dict:
    if kind not in WIDGETS:
        raise ValueError("Loại ô không hợp lệ.")
    item = {"id": wid or secrets.token_hex(4), "kind": kind, "w": w if w in WIDTHS else WIDGETS[kind].w}
    if WIDGETS[kind].scope == "member":
        if not member:
            raise ValueError("Ô này cần chọn một thành viên.")
        item["member"] = member
    if kind == "chart" and test:
        item["test"] = test
    return item


def default_layout() -> list[dict]:
    return [new_widget(k, w=w, wid=f"d{i + 1}") for i, (k, w) in enumerate(DEFAULT_LAYOUT)]


def viewer_layout(members: list[dict]) -> list[dict]:
    """Bảng của tài khoản chỉ xem: số liệu nhanh, rồi "Chỉ số chính" của TỪNG người được xem, rồi các ô cả nhà."""
    family = [new_widget(k, w=w, wid=f"v{i + 1}") for i, (k, w) in enumerate(VIEWER_LAYOUT)]
    people = [new_widget("metrics", member=m["id"], wid=f"m{i + 1}") for i, m in enumerate(members[:VIEWER_METRICS_MAX])]
    return family[:1] + people + family[1:]


def tracking_layout() -> list[dict]:
    """Trang Theo dõi từng người: một ô đầy chiều ngang."""
    return [new_widget(k, w=w, wid=f"t{i + 1}") for i, (k, w) in enumerate(TRACKING_LAYOUT)]


def sanitize(layout) -> list[dict]:
    out, seen = [], set()
    for x in layout if isinstance(layout, list) else []:
        if not isinstance(x, dict) or x.get("kind") not in WIDGETS or x.get("kind") in OWN_PAGE \
                or not isinstance(x.get("id"), str) or x["id"] in seen:
            continue
        if WIDGETS[x["kind"]].scope == "member" and not x.get("member"):
            continue
        seen.add(x["id"])
        item = {"id": x["id"][:16], "kind": x["kind"], "w": x.get("w") if x.get("w") in WIDTHS else WIDGETS[x["kind"]].w}
        for k in ("member", "test"):
            if isinstance(x.get(k), str) and x[k]:
                item[k] = x[k][:200]
        out.append(item)
    return out[:MAX_WIDGETS]


def load(conn, owner: str) -> list[dict]:
    row = conn.execute("SELECT layout FROM dashboard WHERE owner=?", (owner,)).fetchone()
    if not row:
        return default_layout()
    try:
        return sanitize(json.loads(row[0]))
    except ValueError:
        return default_layout()


def save(conn, owner: str, layout: list[dict]) -> None:
    conn.execute("INSERT INTO dashboard VALUES (?,?,?) ON CONFLICT (owner) DO UPDATE SET layout=excluded.layout, "
                 "updated_at=excluded.updated_at",
                 (owner, json.dumps(sanitize(layout), ensure_ascii=False), now_iso()))


def reset(conn, owner: str) -> None:
    conn.execute("DELETE FROM dashboard WHERE owner=?", (owner,))


def apply(layout: list[dict], action: str, form: dict) -> list[dict]:
    """Thao tác thuần trên bố cục (không I/O) — dễ kiểm thử."""
    layout = [dict(x) for x in sanitize(layout)]
    wid = form.get("wid")
    idx = next((i for i, x in enumerate(layout) if x["id"] == wid), None)
    if action == "add":
        if len(layout) >= MAX_WIDGETS:
            raise ValueError(f"Tối đa {MAX_WIDGETS} ô.")
        layout.append(new_widget(str(form.get("kind")), form.get("member") or None))
    elif action == "remove" and idx is not None:
        layout.pop(idx)
    elif action in ("up", "down") and idx is not None:
        j = idx - 1 if action == "up" else idx + 1
        if 0 <= j < len(layout):
            layout[idx], layout[j] = layout[j], layout[idx]
    elif action == "resize" and idx is not None:
        cur = layout[idx]["w"]
        layout[idx]["w"] = WIDTHS[(WIDTHS.index(cur) + 1) % len(WIDTHS)]
    elif action == "config" and idx is not None:
        if form.get("member"):
            if form["member"] != layout[idx].get("member"):
                layout[idx].pop("test", None)  # đổi người → xét nghiệm cũ không còn đúng
            layout[idx]["member"] = form["member"]
        if form.get("test") and layout[idx]["kind"] == "chart":
            layout[idx]["test"] = form["test"]
    elif action == "reorder":
        order = [x for x in str(form.get("order") or "").split(",") if x]
        pos = {w: i for i, w in enumerate(order)}
        layout.sort(key=lambda x: pos.get(x["id"], len(order)))
    return sanitize(layout)


# ------------------------------------------------------------------ dữ liệu cho từng ô
def _chart_choice(labs: list[dict], wanted: str | None) -> dict | None:
    numeric = [g for g in labs if sum(p["num"] is not None for p in g["points"]) >= 2]
    if wanted:
        g = next((g for g in labs if g["key"] == wanted), None)
        if g:
            return g
    return numeric[0] if numeric else (labs[0] if labs else None)


def visits_columns(members: list[dict], views: dict[str, dict], today: date | None = None) -> dict | None:
    months = charts.last_months(12, today)
    series = []
    for i, m in enumerate(members):
        v = views.get(m["id"])
        if not v:
            continue
        per = Counter(d[:7] for d in v["visit_dates"])
        series.append({"name": m["name"], "values": [per.get(ym, 0) for ym in months],
                       "slot": charts.SERIES[i] if i < len(charts.SERIES) else "other"})
    if len(series) > len(charts.SERIES):  # thành viên thứ 7 trở đi gộp "Khác" — không sinh thêm màu
        rest = series[len(charts.SERIES):]
        series = series[:len(charts.SERIES)] + [{"name": "Khác", "slot": "other",
                                                  "values": [sum(s["values"][i] for s in rest) for i in range(12)]}]
    tips = [f"Tháng {int(ym[5:])}/{ym[:4]}" for ym in months]
    c = charts.stacked_columns([charts.month_label(ym) for ym in months], series, w=640, h=210, tips=tips)
    if c:
        c["table"] = [{"month": tips[i], "cells": [s["values"][i] for s in series], "total": col["total"]}
                      for i, col in enumerate(c["cols"])]
        c["names"] = [s["name"] for s in series]
    return c


async def build(records: HealthRecords, layout: list[dict], owner: str, members: list[dict],
                today: date | None = None, meds: tuple[str, set[str] | None] | None = None,
                schedule_only: bool = False) -> list[dict]:
    """meds: (chủ sổ nhắc thuốc, giới hạn người) — tài khoản chỉ xem đọc lịch của chủ kho, chỉ người được xem.
    schedule_only: chỉ dùng lịch (số liều, giờ tiếp theo), không xét "quá giờ chưa uống" — việc đánh dấu do chủ kho làm."""
    today = today or date.today()
    by_id = {m["id"]: m for m in members}
    kinds = {w["kind"] for w in layout}
    need_all = any(WIDGETS[k].scope == "family" and k not in ("claims", "meds_today") for k in kinds)
    wanted = {w.get("member") for w in layout if WIDGETS[w["kind"]].scope == "member"}
    targets = members if need_all else [m for m in members if m["id"] in wanted]
    views = dict(zip([m["id"] for m in targets],
                     await asyncio.gather(*[member_view(records, m, encounters_limit=5) for m in targets])))
    chart_members = {w["member"] for w in layout if w["kind"] == "chart" and w.get("member") in by_id}
    labs = dict(zip(chart_members, await asyncio.gather(*[lab_history(records, by_id[mid]) for mid in chart_members])))

    claims = money = doses = None
    with ledger.connect() as conn:
        if kinds & {"claims", "stats"}:
            claims = ledger.claims(conn, owner=owner, open_only=True)
            money = ledger.money_summary(conn, owner=owner)
        if kinds & {"meds_today", "stats", "members"}:
            meds_owner, meds_only = meds or (owner, None)
            doses = reminders.doses_for_day(conn, meds_owner, today.isoformat(), today=today.isoformat(),
                                            member_ids=meds_only)

    soon = (today + timedelta(days=30)).isoformat()
    family = [views[m["id"]] for m in members if m["id"] in views]
    # trạng thái từng người; màu nhận diện theo THỨ TỰ thành viên (cố định theo người), không theo mức độ
    slots = {m["id"]: charts.SERIES[i] if i < len(charts.SERIES) else "other" for i, m in enumerate(members)}
    watches = {v["member"]["id"]: watch.member_status(v, None if schedule_only else doses, today)
               for v in family} if kinds & {"members", "stats"} else {}
    out = []
    for w in layout:
        k = WIDGETS[w["kind"]]
        item = {"w": w, "kind": w["kind"], "title": k.title, "icon": k.icon, "member": None, "data": None, "error": None}
        if k.scope == "member":
            m = by_id.get(w.get("member"))
            if not m:
                item["error"] = "Không còn thành viên này — chọn người khác trong chế độ tuỳ chỉnh."
                out.append(item)
                continue
            item["member"] = m
            v = views.get(m["id"])
        kind = w["kind"]
        if kind == "stats":
            cutoff = (today - timedelta(days=365)).isoformat()
            months = charts.last_months(12, today)
            per = Counter(d[:7] for v in family for d in v["visit_dates"] if d >= cutoff)
            item["data"] = {
                "members": len(members),
                "visits": sum(per.values()), "visits_spark": sparkline_points([per.get(ym, 0) for ym in months]),
                "abnormal": sum(len(v["abnormal"]) for v in family),
                "attention": sum(1 for x in watches.values() if x["level"] == "critical"),
                "watching": sum(1 for x in watches.values() if x["level"] == "warning"),
                "allergies": sum(len(v["active_allergies"]) for v in family),
                "doses": doses, "open_claims": len(claims or []),
                "claimed": sum((c.get("amount_claimed") or 0) for c in claims or [])}
        elif kind == "meds_today":
            item["data"] = doses
        elif kind == "appointments":
            item["data"] = sorted(({"member": v["member"], **a} for v in family for a in v["appointments"]
                                   if a["date"] <= soon), key=lambda a: a["date"])
        elif kind == "abnormal":
            item["data"] = [{"member": v["member"], **x} for v in family for x in group_tiles(v["abnormal"])]
        elif kind == "visits_chart":
            item["data"] = visits_columns(members, views, today)
        elif kind == "claims":
            parts = charts.segments([("Gia đình trả", money.get("family_paid") or 0, "s1"),
                                     ("Bảo hiểm hoàn", money.get("private_reimbursed") or 0, "s2")]) if money else []
            item["data"] = {"open": claims or [], "money": money, "parts": parts}
        elif kind == "allergies":
            item["data"] = [{"member": v["member"], "items": v["active_allergies"]} for v in family if v["active_allergies"]]
        elif kind == "recent_visits":
            item["data"] = sorted(({"member": v["member"], **e} for v in family for e in v["encounters"]),
                                  key=lambda e: e.get("date") or "", reverse=True)[:8]
        elif kind == "members":
            cards = [{"v": v, "w": watches[v["member"]["id"]], "slot": slots[v["member"]["id"]]} for v in family]
            cards.sort(key=lambda c: c["w"]["rank"])  # ổn định: cùng mức thì giữ thứ tự thành viên
            counts = Counter(c["w"]["level"] for c in cards)
            item["data"] = {"cards": cards, "counts": [{"level": lv, "label": lab, "icon": ic, "n": counts[lv]}
                                                       for lv, (lab, ic, _) in watch.STATUS.items() if counts.get(lv)]}
        elif kind == "metrics":
            item["data"] = group_tiles(v["metrics"])
        elif kind == "meds":
            item["data"] = v["meds"]
        elif kind == "problems":
            item["data"] = v["chronic"]
        elif kind == "immunizations":
            item["data"] = v["immunizations"][:8]
        elif kind == "records":
            item["data"] = charts.bar_list([(TYPE_LABEL.get(t, t), n) for t, n in v["counts"].items()])
        elif kind == "chart":
            g = _chart_choice(labs.get(m["id"], []), w.get("test"))
            item["data"] = {"g": g, "c": chart(g["points"], g["ref"], w=560, h=200, log=g.get("log", False)) if g else None,
                            "options": [{"key": x["key"], "name": x["name"]} for x in labs.get(m["id"], [])]}
            if g:
                item["title"] = g["name"]
        out.append(item)
    return out
