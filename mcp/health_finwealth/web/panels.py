"""Nhóm xét nghiệm (bảng): các chỉ số cùng một nhóm trên phiếu — công thức máu, mỡ máu, nước tiểu, tinh dịch đồ, đông
máu… — hiện GỘP thành một mục ở mọi nơi (trang xét nghiệm, ô theo dõi, Tổng quan, dòng thời gian, tiền sử) để giao diện
gọn và thống nhất; bấm vào nhóm → trang nhiều biểu đồ (/thanh-vien/<id>/nhom-xet-nghiem/<khoá>).

Không import health_view / watch (cả hai dùng module này)."""
from __future__ import annotations

import re
from collections import Counter

from .. import analytes, compact

# chỉ số chuẩn → nhóm cố định (thứ tự trong nhóm = thứ tự liệt kê); chỉ số lạ → tiền tố tên ("Tinh dịch đồ – Thể tích")
# hoặc "Nhóm: …" ghi trên phiếu. Nhóm chỉ hiện thành một thẻ khi có từ 2 chỉ số.
PANELS = [
    ("cong-thuc-mau", "Công thức máu", ["wbc", "neut-pct", "neut-abs", "lymph-pct", "lymph-abs", "mono-pct", "mono-abs",
                                         "eos-pct", "eos-abs", "baso-pct", "baso-abs", "ig-pct", "ig-abs", "rbc", "hgb", "hct",
                                         "mcv", "mch", "mchc", "rdw-cv", "rdw-sd", "nrbc-pct", "nrbc-abs", "plt", "mpv", "pdw",
                                         "pct-plt", "p-lcr"]),
    ("duong-huyet", "Đường huyết", ["glucose", "hba1c"]),
    ("mo-mau", "Mỡ máu", ["chol", "ldl", "hdl", "non-hdl", "tg"]),
    ("chuc-nang-than", "Chức năng thận", ["creat", "egfr", "urea", "uric"]),
    ("chuc-nang-gan", "Chức năng gan", ["ast", "alt", "ggt", "bili-t", "bili-d", "albumin", "protein-t"]),
    ("sat", "Sắt và ferritin", ["iron", "ferritin"]),
    ("dien-giai", "Điện giải", ["na", "k", "cl", "ca", "ca-ion"]),
    ("dong-mau", "Đông máu", ["pt", "pt-ctrl", "pt-pct", "pt-ratio", "inr", "aptt", "aptt-ctrl", "aptt-ratio", "fibrinogen"]),
    ("nhom-mau", "Nhóm máu", ["abo", "rhd"]),
    ("hiv-giang-mai", "HIV, giang mai", ["hiv", "syphilis"]),
    ("soi-tuoi", "Soi tươi dịch âm đạo", ["vag-wbc", "vag-epi", "vag-rbc", "vag-yeast", "vag-tricho", "vag-mixed", "vag-clue",
                                          "vag-lacto", "vag-gpr", "vag-gnr", "vag-gpc", "vag-gnd"]),
    ("tuyen-giap", "Tuyến giáp", ["tsh", "ft4", "ft3"]),
    ("viem-gan", "Viêm gan virus", ["hbsag", "hbsab", "hbeag", "hbv-dna", "hcv-ab"]),
    ("nuoc-tieu", "Tổng phân tích nước tiểu", ["u-color", "u-clarity", "u-sg", "u-ph", "u-pro", "u-glu", "u-ket", "u-bil", "u-blood", "u-nit",
                                                "u-leu", "u-ubg", "u-asc"]),
]
PANEL_OF = {aid: (k, name, i) for k, name, ids in PANELS for i, aid in enumerate(ids)}
NAME_PREFIX = re.compile(r"^(.{3,60}?)\s+[–—-]\s+(.+)$")
GROUP_NOTE = re.compile(r"Nhóm:\s*([^;]+)")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", compact.fold(text)).strip("-")[:60] or "nhom"


