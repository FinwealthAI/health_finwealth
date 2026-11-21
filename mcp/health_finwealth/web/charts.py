"""Tính sẵn hình học cho biểu đồ SVG (template chỉ việc vẽ, JS chỉ thêm lớp hover).

Quy ước (theo bộ quy tắc dataviz): đường 2px, chấm r=4 có viền 2px màu nền thẻ, vùng dưới đường ~10% độ đậm,
lưới mảnh 1px, cột ≤ 24px bo 4px ở đầu dữ liệu và vuông ở đường gốc, khe 2px giữa các đoạn xếp chồng,
nhãn chọn lọc (điểm cuối / cực trị), mọi giá trị còn lại nằm ở tooltip và bảng số liệu.
"""
from __future__ import annotations

import math
from datetime import date

from ..fmt import dmy_short

# màu theo VAI TRÒ — giá trị thật nằm trong app.css (--s1…--s6), đã kiểm tra mù màu cho cả nền sáng và tối
SERIES = ["s1", "s2", "s3", "s4", "s5", "s6"]
MONTHS_VI = ["T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9", "T10", "T11", "T12"]


def nice_ticks(lo: float, hi: float, n: int = 4, integer: bool = False) -> list[float]:
    """Mốc trục tròn (1, 2, 2.5, 5 × 10^k) phủ [lo, hi]. integer=True (dữ liệu đếm: số lần khám…) → chỉ số nguyên."""
    if hi < lo:
        lo, hi = hi, lo
    if hi == lo:
        hi = lo + (abs(lo) or 1)
    raw = (hi - lo) / max(n - 1, 1)
    if integer:
        raw = max(raw, 1.0)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in ((1, 2, 5, 10) if integer else (1, 2, 2.5, 5, 10)) if s * mag >= raw)
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 1e-9:
        ticks.append(round(v, 10))
        v += step
    if ticks[-1] < hi:
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def num_label(v: float) -> str:
    if abs(v) >= 10000:
        return f"{v / 1000:.0f}K"
    txt = f"{v:.4g}"
    if "e" in txt:
        txt = f"{v:.0f}"
    return txt.replace(".", ",")


def _ord(d: str) -> int:
    return date.fromisoformat(d[:10]).toordinal()


def log_label(v: float) -> str:
    if v >= 1e6:
        return f"{v / 1e6:g} Tr"
    if v >= 1e3:
        return f"{v / 1e3:g}K"
    return f"{v:g}".replace(".", ",")


# Bản điện thoại: vẽ đúng cỡ màn hình (~340px) thay vì thu nhỏ bản rộng (chữ còn 5px) hay cho cuộn ngang (khuất trục số
# và các lần đo đầu). Nhãn số mới nhất nằm ngay trên điểm cuối, không chừa lề phải.
NARROW_W, NARROW_H = 340, 230


