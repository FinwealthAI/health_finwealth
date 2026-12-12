"""Lớp ẩn danh hoá và lọc PII cho MCP server (MCP_PRIVACY_MODE=strict).

Bốn lớp bảo vệ khi MCP nối tới nhà cung cấp LLM bên ngoài (Claude, Cursor, Gemini…):
1. Bí danh hoá thành viên: đổi họ tên → bí danh theo thứ tự bảng bí danh chung (comm-radar) → MCP_MEMBER_ALIASES;
   ai chưa có bí danh ở cả hai nơi thì giữ tên. Dùng id mờ (p1/p2…),
   bỏ ngày sinh chính xác (chỉ giữ tuổi / số tháng tuổi với trẻ nhỏ).
2. Cắt trường định danh hành chính/tài chính: bỏ số thẻ BHYT / hợp đồng (`card_number`), `member_key`,
   `claim_number`, đường dẫn file cục bộ (`files` → `file_count`).
3. Quét & che PII đệ quy trên toàn bộ dữ liệu trả về (kể cả ghi chú tự do và thông báo lỗi): họ tên thành viên
   (có dấu & không dấu), ngày sinh, số thẻ/mã bồi thường đã biết trong sổ, CCCD, SĐT VN, BHYT, email, địa chỉ, mã BN.
4. Chặn các tool nhập ảnh/PDF và ghi số thẻ trên MCP (do server.py áp dụng theo Settings.mcp_strict).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from .errors import MemberNotFound
from .text import fold

# Bảng ký tự tiếng Việt theo chữ cái gốc ASCII để khớp tên không phân biệt dấu mà vẫn giữ nguyên chữ xung quanh.
_VN_CHAR_CLASSES = {
    "a": "[aàáảãạăằắẳẵặâầấẩẫậ]",
    "d": "[dđ]",
    "e": "[eèéẻẽẹêềếểễệ]",
    "i": "[iìíỉĩị]",
    "o": "[oòóỏõọôồốổỗộơờớởỡợ]",
    "u": "[uùúủũụưừứửữự]",
    "y": "[yỳýỷỹỵ]",
}

# Các cặp 2 từ không bao giờ được coi là tên ngắn để tránh che nhầm thuật ngữ lâm sàng.
_CLINICAL_WORDS = {
    "binh", "thuong", "cao", "thap", "duong", "am", "tinh", "nam", "nu",
    "cap", "man", "viem", "dau", "sot", "ho", "kham", "tai", "thuoc", "ngay",
    "uong", "sang", "chieu", "toi", "truoc", "sau", "an", "mau", "nuoc", "tieu",
}

_RE_EMAIL = re.compile(r"(?i)(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])")
_RE_BHYT_LABELED = re.compile(r"(?i)(?:số\s*thẻ\s*bhyt|thẻ\s*bhyt|mã\s*bhyt|bhyt)\s*[:#-]?\s*[A-Za-z]{2}[-\s]?\d[-\s]?\d{2}[-\s]?\d{10}\b")
_RE_BHYT_BARE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[-\s]?\d[-\s]?\d{2}[-\s]?\d{10}(?![A-Za-z0-9])")
_RE_CCCD_LABELED = re.compile(r"(?i)(?:cccd/cmnd|cmnd/cccd|cccd|cmnd|căn\s*cước(?:\s*công\s*dân)?)\s*[:#-]?\s*\d[\d\s.-]{7,14}\d")
_RE_CCCD_BARE = re.compile(r"(?<!\d)0\d{11}(?!\d)")
_RE_PHONE_LABELED = re.compile(r"(?i)(?:sđt|sdt|điện\s*thoại|dien\s*thoai|di\s*động|di\s*dong|tel|phone)\s*[:#-]?\s*\+?[\d\s.-]{9,15}\d")
_RE_PHONE_CANDIDATE = re.compile(r"(?<!\d)(?:\+84[\s.-]?|84[\s.-]?|0)[35789]\d(?:[\s.-]?\d){7}(?!\d)")
_RE_ADDRESS_LABELED = re.compile(r"(?i)(?:địa\s*chỉ|dia\s*chi|thường\s*trú|thuong\s*tru|chỗ\s*ở|cho\s*o)\s*:\s*[^\n;]+")
_RE_PID_LABELED = re.compile(r"(?i)(?:mã\s*(?:bn|bệnh\s*nhân|benh\s*nhan|y\s*tế|y\s*te|hồ\s*sơ|ho\s*so)|pid)\s*[:#-]?\s*[A-Za-z0-9._/-]{4,24}")

# Số thẻ / giấy chứng nhận / hợp đồng / hồ sơ bồi thường ghi trong chữ tự do ("số thẻ 123456/4"): giữ nhãn, che số.
_RE_INSURANCE_NO = re.compile(r"(?i)((?:số\s*thẻ|số\s*gcn|giấy\s*chứng\s*nhận\s*số|số\s*hợp\s*đồng|"
                              r"(?:thông\s*báo|hồ\s*sơ)(?:\s*bồi\s*thường)?(?:\s*số)?)\s*[:#]?\s*)"
                              r"[A-Za-z]{0,5}[-/]?\d{5,}(?:[/.-]\d+)*")

_VN_MOBILE_PREFIXES = ("3", "5", "7", "8", "9")
_DROP_KEYS_STRICT = frozenset({"birth_date", "member_key", "card_number", "claim_number"})
_FACILITY_KEYS = frozenset({"facility", "primary_facility"})
_ALL_KEYWORDS = frozenset({"all", "tat ca", "ca nha"})


# Khoá bảng bí danh là id (8 ký tự hex, uuid, p1…) chứ không phải tên người.
_ID_KEY = re.compile(r"^(?:[0-9a-f]{8}|[0-9a-f]{8}-[0-9a-f-]{27}|p\d+)$", re.IGNORECASE)


def _vn_phrase_regex(phrase: str) -> re.Pattern[str] | None:
    """Biên dịch cụm từ thành regex không phân biệt hoa/thường & dấu tiếng Việt, khớp đúng ranh giới từ."""
    tokens = fold(phrase).split()
    if not tokens:
        return None
    parts = []
    for tok in tokens:
        parts.append("".join(_VN_CHAR_CLASSES.get(ch, re.escape(ch)) for ch in tok))
    body = r"\s+".join(parts)
    return re.compile(rf"(?i)(?<!\w){body}(?!\w)")


def _birth_date_regex(birth_date: str | None) -> re.Pattern[str] | None:
    """Regex khớp đúng một ngày sinh cụ thể ở các định dạng YYYY-MM-DD, DD/MM/YYYY, D/M/YYYY…"""
    if not birth_date or len(birth_date) < 10:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", birth_date)
    if not m:
        return None
    y, mo, d = m.group(1), m.group(2), m.group(3)
    mo_i, d_i = str(int(mo)), str(int(d))
    mo_pat = f"0?{mo_i}" if mo != mo_i else mo
    d_pat = f"0?{d_i}" if d != d_i else d
    return re.compile(rf"(?<!\d)(?:{y}[-/.]{mo_pat}[-/.]{d_pat}|{d_pat}[-/.]{mo_pat}[-/.]{y})(?!\d)")


def _secret_regex(secret: str) -> re.Pattern[str] | None:
    s = (secret or "").strip()
    if len(s) < 5:
        return None
    # cho phép khoảng trắng / gạch ngang biến thiên giữa các nhóm ký tự
    parts = [re.escape(p) for p in re.split(r"[\s-]+", s) if p]
    if not parts:
        return None
    return re.compile(r"(?i)(?<![A-Za-z0-9])" + r"[\s-]*".join(parts) + r"(?![A-Za-z0-9])")


def _replace_phone(match: re.Match[str]) -> str:
    raw = match.group(0)
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("84") and len(digits) == 11 and digits[2] in _VN_MOBILE_PREFIXES:
        return "[SDT]"
    if raw.startswith("0") and len(digits) == 10 and digits[1] in _VN_MOBILE_PREFIXES:
        return "[SDT]"
    return raw


def age_months(birth_date: str | None, today: date | None = None) -> int | None:
    if not birth_date or len(birth_date) < 10:
        return None
    try:
        y, mo, d = (int(x) for x in birth_date[:10].split("-"))
        born = date(y, mo, d)
    except ValueError:
        return None
    now = today or date.today()
    months = (now.year - born.year) * 12 + (now.month - born.month) - (1 if now.day < born.day else 0)
    return max(0, months)


@dataclass(frozen=True)
class MemberAlias:
    real_id: str
    real_name: str
    birth_date: str | None
    opaque_id: str
    alias: str


class PrivacyGuard:
    """Bối cảnh ẩn danh hoá cho một lần gọi tool MCP."""

    def __init__(
        self,
        members: list[dict],
        *,
        custom_aliases: dict[str, str] | None = None,
        shared_aliases: dict[str, str] | None = None,
        known_secrets: list[str] | None = None,
        member_keys: dict[str, str] | None = None,
        hide_facility: bool = False,
        today: date | None = None,
    ):
        self.hide_facility = hide_facility
        self.today = today
        self.entries: list[MemberAlias] = []
        self.by_real_id: dict[str, MemberAlias] = {}
        self.by_folded_name: dict[str, MemberAlias] = {}
        self.by_ledger_key: dict[str, MemberAlias] = {}

        # Thứ tự bí danh: 1) bảng bí danh CHUNG (comm-radar, khoá là tên) thắng mọi thứ; 2) MCP_MEMBER_ALIASES (khoá id
        # 8 ký tự lowercase hoặc họ tên bỏ dấu); 3) không ai cấu hình → giữ TÊN THẬT (người dùng chọn vậy). Che ngày
        # sinh, số thẻ BHYT/CCCD, SĐT, chuỗi bí mật… vẫn giữ nguyên.
        shared_by_name: dict[str, str] = {}
        for k, v in (shared_aliases or {}).items():
            alias_val, fk = str(v or "").strip(), fold(str(k or ""))
            if alias_val and fk:
                shared_by_name.setdefault(fk, alias_val)
        cfg_by_id: dict[str, str] = {}
        cfg_by_name: dict[str, str] = {}
        for k, v in (custom_aliases or {}).items():
            alias_val = v.strip()
            if not alias_val:
                continue
            cfg_by_id[k.strip().lower()] = alias_val
            cfg_by_name[fold(k)] = alias_val

        ordered = sorted(members, key=lambda m: (m.get("birth_date") or "", m["id"]))
        chosen: dict[str, str] = {}
        for m in ordered:
            custom = (
                shared_by_name.get(fold(m["name"]))
                or cfg_by_id.get(m["id"].lower())
                or cfg_by_name.get(fold(m["name"]))
            )
            if custom:
                chosen[m["id"]] = custom

        for idx, m in enumerate(ordered, start=1):
            alias = chosen.get(m["id"]) or m["name"]  # không có bí danh → tên thật
            entry = MemberAlias(
                real_id=m["id"],
                real_name=m["name"],
                birth_date=m.get("birth_date"),
                opaque_id=f"p{idx}",
                alias=alias,
            )
            self.entries.append(entry)
            self.by_real_id[entry.real_id] = entry
            self.by_folded_name.setdefault(fold(entry.real_name), entry)
            if member_keys and entry.real_id in member_keys:
                self.by_ledger_key[member_keys[entry.real_id]] = entry

        # Tên trong bảng bí danh (bảng chung của comm-radar hoặc MCP_MEMBER_ALIASES) không phải thành viên hồ sơ:
        # vẫn che trong văn bản tự do (ghi chú khám, diễn giải chi phí…). Khoá là id thì bỏ qua.
        self.extra_names: list[tuple[str, str]] = []
        member_ids = {m["id"].lower() for m in members}
        extra_seen: set[str] = set()
        for k, v in [*(shared_aliases or {}).items(), *(custom_aliases or {}).items()]:  # bảng chung trước: thắng khi trùng
            key, alias_val = str(k or "").strip(), str(v or "").strip()
            if not key or not alias_val or key.lower() in member_ids or _ID_KEY.match(key):
                continue
            if fold(key) in self.by_folded_name or fold(key) in extra_seen:
                continue
            extra_seen.add(fold(key))
            self.extra_names.append((key, alias_val))

        # Biên dịch bộ quét PII (tên dài đứng trước để tránh thay một phần)
        self._name_patterns: list[tuple[re.Pattern[str], str]] = []
        seen_phrases: set[str] = set()
        named = [(e.real_name, e.alias) for e in self.entries if fold(e.alias) != fold(e.real_name)]
        named += self.extra_names  # chưa có bí danh thì không thay tên
        for real_name, alias_val in sorted(named, key=lambda t: -len(t[0])):
            parts = fold(real_name).split()
            candidates: list[str] = []
            if len(parts) >= 2:
                candidates.append(" ".join(parts))
                candidates.append(" ".join([*parts[1:], parts[0]]))
                candidates.append(" ".join([parts[-1], *parts[:-1]]))
                if len(parts) >= 3:
                    tail2 = parts[-2:]
                    if len(" ".join(tail2)) >= 6 and not all(w in _CLINICAL_WORDS for w in tail2):
                        candidates.append(" ".join(tail2))
            elif len(parts) == 1 and len(parts[0]) >= 4 and parts[0] not in _CLINICAL_WORDS:
                candidates.append(parts[0])
            for cand in candidates:
                if cand in seen_phrases:
                    continue
                seen_phrases.add(cand)
                pat = _vn_phrase_regex(cand)
                if pat:
                    self._name_patterns.append((pat, alias_val))

        self._dob_patterns: list[re.Pattern[str]] = []
        for entry in self.entries:
            pat = _birth_date_regex(entry.birth_date)
            if pat:
                self._dob_patterns.append(pat)

        self._secret_patterns: list[re.Pattern[str]] = []
        for s in sorted(set(known_secrets or ()), key=len, reverse=True):
            pat = _secret_regex(s)
            if pat:
                self._secret_patterns.append(pat)

        self._raw_keys: list[str] = sorted(self.by_ledger_key.keys(), key=len, reverse=True)

    def add_secrets(self, secrets: list[str]) -> None:
        """Thêm chuỗi phải che, biết được trong lúc chạy tool (số hợp đồng, tên người ngoài hồ sơ…)."""
        for s in sorted(set(secrets), key=len, reverse=True):
            pat = _secret_regex(s)
            if pat:
                self._secret_patterns.append(pat)

    # ------------------------------------------------------------------ giải tham số đầu vào
    def resolve_member(self, members: list[dict], ref: str) -> dict:
        """Tìm thành viên CHỈ theo opaque_id (p1) hoặc tên hiển thị (bí danh, hoặc tên nếu chưa có bí danh)."""
        needle = fold(ref)
        by_real = {m["id"]: m for m in members}
        for e in self.entries:
            if needle == fold(e.opaque_id) or needle == fold(e.alias):
                return by_real[e.real_id]
        hits = [e for e in self.entries if needle and needle in fold(e.alias)]
        if len(hits) == 1:
            return by_real[hits[0].real_id]
        shown = ", ".join(f"{e.alias} ({e.opaque_id})" for e in self.entries)
        if not hits:
            raise MemberNotFound(f"Không có thành viên khớp '{ref}'. Hiện có: {shown}")
        raise MemberNotFound(f"'{ref}' khớp nhiều thành viên: " + ", ".join(f"{e.alias} ({e.opaque_id})" for e in hits))

    def is_all(self, ref: str | None) -> bool:
        return not ref or fold(ref) in _ALL_KEYWORDS

    def alias_for(self, *, real_id: str | None = None, member_key: str | None = None, name: str | None = None) -> MemberAlias | None:
        if real_id and real_id in self.by_real_id:
            return self.by_real_id[real_id]
        if member_key and member_key in self.by_ledger_key:
            return self.by_ledger_key[member_key]
        if name and fold(name) in self.by_folded_name:
            return self.by_folded_name[fold(name)]
        return None

    # ------------------------------------------------------------------ ẩn danh hoá cấu trúc
    def public_member(self, m: dict) -> dict:
        e = self.by_real_id.get(m["id"])
        out: dict[str, Any] = {
            "id": e.opaque_id if e else "p?",
            "name": e.alias if e else "Thành viên",
            "gender": m.get("gender"),
            "age": m.get("age"),
            "deceased": bool(m.get("deceased")),
            "source_count": len(m["source_ids"]) if "source_ids" in m else m.get("source_count", 0),
        }
        if m.get("age") is not None and m["age"] < 5:
            am = age_months(m.get("birth_date"), self.today)
            if am is not None:
                out["age_months"] = am
        return out

    def sanitize_coverage(self, cov: dict) -> dict:
        return sanitize_coverage_dict(cov, guard=self)

    def sanitize_claim(self, claim: dict) -> dict:
        return sanitize_claim_dict(claim, guard=self)

    # ------------------------------------------------------------------ quét & che PII đệ quy
    def scrub_text(self, text: str) -> str:
        if not text:
            return text
        out = text
        for raw_key in self._raw_keys:
            if raw_key and raw_key in out:
                e = self.by_ledger_key[raw_key]
                out = out.replace(raw_key, e.opaque_id)
        for pat in self._secret_patterns:
            out = pat.sub("[MÃ_BH]", out)
        for pat, alias in self._name_patterns:
            out = pat.sub(alias, out)
        for pat in self._dob_patterns:
            out = pat.sub("[NGÀY_SINH]", out)
        out = _RE_EMAIL.sub("[EMAIL]", out)
        out = _RE_BHYT_LABELED.sub("[BHYT]", out)
        out = _RE_BHYT_BARE.sub("[BHYT]", out)
        out = _RE_INSURANCE_NO.sub(r"\1[MÃ_BH]", out)
        out = _RE_CCCD_LABELED.sub("[CCCD]", out)
        out = _RE_CCCD_BARE.sub("[CCCD]", out)
        out = _RE_PHONE_LABELED.sub("[SDT]", out)
        out = _RE_PHONE_CANDIDATE.sub(_replace_phone, out)
        out = _RE_ADDRESS_LABELED.sub("[ĐỊA_CHỈ]", out)
        out = _RE_PID_LABELED.sub("[MÃ_BN]", out)
        return out

    def scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.scrub_text(value)
        if isinstance(value, list):
            return [self.scrub(x) for x in value]
        if isinstance(value, tuple):
            return [self.scrub(x) for x in value]
        if isinstance(value, dict):
            # Nếu dict là đối tượng có member_id khớp real_id → đổi sang opaque_id + alias
            out: dict[str, Any] = {}
            mid = value.get("member_id")
            entry = self.by_real_id.get(mid) if isinstance(mid, str) else None
            for k, v in value.items():
                if k in _DROP_KEYS_STRICT:
                    continue
                if self.hide_facility and k in _FACILITY_KEYS:
                    if v:
                        out[k] = "[Cơ sở y tế]"
                    continue
                if k == "member_id" and entry is not None:
                    out[k] = entry.opaque_id
                    continue
                if k in {"member", "member_name"} and isinstance(v, str):
                    matched = entry or self.by_folded_name.get(fold(v))
                    out[k] = matched.alias if matched is not None else self.scrub_text(v)
                    continue
                if k == "member" and isinstance(v, dict) and isinstance(v.get("id"), str) and v["id"] in self.by_real_id:
                    out[k] = self.public_member(v)
                    continue
                out[k] = self.scrub(v)
            return out
        return value


def sanitize_coverage_dict(cov: dict, *, guard: PrivacyGuard | None = None) -> dict:
    """Làm sạch bản ghi thẻ bảo hiểm trước khi trả qua MCP.

    LUÔN bỏ `card_number` (thay bằng `has_card`) và `member_key` (chứa tên + ngày sinh), đúng cam kết README.
    Khi có `guard` (chế độ strict): thay `member_name` bằng `member` (bí danh) + `member_id` (opaque_id) và quét PII.
    """
    out = {k: v for k, v in cov.items() if k not in {"card_number", "member_key"}}
    out["has_card"] = bool(cov.get("card_number"))
    if guard is not None:
        e = guard.alias_for(member_key=cov.get("member_key"), name=cov.get("member_name"))
        out.pop("member_name", None)
        out["member"] = e.alias if e else "Thành viên"
        if e:
            out["member_id"] = e.opaque_id
        return guard.scrub(out)
    return out


def sanitize_claim_dict(claim: dict, *, guard: PrivacyGuard | None = None) -> dict:
    """Làm sạch bản ghi hồ sơ bồi thường trước khi trả qua MCP.

    Khi có `guard` (chế độ strict): bỏ `member_key`, `claim_number`, đường dẫn file cục bộ (`files` → `file_count`),
    thay `member_name` bằng bí danh và quét PII trên toàn bộ nội dung (kể cả `note` và `history`).
    """
    if guard is None:
        return {k: v for k, v in claim.items() if k != "member_key"}
    out = {k: v for k, v in claim.items() if k not in {"member_key", "member_name", "claim_number", "files"}}
    e = guard.alias_for(member_key=claim.get("member_key"), name=claim.get("member_name"))
    out["member"] = e.alias if e else "Thành viên"
    if e:
        out["member_id"] = e.opaque_id
    out["has_claim_number"] = bool(claim.get("claim_number"))
    out["file_count"] = len(claim.get("files") or [])
    return guard.scrub(out)
