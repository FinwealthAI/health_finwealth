"""Bản nháp → xem trước → ghi vào hồ sơ. Dùng chung cho CLI (mode API) và MCP (mode MCP).

Bản nháp chứa dữ liệu sức khoẻ: lưu ở IMPORT_DRAFT_DIR (mặc định mcp/drafts/, đã gitignore), quyền 600.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import ledger
from ..compact import fold
from ..records import HealthRecords, resolve_member
from . import validate
from .fhir import KIND_LABEL, build_bundle
from .schema import ExtractedDocument
from .tidy import tidy
from .validate import normalize

DRAFT_DIR = Path(os.environ.get("IMPORT_DRAFT_DIR") or Path(__file__).resolve().parents[2] / "drafts")
MAX_FILE_BYTES = 15 * 1024 * 1024


class ImportError_(ValueError):
    pass


def _ensure_dir() -> Path:
    DRAFT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    (DRAFT_DIR / "committed").mkdir(mode=0o700, exist_ok=True)
    return DRAFT_DIR


def _write_private(path: Path, data: Any) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def _sha256(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(p.read_bytes())
    return h.hexdigest()


def _imported_index() -> dict:
    f = _ensure_dir() / "imported.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}


async def resolve_target_member(records: HealthRecords, member: str | None, new_member: dict | None) -> dict:
    """Thành viên có sẵn (theo id/tên) hoặc thành viên mới {name, birth_date, gender}."""
    if new_member:
        name = (new_member.get("name") or "").strip()
        if not name:
            raise ImportError_("new_member cần 'name'")
        bd = (new_member.get("birth_date") or "").strip() or None
        if bd and len(bd) not in (4, 10):
            raise ImportError_("new_member.birth_date phải là YYYY-MM-DD hoặc YYYY")
        existing = await records.members()
        for m in existing:
            if fold(m["name"]) == fold(name) and (m.get("birth_date") or "")[:4] == (bd or "")[:4]:
                return {"name": m["name"], "birth_date": m.get("birth_date"), "gender": m.get("gender"),
                        "member_id": m["id"], "existing": True}
        gender = new_member.get("gender")
        if gender not in (None, "male", "female", "other"):
            raise ImportError_("new_member.gender là male | female | other")
        return {"name": name, "birth_date": bd, "gender": gender, "member_id": None, "existing": False}
    if not member:
        raise ImportError_("Cần 'member' (thành viên có sẵn) hoặc 'new_member' (người mới).")
    m = resolve_member(await records.members(), member)
    return {"name": m["name"], "birth_date": m.get("birth_date"), "gender": m.get("gender"),
            "member_id": m["id"], "existing": True}


ALLOWED_SUFFIX = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".pdf"}


def sniff_kind(head: bytes) -> str | None:
    """Loại file theo NỘI DUNG (byte đầu), không tin đuôi file: chỉ nhận ảnh / PDF."""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heif", b"hevc"):
        return "image/heic"
    return None


def check_files(paths: list[str] | None) -> list[Path]:
    """Chỉ nhận ẢNH / PDF thật (đuôi + nội dung). Đường dẫn do MCP (model) đưa vào — chặn để model bị lừa
    (prompt-injection) không thể chép .env, khoá, file hệ thống… vào hồ sơ rồi tải lại qua web."""
    out = []
    for p in paths or []:
        f = Path(p).expanduser().resolve()
        if not f.is_file():
            raise ImportError_(f"Không thấy file: {p}")
        if f.suffix.lower() not in ALLOWED_SUFFIX:
            raise ImportError_(f"Chỉ nhận ảnh hoặc PDF (JPG/PNG/WEBP/HEIC/PDF): {f.name}")
        if f.stat().st_size > MAX_FILE_BYTES:
            raise ImportError_(f"File quá lớn (>{MAX_FILE_BYTES // 1024 // 1024} MB): {f.name}")
        with open(f, "rb") as fh:
            if not sniff_kind(fh.read(16)):
                raise ImportError_(f"Nội dung {f.name} không phải ảnh hoặc PDF.")
        out.append(f)
    return out


MAX_UPLOAD_FILES = 12
# Giới hạn một request MCP (mặc định của thư viện là 4 MiB — không đủ cho vài trang siêu âm gửi kèm dạng base64).
MCP_MAX_REQUEST_BYTES = 64 * 1024 * 1024


def save_uploads(items: list[tuple[str, bytes]]) -> list[Path]:
    """Lưu file gửi kèm (từ MCP ở máy khác) vào data/files/upload-<ngẫu nhiên>/, quyền 600 — như upload trên web.
    Chỉ nhận ảnh / PDF thật (theo nội dung), tối đa MAX_UPLOAD_FILES file, mỗi file ≤ MAX_FILE_BYTES. Tên file chỉ giữ
    ký tự an toàn (không có đường dẫn) nên không ghi ra ngoài thư mục upload được. Kiểm hết rồi mới ghi."""
    if len(items) > MAX_UPLOAD_FILES:
        raise ImportError_(f"Tối đa {MAX_UPLOAD_FILES} file mỗi phiếu.")
    for name, data in items:
        if not data:
            raise ImportError_(f"File rỗng: {name}")
        if len(data) > MAX_FILE_BYTES:
            raise ImportError_(f"File quá lớn (>{MAX_FILE_BYTES // 1024 // 1024} MB): {name}")
        if not sniff_kind(data[:16]):
            raise ImportError_(f"Nội dung {name} không phải ảnh hoặc PDF — chỉ nhận JPG/PNG/WEBP/HEIC/PDF.")
    if not items:
        return []
    folder = ledger.DB_PATH.parent / "files" / f"upload-{secrets.token_hex(6)}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder.parent, 0o700)
    saved = []
    for i, (name, data) in enumerate(items):
        clean = "".join(ch for ch in os.path.basename(name or "") if ch.isalnum() or ch in "._-")[-80:] or "tep"
        dst = folder / f"{i + 1:02d}-{clean}"
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        saved.append(dst)
    return saved


def align_with_member(doc: ExtractedDocument, member: dict) -> dict:
    """Người dùng chọn/gõ thành viên là nguồn đúng; AI hay đọc sót dấu tên riêng. Nếu tên AI đọc chỉ lệch nhẹ thì lấy
    theo thành viên (khỏi phải sửa tay); lệch hẳn (có thể nhầm người) thì giữ nguyên để cảnh báo chặn.
    Thành viên MỚI chưa có ngày sinh/giới tính thì lấy từ phiếu (hiện ở thẻ «Ghi vào hồ sơ của» để soát). Trả về member."""
    p = doc.patient
    if member.get("existing") is not True:
        if not member.get("birth_date") and p.birth_date and len(p.birth_date) in (4, 10):
            member = {**member, "birth_date": p.birth_date}
        if not member.get("gender") and p.gender in ("male", "female"):
            member = {**member, "gender": p.gender}
    if p.name and member.get("name") and p.name != member["name"] \
            and validate.names_match(p.name, member["name"], validate.lenient_name_check(member, p.birth_date)):
        p.name = member["name"]
    return member


PENDING_MEMBER = {"name": "", "birth_date": None, "gender": None, "member_id": None, "existing": False}


def guess_member(members: list[dict], doc: ExtractedDocument) -> tuple[dict, list[dict], list[tuple[str, str]]]:
    """Tự nhận phiếu của ai: so tên (bỏ dấu, chịu được AI sót dấu / gõ cụt) + năm sinh trên phiếu với các thành viên.
    Trả (thành viên đích, các ứng viên khi mơ hồ, ghi chú để hiện cho người soát). Không bao giờ tự gộp khi mơ hồ:
    khớp đúng 1 người → người đó; không khớp ai → gợi ý NGƯỜI MỚI theo phiếu; khớp nhiều người → để trống, hỏi."""
    p = doc.patient
    if not (p.name or "").strip():
        return dict(PENDING_MEMBER, auto=True), [], [
            ("nghiem_trong", "AI không đọc được tên người bệnh trên phiếu — nhập người bệnh ở thẻ «Ghi vào hồ sơ của».")]
    year = (p.birth_date or "")[:4]
    cands = []
    for m in members:
        my = (m.get("birth_date") or "")[:4]
        if year and my and year != my:
            continue                                   # khác năm sinh → chắc chắn người khác
        if validate.names_match(p.name, m["name"], lenient=True):
            cands.append(m)
    if len(cands) > 1:                                 # mơ hồ: ưu tiên trùng năm sinh, rồi trùng hẳn tên
        for narrower in ([m for m in cands if year and (m.get("birth_date") or "")[:4] == year],
                         [m for m in cands if fold(m["name"]) == fold(p.name)]):
            if len(narrower) == 1:
                cands = narrower
                break
    if len(cands) == 1:
        m = cands[0]
        notes = [] if fold(m["name"]) == fold(p.name) else [
            ("kiem_tra", f"Tự nhận là «{m['name']}» (tên trên phiếu «{p.name}» gần đúng) — kiểm tra đúng người.")]
        return {"name": m["name"], "birth_date": m.get("birth_date"), "gender": m.get("gender"),
                "member_id": m["id"], "existing": True, "auto": True}, [], notes
    if cands:
        names = ", ".join(m["name"] + (f" ({m['birth_date'][:4]})" if m.get("birth_date") else "") for m in cands)
        return dict(PENDING_MEMBER, auto=True), cands, [
            ("nghiem_trong", f"Tên trên phiếu «{p.name}» khớp nhiều thành viên: {names} — chọn đúng người ở thẻ «Ghi vào hồ sơ của».")]
    name = " ".join(w.capitalize() for w in p.name.split())
    new = {"name": name, "birth_date": p.birth_date if p.birth_date and len(p.birth_date) in (4, 10) else None,
           "gender": p.gender if p.gender in ("male", "female", "other") else None,
           "member_id": None, "existing": False, "auto": True}
    return new, [], [("kiem_tra", f"Không khớp thành viên nào — sẽ tạo NGƯỜI MỚI «{name}». "
                                  "Kiểm tra họ tên cho đúng dấu (AI hay sót dấu) trước khi ghi.")]


def create_draft(doc: ExtractedDocument, member: dict, files: list[Path], mode: str, meta: dict | None = None, *,
                 owner: str, notes: list[tuple[str, str]] | None = None, candidates: list[dict] | None = None) -> dict:
    """`owner` = tài khoản — bản nháp chỉ hiện/ghi được bởi đúng tài khoản đó.
    `notes`/`candidates`: kết quả `guess_member` khi tự nhận người bệnh."""
    member = {**member, "owner": owner}
    doc = tidy(doc)
    member = align_with_member(doc, member)
    norm = normalize(doc, member)
    for level, msg in notes or []:
        norm.warn(level, msg)
    sha = _sha256(files) if files else None
    dup = _imported_index().get(f"{owner}:{sha}") if sha else None   # theo TỪNG tài khoản: không lộ tên người nhà khác
    if dup:
        norm.warn("nghiem_trong", f"File này ĐÃ được nhập ngày {dup['committed_at'][:10]} cho {dup['member']}.")
    draft = {
        "id": secrets.token_hex(4),
        "owner": owner,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": mode,
        "member": member,
        "files": [str(f) for f in files],
        "sha256": sha,
        "document": doc.model_dump(mode="json"),
        "warnings": [asdict(w) for w in norm.warnings],
        "meta": meta or {},
        "member_candidates": [{"name": m["name"], "birth_date": m.get("birth_date")} for m in candidates or []],
    }
    _write_private(_ensure_dir() / f"{draft['id']}.json", draft)
    return draft


def load_draft(draft_id: str, owner: str | None = None) -> dict:
    """owner=None chỉ dùng nội bộ (CLI cục bộ); web/MCP luôn truyền owner để không đọc được nháp của tài khoản khác."""
    if not draft_id.isalnum():
        raise ImportError_("draft_id không hợp lệ")
    f = _ensure_dir() / f"{draft_id}.json"
    if not f.is_file():
        done = DRAFT_DIR / "committed" / f"{draft_id}.json"
        if done.is_file() and (owner is None or json.loads(done.read_text(encoding="utf-8")).get("owner") == owner):
            raise ImportError_("Bản nháp này đã được ghi vào hồ sơ rồi.")
        raise ImportError_(f"Không có bản nháp {draft_id}")
    draft = json.loads(f.read_text(encoding="utf-8"))
    if owner is not None and draft.get("owner") != owner:
        raise ImportError_(f"Không có bản nháp {draft_id}")
    return draft


def list_drafts(owner: str | None = None) -> list[dict]:
    out = []
    for f in sorted(_ensure_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        if f.name == "imported.json":
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        if owner is not None and d.get("owner") != owner:
            continue
        out.append({"id": d["id"], "created_at": d["created_at"], "member": d["member"]["name"],
                    "kind": KIND_LABEL.get(d["document"]["document_kind"]), "date": d["document"].get("document_date"),
                    "blocking": sum(1 for w in d["warnings"] if w["level"] == "nghiem_trong")})
    return out


def update_draft(draft_id: str, doc: ExtractedDocument, owner: str | None = None, *, mode: str | None = None,
                 meta: dict | None = None, member: dict | None = None,
                 notes: list[tuple[str, str]] | None = None) -> dict:
    """Lưu bản người dùng đã sửa trên giao diện (hoặc bản AI vừa đọc lại: mode='api' + meta); tính lại cảnh báo.
    `member`: đổi người được ghi hồ sơ (kết quả `resolve_target_member`) — sửa nhầm tên/ngày sinh lúc tạo bản nháp."""
    draft = load_draft(draft_id, owner)
    if member:
        draft["member"] = member
        if not member.get("auto"):
            draft["member_candidates"] = []        # người dùng đã chọn người → hết mơ hồ
    if mode:
        draft["mode"] = mode
    if meta is not None:
        draft["meta"] = meta
    doc = tidy(doc)
    draft["member"] = align_with_member(doc, draft["member"])
    norm = normalize(doc, draft["member"])
    draft["document"] = doc.model_dump(mode="json")
    for level, msg in notes or []:
        norm.warn(level, msg)
    warnings = [asdict(w) for w in norm.warnings]
    dup = [w for w in draft["warnings"] if w["message"].startswith("File này ĐÃ được nhập")]
    draft["warnings"] = dup + warnings
    draft["edited_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_private(DRAFT_DIR / f"{draft_id}.json", draft)
    return draft


def discard_draft(draft_id: str, owner: str | None = None) -> None:
    load_draft(draft_id, owner)
    (DRAFT_DIR / f"{draft_id}.json").unlink()


def preview(draft: dict) -> str:
    """Bản xem trước dạng markdown cho người soát (CLI in ra, MCP trả cho client hiển thị)."""
    doc = ExtractedDocument.model_validate(draft["document"])
    norm = normalize(doc, draft["member"])
    m = draft["member"]
    lines = [f"### Bản nháp `{draft['id']}` — {KIND_LABEL.get(doc.document_kind)}",
             f"- **Người bệnh:** {m['name']}" + (f" (sinh {m['birth_date']})" if m.get("birth_date") else "")
             + ("" if m.get("existing") else " — **THÀNH VIÊN MỚI**"),
             f"- **Trên phiếu:** {doc.patient.name or '?'}" + (f", sinh {doc.patient.birth_date}" if doc.patient.birth_date else ""),
             f"- **Ngày:** {doc.document_date or '?'} · **Nơi khám:** {doc.facility or '?'}"
             + (f" · **BS:** {doc.doctor}" if doc.doctor else "")]
    if doc.reason:
        lines.append(f"- **Lý do khám:** {doc.reason}")
    if doc.diagnoses:
        lines.append("- **Chẩn đoán:** " + "; ".join(f"{d.name}" + (f" [{d.icd10}]" if d.icd10 else "") for d in doc.diagnoses))
    if norm.labs:
        lines += ["", "| Xét nghiệm | Kết quả | Đơn vị | Tham chiếu | Đánh giá | Mã |", "|---|---|---|---|---|---|"]
        for n in norm.labs:
            code = f"{n.loinc}{' (AI đoán)' if n.loinc_source == 'ai' else ''}" if n.loinc else "—"
            lines.append(f"| {n.name} | {n.raw_value} | {n.unit or ''} | {n.ref_text or ''} | "
                         f"{ {'H': '↑ cao', 'L': '↓ thấp', 'A': 'bất thường', 'N': ''}.get(n.interpretation or '', '')} | {code} |")
    if doc.vital_signs:
        lines.append("- **Sinh tồn:** " + "; ".join(f"{v.kind} {v.value}{(' ' + v.unit) if v.unit else ''}" for v in doc.vital_signs))
    if doc.medications:
        lines += ["", "**Thuốc:**"] + [f"- {x.name}" + (f" — {x.dosage}" if x.dosage else "")
                                       + (f" ({x.quantity})" if x.quantity else "") for x in doc.medications]
    for it in doc.imaging_or_procedures:
        lines.append(f"- **{it.name}:** {it.conclusion or it.findings or ''}")
    if doc.immunizations:
        lines += ["", "**Tiêm chủng:**"] + [
            f"- {x.date or doc.document_date or '?'}: {x.vaccine}" + (f" ({x.disease})" if x.disease else "")
            + (f" — {x.dose}" if x.dose else "") + (f", lô {x.lot}" if x.lot else "") for x in doc.immunizations]
    if doc.conclusion:
        lines.append(f"- **Kết luận/lời dặn:** {doc.conclusion}")
    if doc.follow_up_date:
        lines.append(f"- **Hẹn tái khám:** {doc.follow_up_date}")
    if doc.billing:
        b = doc.billing
        money = [f"tổng {b.total_amount}" if b.total_amount else None,
                 f"BHYT trả {b.insurance_paid}" if b.insurance_paid else None,
                 f"**gia đình trả {b.patient_paid}**" if b.patient_paid else None]
        lines.append(f"- **Viện phí** (HĐ {b.invoice_number or '?'}, {b.invoice_date or doc.document_date or '?'}): "
                     + ", ".join(x for x in money if x))
    if draft["files"]:
        lines.append(f"- **Đính kèm:** {', '.join(Path(f).name for f in draft['files'])}")
    if norm.warnings:
        icon = {"nghiem_trong": "⛔", "kiem_tra": "⚠️", "thong_tin": "ℹ️"}
        lines += ["", "**Cần kiểm tra:**"] + [f"- {icon[w.level]} {w.message}" for w in norm.warnings]
    lines += ["", "→ Đúng thì `commit` bản nháp này; sai thì sửa/đọc lại rồi tạo bản nháp mới."
              + (" Có cảnh báo ⛔: chỉ ghi khi đã kiểm tra và xác nhận (force)." if norm.blocking else "")]
    return "\n".join(lines)


async def commit(client, draft_id: str, force: bool = False, attach_files: bool = True,
                 owner: str | None = None) -> dict:
    """Ghi vào kho CỦA TÀI KHOẢN của `client`; chỉ ghi nháp thuộc đúng tài khoản đó."""
    owner = owner or (await client.me()).get("username")
    if not owner:
        raise ImportError_("Không xác định được tài khoản để ghi")
    draft = load_draft(draft_id, owner)
    if not (draft["member"].get("name") or "").strip():
        raise ImportError_("Chưa rõ phiếu của ai — nhập họ tên người bệnh ở thẻ «Ghi vào hồ sơ của» rồi ghi lại.")
    draft["member"]["owner"] = owner
    doc = ExtractedDocument.model_validate(draft["document"])
    norm = normalize(doc, draft["member"])
    blocking = [w.message for w in norm.blocking] + [w["message"] for w in draft["warnings"]
                                                     if w["message"].startswith("File này ĐÃ được nhập")]
    if blocking and not force:
        raise ImportError_("Bản nháp còn cảnh báo nghiêm trọng: " + " | ".join(blocking)
                           + " — kiểm tra lại; chắc chắn đúng thì commit với force=true.")
    files = [Path(f) for f in draft["files"] if Path(f).is_file()] if attach_files else []
    bundle = build_bundle(doc, norm, draft["member"], files)
    payload = json.dumps(bundle, ensure_ascii=False).encode()
    result = await client.upload_bundle(payload, filename=f"vn-import-{draft_id}.json")
    encounter_id = next((e["resource"]["id"] for e in bundle["entry"]
                         if e["resource"]["resourceType"] == "Encounter"), None)
    kept = keep_copies(draft_id, [Path(f) for f in draft["files"] if Path(f).is_file()])
    with ledger.connect() as conn:
        booked = ledger.record_document(
            conn, draft_id=draft_id, member=draft["member"], doc_date=doc.document_date, kind=doc.document_kind,
            facility=doc.facility, encounter_id=encounter_id, files=[str(f) for f in kept],
            billing=doc.billing.model_dump() if doc.billing else None,
            has_meds=bool(doc.medications), has_labs=bool(doc.lab_results or doc.imaging_or_procedures))
        claim = ledger.get_claim(conn, booked["claim_id"]) if booked["claim_id"] else None
    draft["committed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    draft["store_result"] = {"resources": len(bundle["entry"]),
                              "updated": len((result or {}).get("UpdatedResources") or [])}
    _write_private(DRAFT_DIR / "committed" / f"{draft_id}.json", draft)
    (DRAFT_DIR / f"{draft_id}.json").unlink()
    if draft.get("sha256"):
        idx = _imported_index()
        idx[f"{owner}:{draft['sha256']}"] = {"committed_at": draft["committed_at"], "member": draft["member"]["name"],
                                             "draft_id": draft_id}
        _write_private(DRAFT_DIR / "imported.json", idx)
    out = {"draft_id": draft_id, "member": draft["member"]["name"], "resources_sent": len(bundle["entry"]),
           "stored": draft["store_result"]["updated"]}
    if booked["invoice_id"]:
        out["invoice_id"] = booked["invoice_id"]
    if claim:
        out["claim"] = {"id": claim["id"], "insurer": claim["insurer"], "status": claim["status_label"],
                        "amount_claimed": ledger.vnd(claim["amount_claimed"]), "deadline": claim["deadline"],
                        "missing_documents": [c["label"] for c in claim["checklist"] if not c["have"]]}
    return out


def keep_copies(draft_id: str, files: list[Path]) -> list[Path]:
    """Chép file gốc vào data/files/<draft_id>/ (quyền 700/600) để còn nộp hồ sơ bồi thường dù file gốc bị xoá/dời."""
    import shutil
    if not files:
        return []
    target = ledger.DB_PATH.parent / "files" / draft_id
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)
    out = []
    store = (ledger.DB_PATH.parent / "files").resolve()
    for f in files:
        if store in f.resolve().parents:  # đã nằm trong kho (tải lên qua giao diện web) — không chép lần nữa
            out.append(f)
            continue
        dst = target / f.name
        shutil.copyfile(f, dst)
        os.chmod(dst, 0o600)
        out.append(dst)
    return out


def backfill_ledger() -> int:
    """Ghi vào sổ các phiếu đã commit trước khi có sổ (idempotent theo draft_id)."""
    n = 0
    with ledger.connect() as conn:
        done = {r[0] for r in conn.execute("SELECT draft_id FROM document")}
        for f in sorted((_ensure_dir() / "committed").glob("*.json")):
            d = json.loads(f.read_text(encoding="utf-8"))
            if d["id"] in done or not d.get("owner"):
                continue
            doc = ExtractedDocument.model_validate(d["document"])
            ledger.record_document(conn, draft_id=d["id"], member=d["member"], doc_date=doc.document_date,
                                   kind=doc.document_kind, facility=doc.facility, encounter_id=None,
                                   files=d["files"], billing=doc.billing.model_dump() if doc.billing else None,
                                   has_meds=bool(doc.medications),
                                   has_labs=bool(doc.lab_results or doc.imaging_or_procedures))
            n += 1
    return n