def trend(points: list[dict], lo_ref: float | None, hi_ref: float | None, w: int = 640, h: int = 230,
          log: bool = False, compact: bool = False) -> dict | None:
    """Biểu đồ đường + vùng một chỉ số theo thời gian. points: [{date, num, value, flag, below}] cũ → mới.
    log=True: trục log10 theo bậc (10, 100, 1K…); điểm `below` (dưới ngưỡng phát hiện) đặt ở đáy trục.
    compact=True: bản hẹp cho điện thoại — lề phải nhỏ, nhãn điểm cuối đặt phía trên điểm, tối đa 3 mốc ngày."""
    if log:
        pts = [p for p in points if p.get("date") and ((p.get("num") or 0) > 0 or p.get("below"))]
    else:
        pts = [p for p in points if p.get("num") is not None and p.get("date")]
    if len(pts) < 2 or (log and not any((p.get("num") or 0) > 0 for p in pts)):
        return None
    # chừa bên phải đủ cho nhãn điểm cuối (vd "113/74 mmHg" ~ 7px/ký tự ở cỡ 12px)
    left, right, top, bottom = 44, min(150 if log else 120, 16 + 7 * len(str(pts[-1].get("value") or ""))), 14, 28
    if compact:
        left, right, top, bottom = (40 if log else 36), 10, 24, 26
    if log:
        logs = [math.log10(p["num"]) for p in pts if (p.get("num") or 0) > 0]
        y0 = math.floor(min(logs)) - (1 if any(p.get("below") for p in pts) else 0)
        y1 = max(math.ceil(max(logs)), y0 + 1)
        step = max(1, math.ceil((y1 - y0) / 6))
        ticks = list(range(y0, y1 + 1, step))
        y1 = ticks[-1]
        tv = [y0 if p.get("below") else math.log10(p["num"]) for p in pts]
    else:
        vals = [p["num"] for p in pts] + [x for x in (lo_ref, hi_ref) if x is not None]
        lo, hi = min(vals), max(vals)
        pad = (hi - lo) * 0.1 or abs(hi) * 0.1 or 1
        ticks = nice_ticks(lo - pad, hi + pad, 4)
        y0, y1 = ticks[0], ticks[-1]
        tv = [p["num"] for p in pts]
    days = [_ord(p["date"]) for p in pts]
    d0, d1 = min(days), max(days)
    span_d = (d1 - d0) or 1
    pw, ph = w - left - right, h - top - bottom

    def x(day: int) -> float:
        return left + (day - d0) / span_d * pw

    def y(v: float) -> float:
        return top + (y1 - v) / ((y1 - y0) or 1) * ph

    coords = [{"x": round(x(days[i]), 1), "y": round(y(tv[i]), 1), "label": p["value"], "date": p["date"],
               "flag": bool(p.get("flag")), "below": bool(p.get("below"))} for i, p in enumerate(pts)]
    line = " ".join(f"{c['x']},{c['y']}" for c in coords)
    base = top + ph
    area = f"M{coords[0]['x']},{base} L" + " L".join(f"{c['x']},{c['y']}" for c in coords) + f" L{coords[-1]['x']},{base} Z"
    band = None
    if not log and (lo_ref is not None or hi_ref is not None):
        yt = y(min(hi_ref, y1)) if hi_ref is not None else top
        yb = y(max(lo_ref, y0)) if lo_ref is not None else base
        band = {"y": round(yt, 1), "h": round(max(yb - yt, 0), 1)}
    # vùng bắt chuột: mỗi điểm một cột từ giữa điểm trước tới giữa điểm sau (con trỏ chỉ cần đúng NGÀY)
    hits = []
    for i, c in enumerate(coords):
        a = left if i == 0 else (coords[i - 1]["x"] + c["x"]) / 2
        b = left + pw if i == len(coords) - 1 else (c["x"] + coords[i + 1]["x"]) / 2
        hits.append({"x": round(a, 1), "w": round(max(b - a, 1), 1), "cx": c["x"], "cy": c["y"],
                     "value": c["label"], "date": c["date"], "flag": c["flag"]})
    # mốc ngày: tối đa 4, cách đều theo thời gian
    n_x = min(3 if compact else 4, len(pts))
    xt = []
    for k in range(n_x):
        day = d0 + round(span_d * k / max(n_x - 1, 1))
        iso = date.fromordinal(day).isoformat()
        xt.append({"x": round(x(day), 1), "label": dmy_short(iso),
                   "anchor": "start" if k == 0 else ("end" if k == n_x - 1 else "middle")})
    last = coords[-1]
    return {"w": w, "h": h, "left": left, "right": left + pw, "top": top, "bottom": base,
            "band": band, "log": log,
            "yticks": [{"y": round(y(t), 1), "label": log_label(10 ** t) if log else num_label(t)} for t in ticks],
            "xticks": xt, "points": coords, "polyline": line, "area": area, "hits": hits,
            "end": ({"x": last["x"], "y": last["y"] - 10 if last["y"] - 10 >= 12 else last["y"] + 20, "anchor": "end",
                     "label": last["label"]} if compact else
                    {"x": last["x"] + 8, "y": last["y"] + 4, "anchor": "start", "label": last["label"]}),
            # giữ khoá cũ cho template/test trước đây
            "ticks": [{"y": round(y(t), 1), "label": num_label(t)} for t in ticks],
            "first_date": pts[0]["date"], "last_date": pts[-1]["date"]}


def spark(values: list[float], lo: float | None = None, hi: float | None = None, w: int = 120,
          h: int = 30) -> dict | None:
    """Sparkline trong thẻ chỉ số (cũ → mới) kèm DẢI NGƯỠNG phía sau, để thấy xu hướng nằm trong hay ngoài ngưỡng.
    Miền trục gồm cả mép dải → điểm vượt xa ngưỡng hiện rõ là xa. None nếu < 2 điểm."""
    if len(values) < 2:
        return None
    dom = values + [x for x in (lo, hi) if x is not None]
    d0, d1 = min(dom), max(dom)
    pad = (d1 - d0) * 0.08 or abs(d1) * 0.1 or 1
    d0, d1 = d0 - pad, d1 + pad
    top, bottom, left, right = 3, h - 3, 2, w - 6   # chừa mép phải cho chấm cuối (r=3.5 + viền)

    def y(v: float) -> float:
        return round(bottom - (v - d0) / (d1 - d0) * (bottom - top), 1)
    xs = [round(left + i * (right - left) / (len(values) - 1), 1) for i in range(len(values))]
    band = None
    if lo is not None or hi is not None:
        yt = y(hi) if hi is not None else top
        yb = y(lo) if lo is not None else bottom
        band = {"y": max(top, yt), "h": round(max(0.0, min(bottom, yb) - max(top, yt)), 1)}
    return {"w": w, "h": h, "points": " ".join(f"{x},{y(v)}" for x, v in zip(xs, values)),
            "last": {"x": xs[-1], "y": y(values[-1])}, "band": band}


