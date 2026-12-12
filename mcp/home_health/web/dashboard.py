"""Bảng điều khiển tuỳ biến ở trang Tổng quan.

Mỗi tài khoản MỘT bố cục, lưu trong sổ SQLite (bảng `dashboard`): danh sách ô {id, kind, w, member?, test?}.
Thêm / bỏ / đổi cỡ / kéo-thả sắp xếp. Chưa chỉnh gì → bố cục mặc định.

Tổng quan chỉ đưa thông tin CÓ HÀNH ĐỘNG: việc cần làm (tái khám, uống thuốc, đo lại, khám định kỳ…), sức khoẻ từng
người (bệnh nguy hiểm cao, bệnh cần theo dõi, chỉ số lệch, dị ứng, hẹn sắp tới), uống thuốc hôm nay, lịch tái khám.
Số đếm không giúp làm gì (số thành viên, số lần khám, số bản ghi) đã bỏ.
"""
from __future__ import annotations

import asyncio
import json
import secrets
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from .. import homewallet, ledger
from ..dates import now_iso
from ..records import HealthRecords
from . import actions, charts, costs, reminders, watch
from .health_view import chart, lab_history, member_view
from .panels import group_tiles


@dataclass(frozen=True)
class Kind:
    title: str
    icon: str
    scope: str  # family | member
    w: str      # 1 | 2 | full
    desc: str


WIDGETS: dict[str, Kind] = {
    "actions": Kind("Việc cần làm", "check", "family", "full",
                    "Tái khám, thuốc sắp hết, liều quá giờ, chỉ số cần hỏi bác sĩ / đo lại, khám định kỳ, tiêm nhắc"),
    "health": Kind("Sức khoẻ cả nhà", "heart", "family", "full",
                   "Mỗi người: bệnh nguy hiểm cao, bệnh cần theo dõi, chỉ số ngoài ngưỡng, dị ứng, hẹn sắp tới"),
    "meds_today": Kind("Uống thuốc hôm nay", "pill", "family", "1", "Các liều trong ngày, bấm để đánh dấu đã uống"),
    "appointments": Kind("Lịch tái khám", "calendar", "family", "2",
                         "Hẹn tái khám của cả nhà: quá hẹn, sắp tới, nơi khám, khám lại bệnh gì"),
    "abnormal": Kind("Chỉ số ngoài ngưỡng", "alert", "family", "1", "Lần đo gần nhất nằm ngoài khoảng tham chiếu"),
    "claims": Kind("Bồi thường", "receipt", "family", "1", "Hồ sơ đang mở, tiền gia đình trả và bảo hiểm hoàn"),
    "allergies": Kind("Dị ứng cả nhà", "alert", "family", "1", "Dị ứng đang có của từng người"),
    "recent_visits": Kind("Lần khám gần đây", "hospital", "family", "1", "Các lần khám mới nhất của cả nhà"),
    "members": Kind("Theo dõi từng người", "users", "family", "full",
                    "Trạng thái từng người: ai cần chú ý, vì sao, chỉ số chính so với ngưỡng"),
    "metrics": Kind("Chỉ số chính", "activity", "member", "1", "Huyết áp, đường huyết, mỡ máu… kèm xu hướng"),
    "chart": Kind("Biểu đồ xu hướng", "chart", "member", "2", "Một xét nghiệm / chỉ số theo thời gian"),
    "meds": Kind("Thuốc trong đơn gần đây", "pill", "member", "1", "Thuốc đang dùng theo đơn"),
    "problems": Kind("Bệnh cần theo dõi", "clipboard", "member", "1",
                     "Bệnh nguy hiểm cao và bệnh mạn cần theo dõi, lần cuối ghi trong phiếu khám"),
    "immunizations": Kind("Tiêm chủng", "syringe", "member", "1", "Các loại vắc-xin đã tiêm, mũi đã hẹn"),
}
WIDTHS = ("1", "2", "full")
MAX_WIDGETS = 24
# "Theo dõi từng người" có TRANG RIÊNG (/theo-doi, mục menu "Theo dõi") — không nằm trên bảng Tổng quan nữa
# (bố cục đã lưu có ô này cũng được lọc bỏ khi đọc).
OWN_PAGE = {"members"}
# Ô cũ đã bỏ trong bố cục đã lưu: "Tổng quan nhanh" (số đếm) → hai ô mới đứng đúng chỗ đó; ô khác đã bỏ thì lọc đi.
REPLACED = {"stats": ("actions", "health")}
DEFAULT_LAYOUT = [("actions", "full"), ("health", "full"), ("meds_today", "1"), ("appointments", "2")]
TRACKING_LAYOUT = [("members", "full")]
# Tài khoản CHỈ XEM: bảng cố định (không tuỳ chỉnh — đó là thao tác sửa), dựng từ hồ sơ của người được xem; "Uống thuốc
# hôm nay" là lịch nhắc của chủ kho, CHỈ người được xem (build(meds=…), họ tự đánh dấu đã uống). Không có việc / ô nào
# từ sổ của chủ kho (bồi thường, phiếu chưa lưu, đặt nhắc) — build(readonly=True).
VIEWER_LAYOUT = DEFAULT_LAYOUT
VIEWER_KINDS = {k for k, _ in VIEWER_LAYOUT}
APPOINTMENTS_AHEAD = 90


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


