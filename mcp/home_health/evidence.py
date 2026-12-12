"""Chứng từ đi kèm câu trả lời MCP: mỗi mục trả về chỉ được tới phiếu gốc đã chép ra nó.

Mỗi lần nhập phiếu (ảnh / PDF) hay tải bundle là một NGUỒN (fhir_source); mọi bản ghi của phiếu nằm trong nguồn đó, ảnh /
PDF gốc là DocumentReference cùng nguồn (attachment.data). Vì vậy chứng từ của một mục = (nguồn, bản ghi):

- Mỗi mục trong kết quả tool đọc mang `evidence` = mã ngắn "<nguồn 8 ký tự>/<bản ghi 8 ký tự>" (cite_row).
- Cuối kết quả, `attach` thêm `evidence_index`: mỗi phiếu được nhắc tới một dòng (loại phiếu, ngày, nơi khám, tệp gốc,
  đường mở trên web) và `evidence_note` nói cách dùng; mục KHÔNG có `evidence` là số tự tính / gia đình khai.
- Tool get_evidence(ref) (server.py) mở một mã: nguyên văn các trường đã chép từ phiếu cho bản ghi đó (như trang
  /ban-ghi trên web), toàn bộ nội dung đã chép của phiếu, và — chỉ khi gọi rõ include_file — tệp ảnh / PDF gốc.

Mọi chữ ở đây vẫn đi qua PrivacyGuard.scrub như phần còn lại của kết quả (server.guarded). Ảnh / PDF gốc thì KHÔNG che
được (họ tên, số thẻ in trên giấy) nên ở chế độ strict chỉ gửi khi chủ bật MCP_EVIDENCE_FILES=1 (xem file_allowed).
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any

from . import compact, ledger
from .lite import STRIPPED
from .store.local import IMPORT_PREFIX
from .vn_import.fhir import KIND_LABEL
from .web import fhir_view

SHORT = 8
REF_RE = re.compile(r"^\s*([A-Za-z0-9-]{4,64})(?:/([A-Za-z0-9.-]{1,64}))?(?:#(\d{1,3}))?\s*$")
# Loại bản ghi không phải nội dung y khoa của phiếu (định danh người bệnh, cơ sở, bác sĩ, tệp) — không liệt kê trong
# "nội dung đã chép"; tệp gốc nằm ở `files`.
NOT_CONTENT = {"Patient", "Organization", "Practitioner", "PractitionerRole", "Location", "DocumentReference", "Binary",
               "Media", "RelatedPerson"}
TYPE_TO_RECORD = {rt: (name, fn) for name, (rt, fn) in compact.RECORD_TYPES.items()}
# Trường định danh không cần để kiểm một con số (như compact.py: không trả địa chỉ, SĐT, mã định danh, tên người bệnh)
SKIP_LABELS = {"Mã định danh", "Địa chỉ", "Liên hệ", "Người bệnh"}
CONTENT_LIMIT = 200          # số bản ghi tối đa trong "nội dung đã chép" của một phiếu
FILE_MAX_BYTES = 8 * 1024 * 1024
NOTE = ("Mỗi mục có `evidence` là mã chứng từ (phiếu/dòng). `evidence_index` liệt kê phiếu gốc: loại, ngày, nơi khám, tệp "
        "ảnh/PDF, đường mở trên web Health. Khi trả lời, LUÔN dẫn chứng từ cho từng con số / kết luận (vd \"theo Phiếu "
        "xét nghiệm ngày 12/11/2026, mã a1b2c3d4/e5f6a7b8\"). Gọi get_evidence(ref) để xem nguyên văn dòng đã chép từ "
        "phiếu. Mục KHÔNG có `evidence` là số do Health tự tính hoặc gia đình tự khai — nói rõ là không có chứng từ.")


def short(x: str | None) -> str:
    x = x or ""
    return x[:SHORT] if len(x) > SHORT else x


def ref(source_id: str, resource_id: str | None = None) -> str:
    return short(source_id) + (f"/{short(resource_id)}" if resource_id else "")


def cite_row(item: dict, row: dict) -> dict:
    """Gắn mã chứng từ của `row` (dòng kho hồ sơ) vào mục đã rút gọn `item`. Trả lại chính `item`."""
    sid, rid = row.get("source_id"), row.get("source_resource_id")
    if sid:
        item["evidence"] = ref(sid, rid)
    return item


def cite_ids(item: dict, sid: str | None, rid: str | None = None) -> dict:
    if sid:
        item["evidence"] = ref(sid, rid)
    return item


def parse(code: str) -> tuple[str, str | None, int | None]:
    m = REF_RE.match(code or "")
    if not m:
        raise ValueError(f"Mã chứng từ không hợp lệ: '{code}' (dạng a1b2c3d4 hoặc a1b2c3d4/e5f6a7b8).")
    return m.group(1), m.group(2), int(m.group(3)) if m.group(3) else None


def collect(value: Any, out: set[str] | None = None) -> set[str]:
    """Mọi mã nguồn (8 ký tự đầu) xuất hiện trong khoá `evidence` của kết quả."""
    out = set() if out is None else out
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "evidence" and isinstance(v, str):
                out.add(v.split("/", 1)[0])
            elif isinstance(v, (dict, list)):
                collect(v, out)
    elif isinstance(value, list):
        for v in value:
            collect(v, out)
    return out


def file_allowed(settings) -> bool:
    """Có được gửi tệp ảnh / PDF gốc qua MCP không: chế độ off (máy của chủ) mặc định có; strict (dữ liệu đi lên AI đám
    mây) chỉ khi MCP_EVIDENCE_FILES=1 — ảnh không che được tên / số thẻ in trên giấy."""
    flag = getattr(settings, "mcp_evidence_files", None)
    if flag is None:
        return not settings.mcp_strict
    return bool(flag)


class Evidence:
    """Tra chứng từ trong kho của MỘT tài khoản (LocalStore)."""

    def __init__(self, client, web_url: str = ""):
        self.client = client
        self.web_url = (web_url or "").rstrip("/")

    def _url(self, path: str) -> str:
        return f"{self.web_url}{path}" if self.web_url else path

    async def _sources(self) -> list[dict]:
        return await self.client.list_sources()

    async def resolve_source(self, sid_prefix: str, sources: list[dict] | None = None) -> dict:
        sources = sources if sources is not None else await self._sources()
        hits = [s for s in sources if s["id"] == sid_prefix] or [s for s in sources if s["id"].startswith(sid_prefix)]
        if not hits:
            raise ValueError(f"Không có phiếu nào mang mã '{sid_prefix}' trong hồ sơ.")
        if len(hits) > 1:
            raise ValueError(f"Mã '{sid_prefix}' khớp nhiều phiếu — dùng mã dài hơn.")
        return hits[0]

    def _ledger_doc(self, src: dict) -> dict | None:
        label = src.get("label") or ""
        if not (label.startswith(IMPORT_PREFIX) and label.endswith(".json")):
            return None
        draft_id = label[len(IMPORT_PREFIX):-len(".json")]
        with ledger.connect() as conn:
            row = conn.execute("SELECT doc_date, kind, facility FROM document WHERE draft_id=?", (draft_id,)).fetchone()
        return dict(row) if row else None

    async def describe_source(self, src: dict, rows: list[dict] | None = None) -> dict:
        """Một dòng `evidence_index`: phiếu gốc của một nguồn."""
        sid = src["id"]
        rows = rows if rows is not None else await self.client.source_rows(sid)
        docs = [r for r in rows if r["source_resource_type"] == "DocumentReference"]
        encs = [r for r in rows if r["source_resource_type"] == "Encounter"]
        led = self._ledger_doc(src)
        files = []
        for r in docs:
            for f in fhir_view.file_entries(r["resource_raw"], sid, r["source_resource_id"]):
                if f["src"] in ("data", None) or (f["src"] or "").startswith("binary:"):
                    entry = {"file": ref(sid, r["source_resource_id"]) + f"#{f['i']}", "name": f["title"],
                             "type": f["type"] or None, "size": f.get("size"), "open": self._url(f["url"])}
                    files.append({k: v for k, v in entry.items() if v not in (None, "")})
        kind = None
        if led and led.get("kind"):
            kind = KIND_LABEL.get(led["kind"], "Giấy tờ y tế")
        elif docs:
            kind = compact.concept_text(docs[0]["resource_raw"].get("type"))
        enc = compact.encounter(encs[0]) if encs else {}
        day = (led or {}).get("doc_date") or enc.get("date") or next(
            (compact.date_of(r) for r in docs if compact.date_of(r)), None)
        out = {
            "doc": short(sid),
            "type": kind or ("Phiếu nhập từ ảnh/PDF" if (src.get("label") or "").startswith(IMPORT_PREFIX)
                             else "Hồ sơ FHIR tải lên"),
            "date": day,
            "facility": (led or {}).get("facility") or enc.get("facility"),
            "files": files,
            "open": self._url(f"/nguon/{sid}"),
        }
        if not files:
            out["note"] = "Không có ảnh/PDF gốc lưu kèm (nhập tay, hoặc nhập không kèm tệp) — chỉ có nội dung đã chép."
        return {k: v for k, v in out.items() if v not in (None, "")}

    async def attach(self, result: Any) -> Any:
        """Thêm `evidence_index` + `evidence_note` vào kết quả dict có mục mang `evidence`."""
        if not isinstance(result, dict) or "error" in result:
            return result
        prefixes = collect(result)
        if not prefixes:
            result.setdefault("evidence_note", "Kết quả này không có mục nào lấy từ phiếu — không có chứng từ đi kèm.")
            return result
        sources = await self._sources()
        index = []
        for p in sorted(prefixes):
            try:
                src = await self.resolve_source(p, sources)
            except ValueError:
                continue
            index.append(await self.describe_source(src))
        index.sort(key=lambda d: d.get("date") or "", reverse=True)
        result["evidence_index"] = index
        result["evidence_note"] = NOTE
        return result

    async def open(self, code: str, *, include_file: bool = False, file_allowed: bool = False) -> tuple[dict, dict | None]:
        """get_evidence: → (thông tin chứng từ, tệp {data, mime, name} hoặc None)."""
        sid_p, rid_p, file_idx = parse(code)
        src = await self.resolve_source(sid_p)
        rows = await self.client.source_rows(src["id"])
        info: dict[str, Any] = {"ref": code.strip(), "document": await self.describe_source(src, rows)}
        target = None
        if rid_p:
            hits = [r for r in rows if r["source_resource_id"] == rid_p] or \
                   [r for r in rows if r["source_resource_id"].startswith(rid_p)]
            if not hits:
                raise ValueError(f"Phiếu '{short(src['id'])}' không có dòng '{rid_p}'.")
            if len(hits) > 1:
                raise ValueError(f"'{rid_p}' khớp nhiều dòng trong phiếu — dùng mã dài hơn.")
            target = hits[0]
            rt = target["source_resource_type"]
            rec: dict[str, Any] = {"kind": fhir_view.TYPE_LABEL.get(rt, rt)}
            if rt in TYPE_TO_RECORD:
                rec["summary"] = TYPE_TO_RECORD[rt][1](target)
            if rt not in ("Patient", "DocumentReference", "Binary"):
                rec["as_recorded"] = [{"label": f["label"], "text": "; ".join(p["text"] for p in f["parts"])}
                                      for f in fhir_view.describe(target["resource_raw"], src["id"])
                                      if f["label"] not in SKIP_LABELS]
            info["record"] = rec
        content: dict[str, list] = {}
        n = 0
        for r in rows:
            rt = r["source_resource_type"]
            if rt in NOT_CONTENT or rt not in TYPE_TO_RECORD or n >= CONTENT_LIMIT:
                continue
            name, fn = TYPE_TO_RECORD[rt]
            content.setdefault(name, []).append(cite_row(fn(r), r))
            n += 1
        info["document_content"] = content
        if n >= CONTENT_LIMIT:
            info["document_content_truncated"] = True
        info["how_to_verify"] = ("Mở `document.open` (hoặc từng tệp trong `document.files`) trên web Health để đối chiếu "
                                 "với ảnh/PDF gốc. Nội dung ở đây là phần đã chép từ phiếu lúc nhập (có thể do AI đọc ảnh) — "
                                 "ảnh gốc là căn cứ cuối cùng.")
        if not include_file:
            return info, None
        if not file_allowed:
            info["file"] = ("Không gửi ảnh/PDF gốc qua MCP ở chế độ riêng tư (ảnh không che được họ tên, số thẻ in trên "
                            "giấy). Mở đường dẫn trong `document.files` trên web Health; chủ có thể bật MCP_EVIDENCE_FILES=1.")
            return info, None
        return info, await self._file(src["id"], rows, target, file_idx or 0, info)

    async def _file(self, sid: str, rows: list[dict], target: dict | None, idx: int, info: dict) -> dict | None:
        holder = target if target is not None and fhir_view.attachments(target["resource_raw"]) else None
        if holder is None:   # dòng không phải tệp → tệp gốc đầu tiên của phiếu
            holder = next((r for r in rows if r["source_resource_type"] == "DocumentReference"
                           and fhir_view.attachments(r["resource_raw"])), None)
            idx = 0 if target is not None else idx
        if holder is None:
            info["file"] = "Phiếu này không có ảnh/PDF gốc lưu kèm."
            return None
        full = await self.client.get_resource(sid, holder["source_resource_id"])   # bản đầy đủ (danh sách là bản nhẹ)
        atts = fhir_view.attachments((full or {}).get("resource_raw") or {})
        if idx >= len(atts):
            info["file"] = f"Không có tệp số {idx}."
            return None
        att = atts[idx]
        src = fhir_view.attachment_source(att)
        data_b64 = att.get("data") if src == "data" else None
        mime = fhir_view.media_type(att) or "application/octet-stream"
        if src and src.startswith("binary:"):
            b = await self.client.get_resource(sid, src[7:])
            braw = (b or {}).get("resource_raw") or {}
            data_b64 = braw.get("data")
            mime = mime if mime != "application/octet-stream" else (braw.get("contentType") or mime).split(";")[0]
        if not data_b64 or data_b64 == STRIPPED:
            info["file"] = "Tệp không lưu kèm trong hồ sơ (chỉ có đường dẫn ngoài)."
            return None
        size = len(data_b64) * 3 // 4
        if size > FILE_MAX_BYTES:
            info["file"] = f"Tệp quá lớn để gửi qua MCP ({size // 1024 // 1024} MB) — mở trên web Health."
            return None
        base64.b64decode(data_b64, validate=False)   # dữ liệu hỏng thì báo lỗi ở đây, không gửi rác cho client
        name = att.get("title") or f"tep-{idx + 1}"
        info["file"] = {"name": name, "type": mime, "size": size,
                        "ref": ref(sid, holder["source_resource_id"]) + f"#{idx}"}
        return {"data": data_b64, "mime": mime, "name": name}


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


INSURANCE_NOTE = ("Hợp đồng, quyền lợi và BHXH lấy từ Ví (home-wallet) qua MCP get_health_insurance_data — chứng từ hợp đồng "
                  "nằm ở Ví, Health không giữ bản gốc. Số tiền khám chữa bệnh tính từ hoá đơn đã nhập; hồ sơ bồi thường có "
                  "`evidence` là mã hoá đơn gốc (mở bằng get_evidence).")


async def claim_source(client, claim: dict, sources: list[dict]) -> str | None:
    """Mã chứng từ (nguồn) của hoá đơn đã mở hồ sơ bồi thường: phiếu cùng người, cùng ngày khám, cùng nơi khám."""
    with ledger.connect() as conn:
        rows = conn.execute(
            "SELECT draft_id FROM document WHERE member_key=? AND doc_date IS ? AND facility IS ? "
            "ORDER BY (kind='hoa_don') DESC, committed_at", (claim.get("member_key"), claim.get("visit_date"),
                                                             claim.get("facility"))).fetchall()
    labels = {s.get("label"): s["id"] for s in sources}
    for r in rows:
        sid = labels.get(f"{IMPORT_PREFIX}{r['draft_id']}.json")
        if sid:
            return ref(sid)
    return None