def range_bar(value: float | None, lo: float | None, hi: float | None) -> dict | None:
    """Một lần đo: vị trí giá trị trên thanh, dải ngưỡng tô nền. Phần trăm theo chiều ngang."""
    if value is None or (lo is None and hi is None):
        return None
    pts = [value] + [x for x in (lo, hi) if x is not None]
    d0, d1 = min(pts), max(pts)
    pad = (d1 - d0) * 0.25 or abs(value) * 0.2 or 1
    d0, d1 = d0 - pad, d1 + pad

    def pct(v: float) -> float:
        return round((v - d0) / (d1 - d0) * 100, 1)
    a = pct(lo) if lo is not None else 0.0
    b = pct(hi) if hi is not None else 100.0
    return {"band_left": a, "band_width": round(b - a, 1), "pos": pct(value)}


def _round_top(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    """Hình chữ nhật bo 2 góc TRÊN (đầu dữ liệu), vuông ở đáy (đường gốc)."""
    r = max(0.0, min(r, w / 2, h))
    return (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} H{x + w - r:.1f} "
            f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z")


def stacked_columns(categories: list[str], series: list[dict], w: int = 640, h: int = 220,
                    tips: list[str] | None = None) -> dict | None:
    """Cột xếp chồng. series: [{name, values:[…theo categories], slot}] — slot là màu theo THỰC THỂ (cố định),
    không theo thứ hạng. Trả None nếu toàn số 0."""
    totals = [sum(s["values"][i] for s in series) for i in range(len(categories))]
    if not categories or not any(totals):
        return None
    left, right, top, bottom = 30, 8, 18, 24
    pw, ph = w - left - right, h - top - bottom
    ticks = nice_ticks(0, max(totals), 4, integer=True)
    ymax = ticks[-1] or 1
    band = pw / len(categories)
    bw = min(24.0, band * 0.62)
    gap = 2.0
    cols = []
    peak = max(range(len(totals)), key=lambda i: (totals[i], i))
    for i, cat in enumerate(categories):
        cx = left + band * i + (band - bw) / 2
        cum = 0.0
        segs = []
        nonzero = [k for k, s in enumerate(series) if s["values"][i] > 0]
        for k, s in enumerate(series):
            v = s["values"][i]
            if v <= 0:
                continue
            hpx = v / ymax * ph
            ytop = top + ph - cum / ymax * ph - hpx
            draw_h = hpx - (gap if k != nonzero[0] else 0)  # khe 2px phía dưới mỗi đoạn trừ đoạn sát gốc
            if draw_h > 0.5:
                is_top = k == nonzero[-1]
                d = (_round_top(cx, ytop, bw, draw_h) if is_top else
                     f"M{cx:.1f},{ytop:.1f} h{bw:.1f} v{draw_h:.1f} h{-bw:.1f} Z")
                segs.append({"d": d, "slot": s["slot"], "name": s["name"], "value": v})
            cum += v
        tip = tips[i] if tips else cat
        cols.append({"x": round(left + band * i, 1), "w": round(band, 1), "cx": round(cx + bw / 2, 1),
                     "label": cat, "total": totals[i], "segs": segs, "tip": tip,
                     "detail": [{"name": s["name"], "value": s["values"][i], "slot": s["slot"]}
                                for s in series if s["values"][i] > 0],
                     "cap": {"y": round(top + ph - totals[i] / ymax * ph - 5, 1)},
                     "show_cap": totals[i] > 0 and (i == peak or i == len(categories) - 1)})
    return {"w": w, "h": h, "left": left, "right": left + pw, "top": top, "bottom": top + ph,
            "yticks": [{"y": round(top + ph - t / ymax * ph, 1), "label": num_label(t)} for t in ticks],
            "cols": cols, "legend": [{"name": s["name"], "slot": s["slot"]} for s in series if any(s["values"])]}


def bar_list(items: list[tuple[str, float]], limit: int = 8) -> list[dict]:
    """Thanh ngang (HTML/CSS): [(nhãn, giá trị)] → [{label, value, pct}] lớn → nhỏ, phần đuôi gộp 'Khác'."""
    items = sorted((x for x in items if x[1] > 0), key=lambda x: -x[1])
    if len(items) > limit:
        items = items[:limit - 1] + [("Khác", sum(v for _, v in items[limit - 1:]))]
    top = max((v for _, v in items), default=0) or 1
    return [{"label": k, "value": v, "pct": round(v / top * 100, 1)} for k, v in items]


def segments(parts: list[tuple[str, float, str]]) -> list[dict]:
    """Thanh chia phần (một tổng thể): [(tên, giá trị, slot)] → [{name, value, pct, slot}], bỏ phần bằng 0."""
    total = sum(v for _, v, _ in parts if v > 0)
    if not total:
        return []
    return [{"name": n, "value": v, "pct": round(v / total * 100, 1), "slot": s} for n, v, s in parts if v > 0]


def last_months(n: int = 12, today: date | None = None) -> list[str]:
    """['2025-12', …, '2026-11'] — n tháng gần nhất, cũ → mới."""
    today = today or date.today()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def month_label(ym: str) -> str:
    y, m = ym.split("-")
    return MONTHS_VI[int(m) - 1] if m != "01" else f"T1/{y[2:]}"