def report_group(obs: list[dict]) -> str | None:
    """'Nhóm: …' hay gặp nhất trên các phiếu của chỉ số này (bỏ chú thích trong ngoặc)."""
    seen = [re.sub(r"\s*\(.*$", "", m.group(1)).strip() for o in obs if (m := GROUP_NOTE.search(o.get("note") or ""))]
    return Counter(seen).most_common(1)[0][0] if seen else None


def panel_of(g: dict) -> dict | None:
    if g.get("vital"):
        return None
    if g["key"] in PANEL_OF:
        k, name, i = PANEL_OF[g["key"]]
        return {"key": k, "name": name, "order": i, "short": g["name"]}
    m = NAME_PREFIX.match(g["name"] or "")
    if m:
        return {"key": slug(m.group(1)), "name": m.group(1).strip(), "order": 1000 + g["order"], "short": m.group(2).strip()}
    if g.get("report_group"):
        return {"key": slug(g["report_group"]), "name": g["report_group"], "order": 1000 + g["order"], "short": g["name"]}
    return None


def series_panel(series: list[dict]) -> dict | None:
    """Nhóm của MỘT chỉ số (các bản ghi cùng khoá analytes.key, mới → cũ) — dùng cho ô chỉ số, trang xét nghiệm."""
    last = series[0]
    if last.get("category") == "vital-signs":
        return None
    return panel_of({"key": analytes.key(last), "name": analytes.display_name(last) or last.get("name"), "order": 0,
                     "report_group": report_group(series), "vital": False})


def obs_panel(o: dict) -> dict | None:
    """Nhóm của MỘT bản ghi đã rút gọn (compact.observation) — dòng thời gian, tiền sử."""
    return series_panel([o])


def panel_groups(entries: list[dict]) -> list[dict]:
    """Danh sách mục (mỗi mục có 'panel') → [{panel, items}] giữ thứ tự xuất hiện; nhóm có ≥ 2 mục gộp lại,
    mục lẻ đứng riêng (panel = None)."""
    counts = Counter(e["panel"]["key"] for e in entries if e.get("panel"))
    out, idx = [], {}
    for e in entries:
        p = e.get("panel")
        if not p or counts[p["key"]] < 2:
            out.append({"panel": None, "items": [e]})
        elif p["key"] in idx:
            idx[p["key"]]["items"].append(e)
        else:
            idx[p["key"]] = {"panel": p, "items": [e]}
            out.append(idx[p["key"]])
    return out


LEVEL_RANK = {"out": 3, "borderline": 2, "ok": 1}


def group_tiles(tiles: list[dict]) -> list[dict]:
    """Ô chỉ số (metrics / notable) → ô lẻ + ô NHÓM (kind='panel') cho các chỉ số cùng nhóm. Ô nhóm đứng ở vị trí
    của chỉ số đáng chú ý nhất trong nhóm (danh sách đầu vào đã xếp theo mức độ)."""
    out = []
    for grp in panel_groups(tiles):
        if grp["panel"] is None:
            out.extend(grp["items"])
            continue
        items, p = grp["items"], grp["panel"]
        level = max((t.get("level") for t in items), key=lambda lv: LEVEL_RANK.get(lv, 0))
        n_out = sum(1 for t in items if t.get("level") == "out")
        n_border = sum(1 for t in items if t.get("level") == "borderline")
        status = (f"{n_out} ngoài ngưỡng" if n_out else f"{n_border} giáp ngưỡng" if n_border
                  else "Trong ngưỡng" if all(t.get("level") == "ok" for t in items) else "")
        out.append({"kind": "panel", "key": p["key"], "label": p["name"], "items": items, "level": level,
                    "status_label": status, "n_out": n_out, "flag": n_out > 0, "count": len(items),
                    "date": max((t.get("date") or "") for t in items) or None,
                    "stale": all(t.get("stale") for t in items), "panel": p})
    return out
