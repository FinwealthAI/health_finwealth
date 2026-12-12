"""Dinh dưỡng của một người (chủ yếu trẻ 6 tháng – 5 tuổi): sữa đang uống, bữa ăn, món thường ăn theo nhóm, món không
thích — gia đình tự khai, lưu theo TỪNG THỜI KỲ (mỗi lần cập nhật là một bản có ngày áp dụng, bảng nutrition_plan) để
đối chiếu với đường cân nặng trong hồ sơ.

Đánh giá (assess) là quy tắc rõ ràng, mỗi nhận xét ghi căn cứ — để gia đình và bác sĩ xem, KHÔNG phải chẩn đoán:
  * lượng sữa / ngày theo tuổi; sữa có đường; sữa ít béo dưới 2 tuổi; sữa tươi trước 12 tháng
  * năng lượng từ sữa so với nhu cầu ước tính (IOM: (89 × cân nặng − 100) + hằng số theo tuổi, dưới 3 tuổi)
  * số bữa chính / phụ (WHO: 12–23 tháng 3–4 bữa + 1–2 bữa phụ)
  * đa dạng thực phẩm: 8 nhóm của WHO (đạt khi ≥ 5) — ƯỚC TÍNH từ thực đơn thường ăn, không phải khẩu phần 24 giờ
  * nguồn sắt (thịt đỏ, gan, nghêu sò hến cua ghẹ; sữa công thức có bổ sung sắt)
  * thêm dầu / mỡ / bơ vào món
  * cân nặng: tốc độ tăng 2–4 tháng gần nhất từ hồ sơ; z-score trên phiếu đánh giá dinh dưỡng (nếu có)
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date

from .compact import fold
from .dates import check_day, days_between, now_iso, parse_day
from .fmt import dmy

# Nhóm thực phẩm trên form: khoá → (nhãn, ví dụ). Nhóm WHO (8 nhóm, đa dạng tối thiểu) tính ở WHO_GROUPS.
GROUPS: dict[str, tuple[str, str]] = {
    "tinh_bot": ("Tinh bột", "cơm, cháo, bánh mì, bún, mì, bắp, khoai"),
    "thit_do": ("Thịt đỏ", "thịt heo, bò"),
    "gia_cam": ("Gia cầm", "gà, vịt"),
    "ca": ("Cá", "cá hồi, cá lóc, cá thu…"),
    "hai_san": ("Tôm, cua, sò, hến…", "tôm, cua, ghẹ, nghêu, sò, hến"),
    "noi_tang": ("Gan, nội tạng", "gan gà, gan heo"),
    "trung": ("Trứng", "trứng gà, trứng cút"),
    "dau_hat": ("Đậu, hạt", "đậu hũ, đậu xanh, đậu phộng, mè"),
    "sua_che_pham": ("Sữa chua, phô mai", "sữa chua, phô mai"),
    "rau_cu": ("Rau, củ", "bí đỏ, cà rốt, rau ngót, cải"),
    "trai_cay": ("Trái cây", "chuối, đu đủ, xoài, cam"),
    "chat_beo": ("Dầu, mỡ, bơ thêm vào món", "dầu ăn, dầu gấc, bơ lạt"),
}
MILK_KINDS: dict[str, tuple[str, float]] = {      # khoá → (nhãn, kcal / 100 ml mặc định)
    "sua_me": ("Sữa mẹ", 67),
    "cong_thuc": ("Sữa công thức", 67),
    "sua_tuoi": ("Sữa tươi nguyên kem", 65),
    "sua_tuoi_it_beo": ("Sữa tươi ít béo / tách béo", 45),
    "nang_luong_cao": ("Sữa năng lượng cao (≈1 kcal/ml)", 100),
    "khac": ("Khác (sữa hạt, sữa đậu…)", 50),
}
WHO_GROUPS = [   # (nhãn, nhóm trên form / điều kiện)
    ("Sữa mẹ", None),
    ("Ngũ cốc, củ", ("tinh_bot",)),
    ("Đậu, hạt", ("dau_hat",)),
    ("Sữa & chế phẩm", ("sua_che_pham",)),
    ("Thịt, cá, hải sản, nội tạng", ("thit_do", "gia_cam", "ca", "hai_san", "noi_tang")),
    ("Trứng", ("trung",)),
    ("Rau, củ", ("rau_cu",)),
    ("Trái cây", ("trai_cay",)),
]
SHELLFISH = {"ngheu", "so", "hen", "hau", "cua", "ghe", "trai", "oc"}   # từ đã bỏ dấu: sò → so, ghẹ → ghe
RED_MEAT_WORDS = ("thit heo", "thit bo", "thit do", "heo", "thit lon")      # "bò" đứng riêng trùng "bơ" khi bỏ dấu
MILK_ROWS = 4
MILK_HIGH = 600            # ml / ngày (12–59 tháng): nhiều hơn → dễ no sữa, bỏ bữa, thiếu sắt
MILK_LOW = 300
FLAT_DAYS = 60             # khoảng tối thiểu để xét tăng cân
FLAT_GAIN = 0.1            # kg / tháng: thấp hơn = tăng rất chậm (≈ một nửa mức thường gặp 0,15–0,2 kg/tháng ở 1–5 tuổi)


class NutritionError(ValueError):
    pass


def _n(x: float, sign: bool = False) -> str:
    """Số kiểu Việt Nam: 8.5 → '8,5'; sign → '+0,06'."""
    return (f"{x:+.2f}" if sign else f"{x:g}").replace(".", ",")


# ------------------------------------------------------------------ lưu / đọc (bảng nutrition_plan trong ledger)
def save(conn: sqlite3.Connection, owner: str, member_id: str, since: str, data: dict) -> int:
    """Thêm một bản (thời kỳ) mới — không sửa bản cũ, để còn đối chiếu với đường cân nặng."""
    check_day(since, "Ngày áp dụng", required=True)
    cur = conn.execute("INSERT INTO nutrition_plan (owner, member_id, since, data, created_at) VALUES (?,?,?,?,?)",
                       (owner, member_id, since, json.dumps(data, ensure_ascii=False), now_iso()))
    return int(cur.lastrowid)


def history(conn: sqlite3.Connection, owner: str, member_id: str) -> list[dict]:
    """Các bản đã khai, mới → cũ (cùng ngày áp dụng: bản ghi sau trước)."""
    rows = conn.execute("SELECT id, since, data, created_at FROM nutrition_plan WHERE owner=? AND member_id=? "
                        "ORDER BY since DESC, id DESC", (owner, member_id)).fetchall()
    return [{"id": r[0], "since": r[1], "data": json.loads(r[2]), "created_at": r[3]} for r in rows]


def delete(conn: sqlite3.Connection, owner: str, member_id: str, plan_id: int) -> bool:
    return conn.execute("DELETE FROM nutrition_plan WHERE owner=? AND member_id=? AND id=?",
                        (owner, member_id, plan_id)).rowcount > 0


# ------------------------------------------------------------------ form → dữ liệu
def _int(value, label: str, lo: int, hi: int) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        n = int(float(text.replace(",", ".")))
    except ValueError:
        raise NutritionError(f"{label}: phải là số.") from None
    if not lo <= n <= hi:
        raise NutritionError(f"{label}: trong khoảng {lo}–{hi}.")
    return n


def _text(value, limit: int = 300) -> str:
    return " ".join(str(value or "").split())[:limit]


def from_form(form) -> tuple[str, dict]:
    """Form trang Dinh dưỡng (hoặc dict cùng khoá từ MCP) → (ngày áp dụng, dữ liệu). Sai → NutritionError."""
    get = form.get
    milks = []
    for i in range(MILK_ROWS):
        name = _text(get(f"milk_name_{i}"), 80)
        kind = str(get(f"milk_kind_{i}") or "")
        ml = _int(get(f"milk_ml_{i}"), f"Sữa {i + 1} — ml mỗi cữ", 10, 500)
        times = _int(get(f"milk_times_{i}"), f"Sữa {i + 1} — số cữ / ngày", 1, 12)
        if not (name or ml or times or kind):          # dòng để trống
            continue
        if kind not in MILK_KINDS:
            raise NutritionError(f"Sữa {i + 1}: chọn loại sữa.")
        if kind != "sua_me" and not (ml and times):
            raise NutritionError(f"Sữa {i + 1}: ghi số ml mỗi cữ và số cữ mỗi ngày.")
        kcal = _int(get(f"milk_kcal_{i}"), f"Sữa {i + 1} — kcal / 100 ml", 20, 200)
        milks.append({"name": name or MILK_KINDS[kind][0], "kind": kind, "ml": ml, "times": times,
                      "sweet": str(get(f"milk_sweet_{i}") or "") in ("1", "on", "true"), "kcal100": kcal})
    data = {
        "milks": milks,
        "main_meals": _int(get("main_meals"), "Số bữa chính", 0, 6),
        "snacks": _int(get("snacks"), "Số bữa phụ", 0, 6),
        "added_fat": str(get("added_fat") or "") if str(get("added_fat") or "") in ("co", "khong") else "",
        "foods": {k: _text(get(f"food_{k}")) for k in GROUPS if _text(get(f"food_{k}"))},
        "dislikes": _text(get("dislikes")),
        "note": _text(get("note"), 600),
    }
    if not (milks or data["foods"] or data["main_meals"] is not None):
        raise NutritionError("Chưa có gì để lưu — ghi ít nhất sữa đang uống hoặc món thường ăn.")
    return str(get("since") or "").strip() or date.today().isoformat(), data


def to_form(data: dict | None, since: str) -> dict:
    """Dữ liệu một bản → giá trị điền sẵn cho form (sửa từ bản gần nhất)."""
    data = data or {}
    out = {"since": since, "main_meals": data.get("main_meals"), "snacks": data.get("snacks"),
           "added_fat": data.get("added_fat") or "", "dislikes": data.get("dislikes") or "", "note": data.get("note") or ""}
    for k in GROUPS:
        out[f"food_{k}"] = (data.get("foods") or {}).get(k, "")
    milks = list(data.get("milks") or [])
    out["milks"] = [milks[i] if i < len(milks) else {} for i in range(MILK_ROWS)]
    return out


def echo_form(form) -> dict:
    """Giá trị người dùng vừa gõ (form lỗi → hiện lại nguyên, không bắt gõ lại)."""
    get = form.get
    out = {k: str(get(k) or "") for k in ("since", "main_meals", "snacks", "added_fat", "dislikes", "note")}
    for k in GROUPS:
        out[f"food_{k}"] = str(get(f"food_{k}") or "")
    out["milks"] = [{"name": str(get(f"milk_name_{i}") or ""), "kind": str(get(f"milk_kind_{i}") or ""),
                     "ml": str(get(f"milk_ml_{i}") or ""), "times": str(get(f"milk_times_{i}") or ""),
                     "sweet": str(get(f"milk_sweet_{i}") or "") in ("1", "on"), "kcal100": str(get(f"milk_kcal_{i}") or "")}
                    for i in range(MILK_ROWS)]
    return out


# ------------------------------------------------------------------ đánh giá
def age_months(birth: str | None, today: date) -> int | None:
    b = parse_day(birth)
    if not b or b > today:
        return None
    return (today.year - b.year) * 12 + today.month - b.month - (today.day < b.day)


def kcal_need(age_m: int | None, weight: float | None) -> int | None:
    """Nhu cầu năng lượng ước tính (IOM 2005, trẻ dưới 3 tuổi): (89 × kg − 100) + hằng số theo tuổi."""
    if age_m is None or not weight or age_m >= 36:
        return None
    extra = 175 if age_m < 4 else 56 if age_m < 7 else 22 if age_m < 13 else 20
    return round(89 * weight - 100 + extra)


def weights(observations: list[dict]) -> list[tuple[str, float]]:
    """Chuỗi cân nặng (ngày, kg) cũ → mới từ observation đã gọn (compact.observation). Ghi bằng g → đổi ra kg."""
    out = {}
    for o in observations:
        if o.get("code") != "29463-7" and fold(o.get("name")) != "can nang":
            continue
        v = o.get("value")
        if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)) or not o.get("date"):
            continue
        kg = v["value"] / 1000 if (v.get("unit") or "").lower() == "g" else float(v["value"])
        out[o["date"][:10]] = kg
    return sorted(out.items())


def zscores(observations: list[dict]) -> list[dict]:
    """Z-score trên phiếu đánh giá dinh dưỡng gần nhất (mỗi loại một dòng)."""
    seen, out = set(), []
    for o in sorted(observations, key=lambda o: o.get("date") or "", reverse=True):
        name = o.get("name") or ""
        v = o.get("value")
        if "z-score" not in name.lower() or name in seen or not isinstance(v, dict):
            continue
        seen.add(name)
        out.append({"name": name, "value": v.get("value"), "date": (o.get("date") or "")[:10], "note": o.get("note")})
    return out


def growth(series: list[tuple[str, float]], today: date) -> dict | None:
    """Tốc độ tăng cân gần đây: lần cân mới nhất so với lần cân gần mốc 3 tháng trước (cách ít nhất FLAT_DAYS ngày);
    kèm mức cao nhất trong khoảng đó (cân giảm sau khi đã lên)."""
    if not series:
        return None
    last_d, last_w = series[-1]
    target = date.fromordinal(parse_day(last_d).toordinal() - 90).isoformat()
    older = [(d, w) for d, w in series if (days_between(d, last_d) or 0) >= FLAT_DAYS]
    out = {"date": last_d, "weight": last_w, "age_days": days_between(last_d, today.isoformat())}
    if older:
        d0, w0 = min(older, key=lambda p: abs(days_between(p[0], target) or 0))
        months = (days_between(d0, last_d) or 1) / 30.44
        peak = max(((d, w) for d, w in series if d >= d0), key=lambda p: p[1])
        out.update({"from_date": d0, "from_weight": w0, "per_month": round((last_w - w0) / months, 2),
                    "months": round(months, 1), "peak": peak if peak[1] > last_w else None})
    return out


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", fold(text or "")) if w]


def _has_word(text: str, words: set[str]) -> bool:
    return any(w in words for w in _words(text))


def _has_phrase(text: str, phrases) -> bool:
    t = " " + " ".join(_words(text)) + " "
    return any(f" {p} " in t for p in phrases)


def assess(data: dict | None, member: dict, observations: list[dict], today: date | None = None) -> dict:
    """Đánh giá một bản khai + hồ sơ cân nặng → {age_m, milk_ml, milk_kcal, need, share, who_groups, who_score, growth,
    zscores, notes:[{level: warn|info|ok, title, detail}]}. Ngoài 6–59 tháng: chỉ tóm tắt, không nhận xét theo tuổi."""
    today = today or date.today()
    data = data or {}
    age_m = age_months(member.get("birth_date"), today)
    series = weights(observations)
    g = growth(series, today)
    zs = zscores(observations)
    milks = data.get("milks") or []
    foods = data.get("foods") or {}
    measured = [m for m in milks if m.get("ml") and m.get("times")]
    milk_ml = sum(m["ml"] * m["times"] for m in measured)
    milk_kcal = round(sum(m["ml"] * m["times"] * (m.get("kcal100") or MILK_KINDS[m["kind"]][1]) / 100 for m in measured))
    need = kcal_need(age_m, g["weight"] if g else None)
    breast = any(m["kind"] == "sua_me" for m in milks)
    groups = [(label, breast if keys is None else any(foods.get(k) for k in keys) or
               (keys == ("sua_che_pham",) and any(m["kind"] != "sua_me" for m in milks)))
              for label, keys in WHO_GROUPS]
    score = sum(1 for _, ok in groups if ok)
    notes: list[dict] = []

    def note(level, title, detail=""):
        notes.append({"level": level, "title": title, "detail": detail})

    kid = age_m is not None and 6 <= age_m < 60
    faltering = False
    if g and g.get("per_month") is not None and age_m is not None and age_m < 60:
        drop = g.get("peak")
        if g["per_month"] < FLAT_GAIN:
            faltering = True
            note("warn", f"Cân nặng tăng rất chậm {_n(g['months'])} tháng qua ({_n(g['per_month'], True)} kg/tháng)",
                 f"{_n(g['from_weight'])} kg ({dmy(g['from_date'])}) → {_n(g['weight'])} kg ({dmy(g['date'])})"
                 + (f"; cao nhất {_n(drop[1])} kg ngày {dmy(drop[0])}" if drop else "")
                 + ". Trẻ 1–5 tuổi thường tăng khoảng 0,15–0,2 kg mỗi tháng — nên khám dinh dưỡng Nhi.")
        elif drop:
            note("info", "Cân nặng có lúc giảm", f"Cao nhất {_n(drop[1])} kg ngày {dmy(drop[0])}, lần cân mới nhất "
                 f"{_n(g['weight'])} kg ({dmy(g['date'])}). Theo dõi thêm 2–4 tuần.")
        if g.get("age_days") is not None and g["age_days"] > 45:
            note("info", "Đã lâu chưa cân", f"Lần cân gần nhất {dmy(g['date'])} — cân lại và nhập vào hồ sơ để đánh giá đúng.")
    for z in zs:
        if isinstance(z["value"], (int, float)) and z["value"] <= -1:
            note("warn" if z["value"] <= -2 else "info", f"{z['name']}: {_n(z['value'])}",
                 f"Phiếu ngày {dmy(z['date'])}" + (f" — {z['note'].split(';')[0]}" if z.get("note") else "")
                 + ". Dưới −2 là suy dinh dưỡng, từ −2 đến −1 là nguy cơ (WHO).")
    if not kid:
        if age_m is not None and age_m < 6:
            note("info", "Dưới 6 tháng: sữa mẹ / sữa công thức là chính", "Đánh giá tự động áp dụng cho trẻ 6–59 tháng.")
        elif age_m is None or age_m >= 60:
            note("info", "Đánh giá tự động áp dụng cho trẻ 6–59 tháng", "Phần trên vẫn lưu để theo dõi.")
        return {"age_m": age_m, "milk_ml": milk_ml, "milk_kcal": milk_kcal, "need": need, "share": None,
                "who_groups": groups, "who_score": score, "growth": g, "zscores": zs, "notes": _order(notes)}

    # --- sữa
    if age_m >= 12:
        if milk_ml > MILK_HIGH:
            note("warn", f"Uống nhiều sữa: {milk_ml} ml / ngày",
                 f"Từ 1 tuổi khoảng 400–500 ml / ngày là đủ; trên {MILK_HIGH} ml dễ no sữa, ăn ít bữa chính và thiếu sắt.")
        elif milk_ml and milk_ml < MILK_LOW and not breast:
            note("info", f"Sữa ít: {milk_ml} ml / ngày", "Cần đủ canxi, đạm từ sữa chua, phô mai, đậu hũ, cá nhỏ.")
        elif milk_ml:
            note("ok", f"Lượng sữa hợp lý: {milk_ml} ml / ngày", "Khuyến nghị 1–5 tuổi: khoảng 400–500 ml.")
    for m in milks:
        if m.get("sweet"):
            note("warn", f"{m['name']}: sữa có đường", "Nên chọn loại không đường — đường dễ làm trẻ ngán ăn, hại răng.")
        if m["kind"] == "sua_tuoi_it_beo" and age_m < 24:
            note("warn", f"{m['name']}: sữa ít béo dưới 2 tuổi", "Trẻ dưới 2 tuổi cần sữa nguyên kem.")
        if m["kind"] in ("sua_tuoi", "sua_tuoi_it_beo") and age_m < 12:
            note("warn", f"{m['name']}: sữa tươi trước 12 tháng", "Chưa nên dùng sữa tươi làm đồ uống chính trước 1 tuổi.")
    share = round(100 * milk_kcal / need) if need and milk_kcal else None
    if share is not None and age_m >= 12 and share > 60:
        note("warn", f"Sữa chiếm khoảng {share}% năng lượng", "Từ 1 tuổi phần lớn năng lượng nên đến từ bữa ăn.")

    # --- bữa
    mm, sn = data.get("main_meals"), data.get("snacks")
    if age_m >= 12 and mm is not None and mm < 3:
        note("warn", f"{mm} bữa chính / ngày", "Từ 1 tuổi: 3 bữa chính và 1–2 bữa phụ (WHO).")
    if age_m >= 9 and sn is not None and sn < (2 if faltering else 1):
        note("warn" if faltering else "info", f"{sn} bữa phụ / ngày",
             "Thêm bữa phụ đặc, giàu năng lượng giữa các bữa: sữa chua nguyên kem, phô mai, trứng, chuối, quả bơ, "
             "bánh mì phết bơ." + (" Bé đang chậm tăng cân nên ưu tiên 2 bữa phụ." if faltering else ""))
    fat = data.get("added_fat")
    if fat == "khong" or (not fat and not foods.get("chat_beo") and faltering):
        note("warn" if faltering else "info", "Chưa thêm dầu / mỡ / bơ vào món",
             "Thêm khoảng 1 thìa cà phê (5 ml) dầu ăn, dầu gấc hoặc bơ lạt vào mỗi bữa — tăng năng lượng mà bé không "
             "phải ăn nhiều hơn.")

    # --- đa dạng
    if foods:
        missing = [label for label, ok in groups if not ok and label != "Sữa mẹ"]
        if score >= 5:
            note("ok", f"Đa dạng thực phẩm: {score}/8 nhóm", "Đạt mức tối thiểu của WHO (≥ 5 nhóm) — ước tính từ thực "
                 "đơn thường ăn." + (f" Chưa thấy: {', '.join(missing)}." if missing else ""))
        else:
            note("warn", f"Đa dạng thực phẩm: {score}/8 nhóm", f"WHO khuyên ≥ 5 nhóm mỗi ngày. Chưa thấy: "
                 f"{', '.join(missing)}.")

    # --- sắt
    if foods:
        red = bool(foods.get("thit_do") or foods.get("noi_tang"))
        shell = _has_word(foods.get("hai_san", ""), SHELLFISH)
        formula = any(m["kind"] in ("cong_thuc", "nang_luong_cao") for m in milks)
        dislike_red = _has_phrase(data.get("dislikes", ""), RED_MEAT_WORDS)
        if red:
            note("ok", "Có nguồn sắt tốt (thịt đỏ / gan)")
        elif shell:
            note("info", "Sắt chủ yếu từ hải sản" + (" (bé không thích thịt đỏ)" if dislike_red else ""),
                 "Nghêu, sò, hến, cua, ghẹ là nguồn sắt tốt — nên có 3–4 lần mỗi tuần. Thêm lòng đỏ trứng, gan gà xay "
                 "lẫn vào cháo / chả cá" + (" và sữa công thức có bổ sung sắt" if formula else "") + ".")
        else:
            note("warn", "Thiếu nguồn sắt giàu", "Chưa thấy thịt đỏ, gan hay nghêu sò hến cua ghẹ trong thực đơn"
                 + (" (bé không thích thịt đỏ)" if dislike_red else "") + ". Thử nghêu, sò, hến, cua, ghẹ, gan gà xay "
                 "lẫn vào món; hỏi bác sĩ có cần xét nghiệm thiếu máu thiếu sắt không.")
    if faltering:
        note("info", "Mang trang này khi đi khám", "Kèm biểu đồ cân nặng và ghi lại 2–3 ngày bé ăn gì, bao nhiêu.")
    return {"age_m": age_m, "milk_ml": milk_ml, "milk_kcal": milk_kcal, "need": need, "share": share,
            "who_groups": groups, "who_score": score, "growth": g, "zscores": zs, "notes": _order(notes)}


def _order(notes: list[dict]) -> list[dict]:
    rank = {"warn": 0, "info": 1, "ok": 2}
    return sorted(notes, key=lambda n: rank[n["level"]])


def summary(data: dict) -> str:
    """Một dòng tóm tắt một bản (lịch sử, MCP)."""
    milks = data.get("milks") or []
    parts = [", ".join(f"{m['name']} {m['ml']}ml×{m['times']}" if m.get("ml") else m["name"] for m in milks)]
    if data.get("main_meals") is not None:
        parts.append(f"{data['main_meals']} bữa chính" + (f" + {data['snacks']} phụ" if data.get("snacks") else ""))
    if data.get("dislikes"):
        parts.append(f"không thích: {data['dislikes']}")
    return " · ".join(p for p in parts if p)