def viewer_layout() -> list[dict]:
    return [new_widget(k, w=w, wid=f"v{i + 1}") for i, (k, w) in enumerate(VIEWER_LAYOUT)]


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


def migrate(layout) -> list:
    """Bố cục đã lưu trước khi đổi ô: ô cũ trong REPLACED → các ô mới thay vào đúng chỗ (nếu bảng chưa có)."""
    if not isinstance(layout, list):
        return layout
    have = {x.get("kind") for x in layout if isinstance(x, dict)}
    out = []
    for x in layout:
        kind = x.get("kind") if isinstance(x, dict) else None
        if kind in REPLACED:
            for k in REPLACED[kind]:
                if k not in have:
                    have.add(k)
                    out.append({"id": f"{x.get('id') or 'r'}-{k}"[:16], "kind": k, "w": WIDGETS[k].w})
        else:
            out.append(x)
    return out


def load(conn, owner: str) -> list[dict]:
    row = conn.execute("SELECT layout FROM dashboard WHERE owner=?", (owner,)).fetchone()
    if not row:
        return default_layout()
    try:
        return sanitize(migrate(json.loads(row[0])))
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


async def build(records: HealthRecords, layout: list[dict], owner: str, members: list[dict],
                today: date | None = None, meds: tuple[str, set[str] | None] | None = None,
                readonly: bool = False, drafts: int = 0, skipped: dict[str, set[str]] | None = None,
                allow_homewallet: bool = False) -> list[dict]:
    """meds: (chủ sổ nhắc thuốc, giới hạn người) — tài khoản chỉ xem đọc lịch của chủ kho, chỉ người được xem.
    readonly: tài khoản chỉ xem — không đọc sổ của chủ kho (bồi thường, lịch đã đặt nhắc), không có việc của chủ kho.
    drafts: số phiếu chưa lưu (việc cần làm của chủ kho). skipped: việc đã "Bỏ qua" của kho (actions.skipped —
    Ctx.skipped()), tài khoản chỉ xem cũng không thấy lại."""
    today = today or date.today()
    by_id = {m["id"]: m for m in members}
    kinds = {w["kind"] for w in layout}
    need_all = any(WIDGETS[k].scope == "family" and k not in ("claims", "meds_today") for k in kinds)
    wanted = {w.get("member") for w in layout if WIDGETS[w["kind"]].scope == "member"}
    targets = members if need_all else [m for m in members if m["id"] in wanted]
    views = dict(zip([m["id"] for m in targets],
                     await asyncio.gather(*[member_view(records, m, encounters_limit=5, today_d=today,
                                                         skipped=(skipped or {}).get(m["id"], frozenset()))
                                             for m in targets])))
    chart_members = {w["member"] for w in layout if w["kind"] == "chart" and w.get("member") in by_id}
    labs = dict(zip(chart_members, await asyncio.gather(*[lab_history(records, by_id[mid]) for mid in chart_members])))

    claims = money = doses = covered = None
    skip_list: list[dict] = []
    with ledger.connect() as conn:
        if kinds & {"claims", "actions"} and not readonly:
            claims = ledger.claims(conn, owner=owner, open_only=True)
            money = ledger.money_summary(conn, owner=owner)
        if kinds & {"meds_today", "members", "actions", "health"}:
            meds_owner, meds_only = meds or (owner, None)
            doses = reminders.doses_for_day(conn, meds_owner, today.isoformat(), today=today.isoformat(),
                                            member_ids=meds_only)
        if "actions" in kinds and not readonly:
            covered = reminders.covered_refs(conn, owner)
            skip_list = actions.skipped_list(conn, owner, members)   # để "Nhắc lại" khi lỡ bỏ qua

    family = [views[m["id"]] for m in members if m["id"] in views]
    # màu nhận diện theo THỨ TỰ thành viên (cố định theo người), không theo mức độ
    slots = {m["id"]: charts.SERIES[i] if i < len(charts.SERIES) else "other" for i, m in enumerate(members)}
    watches = {v["member"]["id"]: watch.member_status(v, doses, today) for v in family} \
        if kinds & {"members", "actions", "health"} else {}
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
        if kind == "actions":
            items = [a for v in family for a in actions.member_actions(
                v, watches[v["member"]["id"]], doses, today, slots[v["member"]["id"]], covered)]
            if not readonly:   # hồ sơ đã có kết quả bên Home Wallet thì không nhắc nộp (chỉ tài khoản được phép)
                keys = {m["id"]: ledger.member_key(m["name"], m.get("birth_date"), owner) for m in members}
                fw = await homewallet.health_claims() if allow_homewallet else homewallet.off_result()
                done = costs.superseded(members, keys, claims or [], fw)
                items += actions.owner_actions([c for c in claims or [] if c["id"] not in done], drafts)
            items = actions.sort(items)
            counts = Counter(a["level"] for a in items)
            item["data"] = {"items": items, "counts": [{"level": lv, "label": lab, "n": counts[lv]}
                                                       for lv, (lab, _) in actions.LEVELS.items() if counts.get(lv)],
                            "skipped": [{**g, "slot": slots.get(g["member"]["id"], "other")} for g in skip_list]}
        elif kind == "health":
            item["data"] = sorted((health_card(v, watches[v["member"]["id"]], slots[v["member"]["id"]]) for v in family),
                                  key=lambda c: watch.STATUS[c["level"]][2])
        elif kind == "meds_today":
            item["data"] = doses
        elif kind == "appointments":
            horizon = (today + timedelta(days=APPOINTMENTS_AHEAD)).isoformat()
            rows = [{"member": v["member"], "slot": slots[v["member"]["id"]], "missed": True, **a}
                    for v in family for a in v["missed"]]
            rows += sorted(({"member": v["member"], "slot": slots[v["member"]["id"]], "missed": False, **a}
                            for v in family for a in v["appointments"] if a["date"] <= horizon), key=lambda a: a["date"])
            item["data"] = {"rows": rows[:10], "more": max(0, len(rows) - 10),
                            "ics": any(not a["missed"] for a in rows)}
        elif kind == "abnormal":
            item["data"] = [{"member": v["member"], **x} for v in family for x in group_tiles(v["abnormal"])]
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
            item["data"] = v["tracked"]
        elif kind == "immunizations":
            item["data"] = {"groups": v["immunizations"][:8], "due": v["vaccines_due"]}
        elif kind == "chart":
            g = _chart_choice(labs.get(m["id"], []), w.get("test"))
            item["data"] = {"g": g, "c": chart(g["points"], g["ref"], w=560, h=200, log=g.get("log", False)) if g else None,
                            "options": [{"key": x["key"], "name": x["name"]} for x in labs.get(m["id"], [])]}
            if g:
                item["title"] = g["name"]
        out.append(item)
    return out


def health_card(v: dict, w: dict, slot: str) -> dict:
    """Thẻ sức khoẻ MỘT người trên Tổng quan: bệnh nguy hiểm cao, bệnh cần theo dõi, chỉ số ngoài ngưỡng (mới), dị ứng,
    hẹn sắp tới / quá hẹn, thuốc hôm nay. Mức của thẻ: bệnh nguy hiểm cao / chỉ số cần chú ý / quá hẹn → critical;
    bệnh cần theo dõi / chỉ số nên theo dõi → warning; còn lại theo chỉ số (ổn định, thiếu số liệu mới, chưa có)."""
    danger = [t for t in v["tracked"] if t["tier"] == "danger"]
    watching = [t for t in v["tracked"] if t["tier"] == "watch"]
    if danger or w["level"] == "critical" or v["missed"]:
        level = "critical"
    elif watching or w["level"] == "warning":
        level = "warning"
    else:
        level = w["level"]
    out = [x for x in w["tiles"] if x.get("level") == "out" and not x.get("stale")][:3]
    return {"v": v, "w": w, "slot": slot, "level": level, "danger": danger, "watch": watching, "out": out,
            "missed": v["missed"][:1], "next": (v["appointments"] or [None])[0]}
