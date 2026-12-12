"""MCP server: hồ sơ sức khoẻ gia đình (tra cứu CHỈ ĐỌC; nhập phiếu ghi khi người dùng đồng ý).

Chạy:
  python -m home_health.server                 # stdio (Claude Desktop / Claude Code / Cursor)
  python -m home_health.server --http          # Streamable HTTP, gắn vào MCP_HOST:MCP_PORT (IP Tailscale)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hmac
import json
import logging
import sys
from datetime import date, timedelta
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import BlobResourceContents, CallToolResult, EmbeddedResource, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from . import compact, evidence, homewallet, ledger, nutrition, organs
from .text import fold
from .config import Settings
from .dates import days_between, parse_day
from .errors import USER_ERRORS, ImportFailed, StoreError
from .fmt import dmy, vnd
from .mcp_privacy import PrivacyGuard, sanitize_claim_dict, sanitize_coverage_dict
from .records import HealthRecords, public_member
from .shared_aliases import SharedAliasConfig, SharedAliases
from .store.local import LocalStore
from .vn_import import extract_ai, importer
from .vn_import.schema import ExtractedDocument
from .vn_import.validate import is_blocking
from .web import actions as web_actions
from .web import health_view as web_health_view
from .web import organ_view as web_organ_view
from .web import reminders as web_reminders
from .web import vaccines as web_vaccines
from .web import watch as web_watch

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Hồ sơ sức khoẻ của các thành viên trong gia đình (FHIR R4, kho riêng Home Health). Công cụ tra cứu chỉ ĐỌC; riêng nhóm nhập hồ sơ có bước ghi (commit_import) và phải được người dùng đồng ý.

Cách dùng:
- Gọi list_family_members trước để biết có những ai; tham số `member` nhận id 8 ký tự hoặc một phần tên (không cần dấu).
- Lịch tiêm chủng, lịch tái khám, thuốc sắp hết / liều quá giờ và việc sức khoẻ cần làm của cả nhà (hoặc một người) → get_upcoming_health.
- Câu hỏi chung về một người → get_health_overview. Chỉ số theo thời gian (đường huyết, HbA1c, mỡ máu, huyết áp, cân nặng…) → list_lab_tests rồi get_lab_trend. Hỏi về một cơ quan (gan, thận, tim mạch, phổi…) → get_organ_summary.
- Tra cứu chi tiết theo loại hồ sơ / khoảng ngày / từ khoá → get_records. `member` bỏ trống = cả nhà.
- Dinh dưỡng (sữa, bữa ăn, món thường ăn, món không thích — gia đình khai theo từng thời kỳ) → get_nutrition: kèm
  đánh giá theo quy tắc (lượng sữa, năng lượng, 8 nhóm thực phẩm WHO, nguồn sắt, tốc độ tăng cân). Người dùng kể thực
  đơn và MUỐN lưu → đưa bản tóm tắt cho họ xác nhận rồi mới gọi set_nutrition (mỗi lần lưu là một thời kỳ mới).
- Bảo hiểm: BHYT thanh toán trực tiếp tại viện (chỉ ghi nhận số quỹ đã trả); bảo hiểm tư nhân (công ty có thể đổi mỗi năm) là BỒI
  THƯỜNG SAU qua app. Hồ sơ bồi thường tự mở khi nhập hoá đơn có tiền gia đình trả và người đó có bảo hiểm tư
  nhân CÒN HIỆU LỰC vào ngày khám → list_claims (hạn nộp, giấy còn thiếu, file để nộp), get_cost_summary cho câu hỏi tiền.
  App này KHÔNG ghi bảo hiểm: hợp đồng, thẻ và kết quả bồi thường ghi ở Ví (home-wallet; server MCP private-finance của central-brain, propose_insurance_claim);
  app tự nhập lại từ Ví.
- Câu hỏi quyền lợi / điều khoản (có chi trả không, hạn mức còn lại, thời gian chờ) của bảo hiểm sức khoẻ / nhân thọ
  → get_insurance_terms (kind); bảo hiểm xã hội (thời gian đóng, điều kiện và ước tính lương hưu) → get_social_insurance.

Nhập hồ sơ mới (ảnh/PDF phiếu khám Việt Nam) — LUÔN 2 bước, KHÔNG BAO GIỜ ghi khi người dùng chưa đồng ý:
1. Tự đọc file rồi gọi prepare_import (điền `document` đúng lược đồ, chép NGUYÊN VĂN số như trên giấy, chỗ không
   chắc để null + ghi unreadable_notes) — hoặc gọi extract_document để Gemini đọc thay (nếu server có khoá).
   Chọn `member` có sẵn; người chưa có thì truyền `new_member`.
   Người dùng kể thêm thì điền `situation` (tình huống), `symptoms` (triệu chứng), `doctor_notes` (lời bác sĩ nói)
   theo đúng lời họ; lời dặn ghi trên giấy vào `conclusion`. KHÔNG ghi nhận định của chính bạn vào hồ sơ.
2. Đưa NGUYÊN bản xem trước cho người dùng soát. Chỉ khi họ xác nhận mới gọi commit_import. Có cảnh báo ⛔
   (sai người, ngày lạ, file đã nhập) thì hỏi rõ trước khi dùng force=true.

Nguyên tắc trả lời:
- Chứng từ: mỗi mục lấy từ phiếu có `evidence` (mã phiếu/dòng) và kết quả có `evidence_index` (loại phiếu, ngày, nơi khám, tệp gốc, link web). Khi trả lời LUÔN dẫn chứng từ cho từng con số / kết luận (loại phiếu + ngày + mã); cần nguyên văn hay ảnh gốc → get_evidence(ref). Mục không có `evidence` là số tự tính hoặc gia đình khai: nói rõ là không có chứng từ.
- Chỉ nêu điều có trong dữ liệu, kèm NGÀY của số liệu. Hồ sơ có thể thiếu (chưa nhập hết các lần khám) — nói rõ khi không thấy dữ liệu, đừng suy ra là "không có bệnh".
- Đây là dữ liệu để theo dõi, KHÔNG thay chẩn đoán của bác sĩ. Khi giá trị nằm ngoài ngưỡng tham chiếu hoặc xu hướng xấu đi, gợi ý trao đổi với bác sĩ; không kê thuốc, không đổi liều.
- Không lặp lại thông tin sức khoẻ của người này khi đang trả lời về người khác nếu không được hỏi.
"""

STRICT_INSTRUCTIONS = """\
Hồ sơ sức khoẻ của các thành viên trong gia đình (FHIR R4, kho riêng Home Health) — đang bật CHẾ ĐỘ RIÊNG TƯ (MCP_PRIVACY_MODE=strict).

Quy tắc riêng tư:
- Thành viên có bí danh (bảng chung hoặc cấu hình riêng) hiện bằng bí danh, ai chưa có bí danh hiện đúng tên; mỗi người có id mờ (p1, p2…). KHÔNG có ngày sinh chính xác, số thẻ BHYT / hợp đồng, CCCD, SĐT hay địa chỉ.
- Không hỏi hay yêu cầu người dùng cung cấp họ tên thật, ngày sinh đầy đủ, CCCD hoặc số thẻ bảo hiểm trong khung chat.
- Các công cụ nhập phiếu ảnh/PDF và cập nhật thẻ bảo hiểm / bồi thường bị TẮT trên MCP; hướng dẫn người dùng thực hiện trực tiếp trên giao diện web nội bộ (/nhap-phieu, /boi-thuong).

Cách dùng:
- Gọi list_family_members trước để biết danh sách bí danh và id (p1, p2…); tham số `member` chỉ nhận id mờ hoặc bí danh.
- Lịch tiêm chủng, lịch tái khám, thuốc sắp hết / liều quá giờ và việc sức khoẻ cần làm của cả nhà (hoặc một người) → get_upcoming_health.
- Câu hỏi chung về một người → get_health_overview. Chỉ số theo thời gian (đường huyết, HbA1c, mỡ máu, huyết áp, cân nặng…) → list_lab_tests rồi get_lab_trend. Hỏi về một cơ quan (gan, thận, tim mạch, phổi…) → get_organ_summary.
- Tra cứu chi tiết theo loại hồ sơ / khoảng ngày / từ khoá → get_records. `member` bỏ trống = cả nhà.
- Dinh dưỡng (sữa, bữa ăn, món thường ăn, món không thích) → get_nutrition; lưu thời kỳ mới bằng set_nutrition sau khi người dùng xác nhận.
{insurance_section}
Nguyên tắc trả lời:
- Chứng từ: mỗi mục lấy từ phiếu có `evidence` (mã phiếu/dòng) và kết quả có `evidence_index` (loại phiếu, ngày, nơi khám, tệp gốc, link web). Khi trả lời LUÔN dẫn chứng từ cho từng con số / kết luận (loại phiếu + ngày + mã); cần nguyên văn hay ảnh gốc → get_evidence(ref). Mục không có `evidence` là số tự tính hoặc gia đình khai: nói rõ là không có chứng từ.
- Chỉ nêu điều có trong dữ liệu, kèm NGÀY của số liệu. Hồ sơ có thể thiếu — nói rõ khi không thấy dữ liệu, đừng suy ra là "không có bệnh".
- Đây là dữ liệu để theo dõi, KHÔNG thay chẩn đoán của bác sĩ. Khi giá trị nằm ngoài ngưỡng tham chiếu hoặc xu hướng xấu đi, gợi ý trao đổi với bác sĩ; không kê thuốc, không đổi liều.
- Không lặp lại thông tin sức khoẻ của người này khi đang trả lời về người khác nếu không được hỏi.
"""

STRICT_INSURANCE_LINE = (
    "- Bảo hiểm & chi phí (chỉ đọc, đã ẩn số thẻ / mã hồ sơ / đường dẫn file): "
    "list_insurance, list_claims, get_cost_summary; quyền lợi / điều khoản / hạn mức còn lại (sức khoẻ, nhân thọ) → get_insurance_terms; BHXH → get_social_insurance.\n"
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
# chỉ ghi bản nháp cục bộ, chưa đụng hồ sơ
DRAFT_ONLY = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
# ghi vào hồ sơ
WRITES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


class NewMember(BaseModel):
    name: str = Field(description="Họ tên đầy đủ, có dấu.")
    birth_date: str | None = Field(None, description="YYYY-MM-DD (hoặc YYYY nếu chỉ biết năm).")
    gender: Literal["male", "female", "other"] | None = None


class MilkIn(BaseModel):
    name: str = Field(description="Tên sữa như trên hộp, vd 'HiPP số 3', 'a2 Full Cream'.")
    kind: Literal["sua_me", "cong_thuc", "sua_tuoi", "sua_tuoi_it_beo", "nang_luong_cao", "khac"] = Field(
        description="sua_me | cong_thuc (sữa công thức) | sua_tuoi (nguyên kem) | sua_tuoi_it_beo | nang_luong_cao "
                    "(≈1 kcal/ml, vd PediaSure) | khac (sữa hạt, đậu…)")
    ml_per_feed: int | None = Field(None, description="ml mỗi cữ (sữa mẹ có thể bỏ trống).")
    feeds_per_day: int | None = Field(None, description="Số cữ mỗi ngày.")
    sweetened: bool = Field(False, description="Có đường / có hương vị ngọt.")
    kcal_per_100ml: int | None = Field(None, description="kcal/100 ml ghi trên hộp, nếu biết.")


class UploadedFile(BaseModel):
    name: str = Field(description="Tên file gốc, vd 'phieu-xet-nghiem.jpg'.")
    content_base64: str = Field(description="Nội dung file mã hoá base64 (ảnh JPG/PNG/WEBP/HEIC hoặc PDF, ≤ 15 MB).")

RecordType = Literal[
    "conditions", "medications", "allergies", "immunizations", "encounters",
    "procedures", "observations", "diagnostic_reports", "care_plans", "documents",
]


READ_ONLY_INSTRUCTIONS = """\
Hồ sơ sức khoẻ của các thành viên trong gia đình (FHIR R4, kho riêng Home Health). Kết nối này CHỈ ĐỌC: không có công cụ ghi — người dùng muốn lưu hoặc sửa (dinh dưỡng, nhập phiếu, bảo hiểm, bồi thường) thì hướng dẫn làm trên giao diện web nội bộ.
{privacy_section}
Cách dùng:
- Gọi list_family_members trước để biết có những ai; {member_hint}
- Lịch tiêm chủng, lịch tái khám, thuốc sắp hết / liều quá giờ và việc sức khoẻ cần làm của cả nhà (hoặc một người) → get_upcoming_health.
- Câu hỏi chung về một người → get_health_overview. Chỉ số theo thời gian (đường huyết, HbA1c, mỡ máu, huyết áp, cân nặng…) → list_lab_tests rồi get_lab_trend. Hỏi về một cơ quan (gan, thận, tim mạch, phổi…) → get_organ_summary.
- Tra cứu chi tiết theo loại hồ sơ / khoảng ngày / từ khoá → get_records. `member` bỏ trống = cả nhà.
- Dinh dưỡng (sữa, bữa ăn, món thường ăn, món không thích) → get_nutrition.
{insurance_section}
Nguyên tắc trả lời:
- Chứng từ: mỗi mục lấy từ phiếu có `evidence` (mã phiếu/dòng) và kết quả có `evidence_index` (loại phiếu, ngày, nơi khám, tệp gốc, link web). Khi trả lời LUÔN dẫn chứng từ cho từng con số / kết luận (loại phiếu + ngày + mã); cần nguyên văn hay ảnh gốc → get_evidence(ref). Mục không có `evidence` là số tự tính hoặc gia đình khai: nói rõ là không có chứng từ.
- Chỉ nêu điều có trong dữ liệu, kèm NGÀY của số liệu. Hồ sơ có thể thiếu — nói rõ khi không thấy dữ liệu, đừng suy ra là "không có bệnh".
- Đây là dữ liệu để theo dõi, KHÔNG thay chẩn đoán của bác sĩ. Khi giá trị nằm ngoài ngưỡng tham chiếu hoặc xu hướng xấu đi, gợi ý trao đổi với bác sĩ; không kê thuốc, không đổi liều.
- Không lặp lại thông tin sức khoẻ của người này khi đang trả lời về người khác nếu không được hỏi.
"""

STRICT_PRIVACY_SECTION = (
    "\nQuy tắc riêng tư (MCP_PRIVACY_MODE=strict):\n"
    "- Thành viên có bí danh (bảng chung hoặc cấu hình riêng) hiện bằng bí danh, ai chưa có bí danh hiện đúng tên; mỗi "
    "người có id mờ (p1, p2…). KHÔNG có ngày sinh chính xác, số thẻ BHYT / hợp đồng, CCCD, SĐT hay địa chỉ.\n"
    "- Không hỏi hay yêu cầu người dùng cung cấp họ tên thật, ngày sinh đầy đủ, CCCD hoặc số thẻ bảo hiểm.\n"
)


def _read_only_instructions(settings: Settings) -> str:
    strict = settings.mcp_strict
    show_insurance = not strict or not settings.mcp_privacy_hide_insurance
    return READ_ONLY_INSTRUCTIONS.format(
        privacy_section=STRICT_PRIVACY_SECTION if strict else "",
        member_hint=("tham số `member` chỉ nhận id mờ hoặc bí danh." if strict
                     else "tham số `member` nhận id 8 ký tự hoặc một phần tên (không cần dấu)."),
        insurance_section=("- Bảo hiểm & chi phí (chỉ đọc): list_insurance, list_claims, get_cost_summary; quyền lợi / điều khoản / hạn mức "
                           "còn lại (sức khoẻ, nhân thọ) → get_insurance_terms; BHXH → get_social_insurance.\n"
                           if show_insurance else ""),
    )


TERMS_FULL_MAX = 40   # quá số này thì get_insurance_terms trả mỗi quyền lợi một dòng (vừa giới hạn kết quả MCP)


def _is_birthday(day: str | None, birth: str | None) -> bool:
    """`day` rơi vào sinh nhật (hoặc ngày liền trước) của người sinh ngày `birth`."""
    d = parse_day(day)
    return bool(d and birth and len(birth) >= 10 and birth[5:10] in {d.isoformat()[5:], (d + timedelta(days=1)).isoformat()[5:]})


def _benefit_full(b: dict, contract: dict) -> dict:
    """Chi tiết một quyền lợi, bỏ trường lặp lại nhãn hoặc không mang thêm thông tin."""
    drop = {"category", "limit_type", "pool_of"}
    drop |= {"status", "status_label"} if b["status"] == "active" else {"status"}
    if b.get("insured") == contract.get("insured"):
        drop.add("insured")
    if b.get("benefit_end") == contract.get("end"):
        drop.add("benefit_end")
    if not (b.get("used_this_policy_year") or {}).get("claims"):
        drop.add("used_this_policy_year")
    if not b.get("headline"):
        drop.add("headline")
    return {k: v for k, v in b.items() if k not in drop}


def _benefit_line(b: dict, contract: dict) -> str:
    """'Tên · số tiền (loại giới hạn) · còn … · trạng thái' — một dòng cho danh sách dài."""
    parts = [b["name"]]
    if b.get("insured") != contract.get("insured"):
        parts.append(f"cho {b.get('insured')}")
    if b.get("amount") is not None:
        label = f" ({b['limit_label']})" if b.get("limit_label") else ""
        parts.append(f"{vnd(b.get('amount_now', b['amount']))}{label}")
    if b.get("available") is not None and b["available"] != b.get("amount"):
        parts.append(f"còn {vnd(b['available'])}")
    if b.get("available_days") is not None:
        parts.append(f"còn {b['available_days']} ngày")
    if b["status"] != "active":
        parts.append(b["status_label"] + (f" đến {b['waiting_until']}" if b["status"] == "waiting" else ""))
    return " · ".join(parts)


_SHARED_ALIASES: dict[SharedAliasConfig, SharedAliases] = {}


def shared_aliases_for(cfg: SharedAliasConfig | None) -> SharedAliases | None:
    """Một bộ đọc bảng bí danh chung cho mỗi cấu hình (server đầy đủ và server chỉ đọc dùng chung bản sao)."""
    if cfg is None:
        return None
    if cfg not in _SHARED_ALIASES:
        _SHARED_ALIASES[cfg] = SharedAliases(cfg)
    return _SHARED_ALIASES[cfg]


def build_server(settings: Settings, *, read_only: bool = False) -> MCPServer:
    """read_only=True: chỉ đăng ký tool có readOnlyHint (dùng cho MCP_READ_TOKEN và `--read-only`)."""
    client = LocalStore(settings.mcp_owner)
    records = HealthRecords(client)
    proof = evidence.Evidence(client, settings.web_url)
    strict = settings.mcp_strict
    shared = shared_aliases_for(settings.shared_aliases) if strict else None
    instructions = (
        STRICT_INSTRUCTIONS.format(insurance_section="" if settings.mcp_privacy_hide_insurance else STRICT_INSURANCE_LINE)
        if strict else INSTRUCTIONS
    )
    if read_only:
        instructions = _read_only_instructions(settings)
    mcp = MCPServer(name="family-health", title="Hồ sơ sức khoẻ gia đình", instructions=instructions, version="0.1.0")

    def tool(*, annotations: ToolAnnotations):
        """@mcp.tool, nhưng ở chế độ chỉ đọc thì BỎ QUA tool không có readOnlyHint (không đăng ký = không gọi được)."""
        if read_only and not (annotations is READ_ONLY or getattr(annotations, "read_only_hint", False) is True):
            return lambda fn: fn
        return mcp.tool(annotations=annotations)

    def _known_secrets() -> list[str]:
        if not settings.mcp_owner:
            return []
        try:
            with ledger.connect() as conn:
                prefix = f"{settings.mcp_owner}|%"
                cards = [r[0] for r in conn.execute(
                    "SELECT DISTINCT card_number FROM coverage WHERE member_key LIKE ? AND card_number IS NOT NULL AND card_number != ''",
                    (prefix,))]
                claims = [r[0] for r in conn.execute(
                    "SELECT DISTINCT claim_number FROM claim WHERE member_key LIKE ? AND claim_number IS NOT NULL AND claim_number != ''",
                    (prefix,))]
                return cards + claims
        except Exception:
            return []

    async def _guard() -> tuple[list[dict], PrivacyGuard]:
        members = await records.members()
        mkeys = {m["id"]: records.ledger_key(m) for m in members}
        # Bảng bí danh chung (comm-radar) đứng trước MCP_MEMBER_ALIASES; trùng tên thì bảng chung thắng.
        shared_map = await asyncio.to_thread(shared.get) if shared is not None else None
        return members, PrivacyGuard(
            members,
            custom_aliases=settings.mcp_member_aliases,
            shared_aliases=shared_map,
            known_secrets=_known_secrets(),
            member_keys=mkeys,
            hide_facility=settings.mcp_privacy_hide_facility,
        )

    async def guarded(fn):
        g: PrivacyGuard | None = None
        try:
            if strict:
                members, g = await _guard()
                return g.scrub(await fn(members, g))
            return await fn(None, None)
        except USER_ERRORS as exc:
            return {"error": g.scrub_text(str(exc)) if g is not None else str(exc)}

    async def _resolve(member_ref: str, members: list[dict] | None, g: PrivacyGuard | None) -> dict:
        if g is not None and members is not None:
            return g.resolve_member(members, member_ref)
        return await records.member(member_ref)

    @tool(annotations=READ_ONLY)
    async def list_family_members() -> dict:
        """Danh sách thành viên gia đình có hồ sơ (chế độ riêng tư trả bí danh, id mờ, giới tính, tuổi — không họ tên/ngày sinh)."""
        async def run(members, g):
            if g is not None and members is not None:
                ordered = sorted(members, key=lambda m: (m.get("birth_date") or "", m["id"]))
                return {"members": [g.public_member(m) for m in ordered]}
            return {"members": [public_member(m) for m in await records.members()]}
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def get_health_overview(member: str) -> dict:
        """Tổng quan sức khoẻ một người: bệnh đang có (active_conditions — tình trạng active/tái phát, chưa khỏi),
        chẩn đoán của các lần khám gần đây (recent_visit_diagnoses — phiếu không ghi tình trạng), thuốc còn dùng, dị ứng,
        chỉ số sinh tồn và xét nghiệm MỚI NHẤT của từng loại, các lần khám gần đây, tiêm chủng.

        Args:
            member: id thành viên hoặc tên / bí danh (xem list_family_members).
        """
        async def run(members, g):
            m = await _resolve(member, members, g)
            return await proof.attach(await records.overview(m["id"], cite=True))
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def get_upcoming_health(days: int = 30, member: str | None = None) -> dict:
        """Lịch tiêm chủng (từ phiếu tiêm & ghi chú hẹn mũi kế tiếp), lịch tái khám, thuốc sắp hết / liều quá giờ
        và các việc sức khoẻ cần làm của cả nhà (hoặc một thành viên) trong `days` ngày tới (kèm mục quá hạn).
        Dùng cho bản tin sáng / nhắc việc sức khoẻ.

        Args:
            days: số ngày nhìn tới (mặc định 30, tối đa 365).
            member: id/tên (hoặc bí danh); bỏ trống = cả nhà.
        """
        async def run(members, g):
            horizon = max(1, min(int(days), 365))
            today = date.today()
            if g is not None and members is not None:
                targets = members if g.is_all(member) else [g.resolve_member(members, member)]
            else:
                targets = await records._targets(member)

            skipped_map: dict[str, set[str]] = {}
            doses = None
            if settings.mcp_owner:
                try:
                    with ledger.connect() as conn:
                        skipped_map = web_actions.skipped(conn, settings.mcp_owner)
                        doses = web_reminders.doses_for_day(
                            conn, settings.mcp_owner, today.isoformat(), today=today.isoformat()
                        )
                except Exception:
                    pass

            views = await asyncio.gather(*[
                web_health_view.member_view(
                    records, m, encounters_limit=5, today_d=today, skipped=skipped_map.get(m["id"], frozenset())
                )
                for m in targets
            ])

            vaccines_out: list[dict] = []
            appts_out: list[dict] = []
            actions_out: list[dict] = []

            for v in views:
                m = v["member"]
                w = web_watch.member_status(v, doses, today)
                skipped = v.get("skipped") or frozenset()

                slips = [a for a in (v.get("missed") or []) + (v.get("appointments") or []) if a.get("vaccine") is not None]
                slip_dates = {a["date"] for a in slips}
                for a in slips:
                    d = days_between(today, a["date"])
                    if d is None or d > horizon or d < -web_actions.VACCINE_LATE:
                        continue
                    item = {
                        "member": m["name"],
                        "member_id": m["id"],
                        "name": a["vaccine"] or "Mũi đã hẹn",
                        "date": a["date"],
                        "days": d,
                        "status": "overdue" if d < 0 else ("today" if d == 0 else "upcoming"),
                    }
                    if a.get("facility"):
                        item["facility"] = a["facility"]
                    if a.get("from"):
                        item["note"] = f"Hẹn từ phiếu tiêm {dmy(a['from'])}"
                    evidence.cite_ids(item, a.get("sid"), a.get("rid"))
                    vaccines_out.append(item)

                for x in v.get("vaccines_due") or []:
                    if x["date"] in slip_dates or f"tiem:{x['name']}:{x['date']}" in skipped:
                        continue
                    d = days_between(today, x["date"])
                    if d is None or d > horizon or d < -web_actions.VACCINE_LATE:
                        continue
                    item = {
                        "member": m["name"],
                        "member_id": m["id"],
                        "name": x["name"],
                        "date": x["date"],
                        "days": d,
                        "status": "overdue" if d < 0 else ("today" if d == 0 else "upcoming"),
                    }
                    if x.get("last"):
                        item["note"] = f"Mũi trước {dmy(x['last'])}"
                    item["basis"] = "Tính theo lịch tiêm chuẩn từ các mũi đã ghi (không có phiếu hẹn)"
                    vaccines_out.append(item)
                    slip_dates.add(x["date"])

                # Dự phòng: phiếu tiêm chủng chỉ ghi hẹn trong reason/conclusion (chưa có Appointment/note trên Immunization)
                enc_rows, imm_rows = await asyncio.gather(
                    records.rows(m, "Encounter"), records.rows(m, "Immunization")
                )
                doses_given = web_vaccines.given(imm_rows, None)
                for r in enc_rows:
                    enc = compact.encounter(r)
                    if not web_vaccines.SLIP_RE.search(compact.fold(enc.get("type"))):
                        continue
                    for text in (enc.get("conclusion"), enc.get("reason")):
                        for hit in web_vaccines.APPT_TEXT_RE.finditer(text or ""):
                            due_day = web_vaccines._iso(hit.group(2))
                            if not due_day or due_day in slip_dates:
                                continue
                            vac_name = hit.group(1).strip(" ,;.") or "Mũi đã hẹn"
                            if (
                                web_health_view.visit_skip_key(due_day, enc.get("facility")) in skipped
                                or f"tiem:{vac_name}:{due_day}" in skipped
                            ):
                                continue
                            d = days_between(today, due_day)
                            if d is None or d > horizon or d < -web_actions.VACCINE_LATE:
                                continue
                            ser = set(web_vaccines.series_of(vac_name))
                            enc_day = enc.get("date")
                            if enc_day and any(
                                dg.get("date") and dg["date"] > enc_day and (set(dg["series"]) & ser if ser else True)
                                for dg in doses_given
                            ):
                                continue
                            slip_dates.add(due_day)
                            item = {
                                "member": m["name"],
                                "member_id": m["id"],
                                "name": vac_name,
                                "date": due_day,
                                "days": d,
                                "status": "overdue" if d < 0 else ("today" if d == 0 else "upcoming"),
                            }
                            if enc.get("facility"):
                                item["facility"] = enc["facility"]
                            if enc_day:
                                item["note"] = f"Hẹn từ phiếu tiêm {dmy(enc_day)}"
                            evidence.cite_row(item, r)
                            vaccines_out.append(item)
                            lv = "urgent" if d <= 1 else ("soon" if d <= 14 else "later")
                            actions_out.append({
                                "level": lv,
                                "level_label": web_actions.LEVELS[lv][0],
                                "member": m["name"],
                                "member_id": m["id"],
                                "title": f"Quá hẹn tiêm {vac_name}" if d < 0 else f"Tiêm {vac_name}: {dmy(due_day)}",
                                "late": d < 0,
                                **({"detail": item["note"]} if item.get("note") else {}),
                                "due": due_day,
                                "days": d,
                                "badge": web_actions.when(d),
                            })

                for a in (v.get("missed") or []) + (v.get("appointments") or []):
                    if a.get("vaccine") is not None:
                        continue
                    d = a.get("days") if a.get("days") is not None else days_between(today, a["date"])
                    if d is None or d > horizon:
                        continue
                    item = {
                        "member": m["name"],
                        "member_id": m["id"],
                        "what": a.get("what") or "Tái khám",
                        "date": a["date"],
                        "days": d,
                        "status": "overdue" if d < 0 else ("today" if d == 0 else "upcoming"),
                    }
                    if a.get("facility"):
                        item["facility"] = a["facility"]
                    if a.get("for"):
                        item["for"] = a["for"]
                    evidence.cite_ids(item, a.get("sid"), a.get("rid"))
                    appts_out.append(item)

                for a in web_actions.member_actions(v, w, doses, today, covered=None):
                    due = a.get("due")
                    if due:
                        d_due = days_between(today, due)
                        if d_due is not None and d_due > horizon:
                            continue
                    act = {
                        "level": a["level"],
                        "level_label": a["level_label"],
                        "member": m["name"],
                        "member_id": m["id"],
                        "title": a["title"],
                        "late": bool(a.get("late")),
                    }
                    if a.get("detail"):
                        act["detail"] = a["detail"]
                    if due:
                        act["due"] = due
                    if a.get("days") is not None:
                        act["days"] = a["days"]
                    if a.get("badge"):
                        act["badge"] = a["badge"]
                    actions_out.append(act)

            vaccines_out.sort(key=lambda x: (x["date"], x["member"]))
            appts_out.sort(key=lambda x: (x["date"], x["member"]))
            actions_out.sort(key=lambda a: (web_actions.LEVELS[a["level"]][1], a.get("due") or "9999", a["member"]))
            return await proof.attach({
                "as_of": today.isoformat(),
                "days_ahead": horizon,
                "vaccines": vaccines_out,
                "appointments": appts_out,
                "actions": actions_out,
                "counts": {
                    "vaccines": len(vaccines_out),
                    "appointments": len(appts_out),
                    "actions": len(actions_out),
                    "urgent": sum(1 for a in actions_out if a["level"] == "urgent"),
                    "soon": sum(1 for a in actions_out if a["level"] == "soon"),
                },
                "actions_basis": "Việc cần làm (`actions`) tính từ lịch hẹn, thuốc, mũi tiêm ở trên và nhắc uống thuốc; "
                                 "chứng từ nằm ở mục gốc tương ứng.",
            })
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def get_records(
        record_type: RecordType,
        member: str | None = None,
        since: str | None = None,
        until: str | None = None,
        keyword: str | None = None,
        limit: int = 50,
    ) -> dict:
        """Tra hồ sơ theo loại, mới nhất trước.

        Args:
            record_type: conditions (bệnh/chẩn đoán), medications (đơn thuốc; status tính tới hôm nay, course_end = ngày
                uống cuối nếu đơn ghi số ngày), allergies (dị ứng),
                immunizations (tiêm chủng), encounters (lần khám/nhập viện, kèm situation, symptoms, doctor_notes,
                conclusion nếu có), procedures (thủ thuật),
                observations (xét nghiệm + chỉ số sinh tồn), diagnostic_reports (phiếu kết quả),
                care_plans (kế hoạch điều trị), documents (tài liệu đính kèm).
            member: id/tên (hoặc bí danh); bỏ trống = cả nhà.
            since: từ ngày (YYYY-MM-DD), tính cả ngày đó.
            until: đến ngày (YYYY-MM-DD), tính cả ngày đó.
            keyword: lọc theo từ khoá trong tên/ghi chú, không phân biệt dấu (vd "tieu duong", "glucose").
            limit: số mục tối đa mỗi người (mặc định 50, tối đa 200).
        """
        async def run(members, g):
            target = member
            if g is not None and members is not None:
                target = None if g.is_all(member) else g.resolve_member(members, member)["id"]
            return await proof.attach(
                await records.records(record_type, target, since, until, keyword, max(1, min(limit, 200)), cite=True))
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def list_lab_tests(member: str) -> dict:
        """Các loại xét nghiệm / chỉ số đã đo của một người: tên, khoá chỉ số chuẩn (`key`), mã (LOINC nếu có),
        số lần đo, ngày và giá trị gần nhất. Cùng một xét nghiệm ghi khác tên ở các nơi khám đã được gom về một dòng
        (`names_on_reports` liệt kê các tên gốc). Dùng để chọn đúng khoá/tên trước khi gọi get_lab_trend.

        Args:
            member: id thành viên hoặc tên / bí danh.
        """
        async def run(members, g):
            m = await _resolve(member, members, g)
            return await proof.attach(await records.lab_tests(m["id"], cite=True))
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def get_lab_trend(member: str, test: str, since: str | None = None) -> dict:
        """Chuỗi giá trị theo thời gian (cũ → mới) của một xét nghiệm / chỉ số, kèm ngưỡng tham chiếu.
        Các lần đo cùng chỉ số ở nơi khác (tên khác, đơn vị khác) nằm chung một chuỗi; giá trị đã đổi về đơn vị
        của lần đo mới nhất, điểm nào bị đổi có thêm `original` (giá trị ghi trên phiếu). `about` (nếu có):
        giải thích ngắn chỉ số đo gì, dùng để làm gì — thông tin chung, ngưỡng trên phiếu vẫn được ưu tiên.

        Args:
            member: id thành viên hoặc tên / bí danh.
            test: khoá chỉ số chuẩn (vd "hbv-dna", "glucose" — xem list_lab_tests), mã LOINC (vd "4548-4")
                hoặc một phần tên (vd "glucose", "cholesterol", "huyet ap").
            since: chỉ lấy từ ngày này (YYYY-MM-DD).
        """
        async def run(members, g):
            m = await _resolve(member, members, g)
            return await proof.attach(await records.lab_trend(m["id"], test, since, cite=True))
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def get_organ_summary(member: str, organ: str) -> dict:
        """Mọi thứ về MỘT cơ quan của một người, trên một chỗ — dùng khi bác sĩ / chủ hỏi "gan thế nào", "thận ra sao":
        bệnh và chẩn đoán liên quan, chỉ số chính (lần gần nhất + 6 lần đo gần nhất), chỉ số đọc kèm, phiếu kết quả /
        thủ thuật (siêu âm, X-quang, nội soi…, kèm kết luận), thuốc đã kê cho các bệnh đó. Mỗi mục có `evidence`.
        Phân loại theo mã ICD-10, mã xét nghiệm và tên trên phiếu (bảng cố định, không phải chẩn đoán).

        Args:
            member: id thành viên hoặc tên / bí danh.
            organ: khoá hoặc tên cơ quan: gan, than, tim-mach, chuyen-hoa, tuyen-giap, phoi, mau, tieu-hoa,
                xuong-khop, sinh-san, nhiem-trung, than-kinh (vd "gan", "thận", "tim mạch").
        """
        async def run(members, g):
            o = organs.find(organ)
            if o is None:
                return {"error": f"Không rõ cơ quan '{organ}'.",
                        "organs": [{"key": x.key, "label": x.label} for x in organs.ORGANS]}
            m = await _resolve(member, members, g)
            with ledger.connect() as conn:
                extra = organs.approved(conn, client.owner) if client.owner else {}
            data = await web_organ_view.collect(records, m, extra)
            p = web_organ_view.page(data, o.key)

            def lab(gr, points=6):
                last = gr["last"]
                out = evidence.cite_ids({"name": gr["name"], "key": gr["key"], "value": last["value"],
                                         "date": last["date"], "flag": bool(last["flag"]), "ref": gr["ref"],
                                         "count": len(gr["points"])}, last.get("sid"), last.get("rid"))
                if points and len(gr["points"]) > 1:
                    out["points"] = [evidence.cite_ids({"date": pt["date"], "value": pt["value"],
                                                        "flag": bool(pt["flag"])}, pt.get("sid"), pt.get("rid"))
                                     for pt in gr["points"][-points:]]
                return out
            result = {
                "organ": {"key": o.key, "label": o.label, "usually_checked": o.hint},
                "conditions": [evidence.cite_ids({"name": x["name"], "code": x["code"], "active": x["active"],
                                                  "status": x["status_label"] or None, "first": x["first"],
                                                  "last": x["last"]},
                                                 x["records"][0]["sid"], x["records"][0]["rid"])
                               for x in p["problems"]],
                "labs": [lab(gr) for gr in p["main"]],
                "related_labs": [lab(gr, points=0) for gr in p["related"]],
                "reports": [evidence.cite_ids({"name": r["name"], "kind": r["kind"], "date": r["date"],
                                               "conclusion": (r["detail"] or "")[:400] or None}, r["sid"], r["rid"])
                            for r in p["reports"]],
                "medications": p["meds"],
                "note": "Sắp xếp theo cơ quan để tra cứu, không phải chẩn đoán. Danh sách rỗng = chưa có dữ liệu.",
            }
            return await proof.attach(result)
        return await guarded(run)

    @tool(annotations=READ_ONLY)
    async def get_evidence(ref: str, include_file: bool = False) -> CallToolResult:
        """Mở CHỨNG TỪ của một câu trả lời: mã `evidence` (vd "a1b2c3d4/e5f6a7b8") ở mỗi mục của các tool khác.
        Trả: phiếu gốc (loại, ngày, nơi khám, tệp ảnh/PDF, link web Health), NGUYÊN VĂN các trường đã chép từ phiếu
        cho dòng đó (`record.as_recorded`), và toàn bộ nội dung đã chép của phiếu (`document_content`).
        Dùng để dẫn chứng / kiểm lại một con số. Ảnh/PDF gốc chỉ gửi khi include_file=true VÀ server cho phép
        (chế độ riêng tư mặc định KHÔNG gửi ảnh — trả link web để người dùng tự mở).

        Args:
            ref: mã chứng từ: "<phiếu>" hoặc "<phiếu>/<dòng>", thêm "#<số>" để chọn tệp thứ mấy của phiếu.
            include_file: true = gửi kèm ảnh/PDF gốc (nếu được phép); mặc định chỉ trả chữ + link.
        """
        file_ok = evidence.file_allowed(settings)
        got: dict = {}

        async def run(_members, _g):
            info, f = await proof.open(ref, include_file=include_file, file_allowed=file_ok)
            got["file"] = f
            return info

        info = await guarded(run)
        content: list = [TextContent(type="text", text=json.dumps(info, ensure_ascii=False))]
        f = got.get("file")
        if f and "error" not in info:
            if f["mime"].startswith("image/"):
                content.append(ImageContent(type="image", data=f["data"], mime_type=f["mime"]))
            else:
                content.append(EmbeddedResource(type="resource", resource=BlobResourceContents(
                    uri=f"health-evidence://{info.get('file', {}).get('ref', 'tep')}", mime_type=f["mime"], blob=f["data"])))
        return CallToolResult(content=content, structured_content=info, is_error="error" in info)

    @tool(annotations=READ_ONLY)
    async def get_nutrition(member: str) -> dict:
        """Dinh dưỡng một người do gia đình khai: thực đơn hiện tại (sữa, số bữa, món thường ăn theo nhóm, món không
        thích), các thời kỳ trước, và đánh giá theo quy tắc chung (WHO/IOM) cùng đường cân nặng trong hồ sơ: lượng sữa,
        năng lượng từ sữa so với nhu cầu ước tính, 8 nhóm thực phẩm, nguồn sắt, tốc độ tăng cân, z-score trên phiếu.
        Đánh giá là để theo dõi, không phải chẩn đoán.

        Args:
            member: id thành viên hoặc tên / bí danh.
        """
        async def run(members, g):
            m = await _resolve(member, members, g)
            with ledger.connect() as conn:
                hist = nutrition.history(conn, await owner(), m["id"])
            obs = [compact.observation(r) for r in await records.rows(m, "Observation")]
            latest = hist[0] if hist else None
            a = nutrition.assess(latest["data"] if latest else None, m, obs)
            return {"member": m["name"], "member_id": m["id"], "age_months": a["age_m"],
                    "current": {"since": latest["since"], **latest["data"]} if latest else None,
                    "assessment": {"milk_ml_per_day": a["milk_ml"], "milk_kcal_per_day": a["milk_kcal"],
                                   "energy_need_kcal_estimate": a["need"], "milk_share_percent": a["share"],
                                   "who_food_groups": {label: ok for label, ok in a["who_groups"]},
                                   "who_food_group_score": a["who_score"], "weight": a["growth"], "zscores": a["zscores"],
                                   "notes": a["notes"]},
                    "previous": [{"since": h["since"], "summary": nutrition.summary(h["data"])} for h in hist[1:]],
                    "note": None if latest else "Chưa khai thực đơn — trang Dinh dưỡng của người này trên web, hoặc set_nutrition.",
                    "evidence_note": ("Không có chứng từ y tế: thực đơn do gia đình tự khai"
                                      + (f" (bản áp dụng từ {latest['since']})" if latest else "")
                                      + "; phần đánh giá do Health tự tính theo quy tắc WHO/IOM, không phải chẩn đoán.")}
        return await guarded(run)

    @tool(annotations=WRITES)
    async def set_nutrition(member: str, milks: list[MilkIn] | None = None, main_meals: int | None = None,
                            snacks: int | None = None, added_fat: Literal["co", "khong", ""] = "",
                            foods: dict[str, str] | None = None, dislikes: str = "", note: str = "",
                            since: str | None = None) -> dict:
        """GHI một thời kỳ dinh dưỡng mới (không sửa bản cũ). CHỈ gọi khi người dùng muốn lưu và đã xác nhận nội dung.
        Ghi đúng lời người dùng kể, không tự thêm món.

        Args:
            member: id thành viên hoặc tên / bí danh.
            milks: các loại sữa đang uống (tối đa 4).
            main_meals / snacks: số bữa chính / bữa phụ mỗi ngày.
            added_fat: "co" | "khong" | "" (không rõ) — có thêm dầu / mỡ / bơ vào món không.
            foods: món thường ăn theo nhóm, giá trị là chuỗi cách nhau dấu phẩy. Khoá: tinh_bot, thit_do, gia_cam, ca,
                hai_san (tôm, cua, sò, hến…), noi_tang, trung, dau_hat, sua_che_pham (sữa chua, phô mai), rau_cu,
                trai_cay, chat_beo.
            dislikes: món không thích / không chịu ăn.
            note: ghi chú của gia đình.
            since: áp dụng từ ngày (YYYY-MM-DD), mặc định hôm nay.
        """
        async def run(members, g):
            m = await _resolve(member, members, g)
            bad = set(foods or {}) - set(nutrition.GROUPS)
            if bad:
                raise ValueError(f"Nhóm thực phẩm không có: {', '.join(sorted(bad))}. Dùng: {', '.join(nutrition.GROUPS)}")
            if len(milks or []) > nutrition.MILK_ROWS:
                raise ValueError(f"Tối đa {nutrition.MILK_ROWS} loại sữa.")
            form = {"since": since or "", "main_meals": main_meals, "snacks": snacks, "added_fat": added_fat,
                    "dislikes": dislikes, "note": note, **{f"food_{k}": v for k, v in (foods or {}).items()}}
            for i, x in enumerate(milks or []):
                form.update({f"milk_name_{i}": x.name, f"milk_kind_{i}": x.kind, f"milk_ml_{i}": x.ml_per_feed,
                             f"milk_times_{i}": x.feeds_per_day, f"milk_sweet_{i}": "1" if x.sweetened else "",
                             f"milk_kcal_{i}": x.kcal_per_100ml})
            day, data = nutrition.from_form(form)
            with ledger.connect() as conn:
                pid = nutrition.save(conn, await owner(), m["id"], day, data)
            return {"saved": True, "id": pid, "member": m["name"], "member_id": m["id"],
                    "since": day, "summary": nutrition.summary(data)}
        return await guarded(run)

    # Tài khoản của MCP (MCP_OWNER): hồ sơ, sổ bảo hiểm, bản nháp chỉ thấy/ghi trong phạm vi tài khoản này.
    async def owner() -> str:
        if not settings.mcp_owner:
            raise StoreError("MCP chưa gắn tài khoản: đặt MCP_OWNER=<tên đăng nhập> trong mcp/.env")
        u = await client.me()
        if u.get("locked"):
            raise StoreError(f"Tài khoản MCP '{u['username']}' đang bị khoá.")
        if u.get("vault"):
            raise StoreError(f"Tài khoản chỉ xem '{u['username']}' không dùng được làm MCP_OWNER.")
        return u["username"]

    # ------------------------------------------------------------------ nhập hồ sơ VN (chỉ bật khi MCP_PRIVACY_MODE=off)
    if not strict:
        async def _draft_reply(doc, member_ref, new_member, files, mode, meta=None):
            member = await importer.resolve_target_member(records, member_ref, new_member)
            draft = importer.create_draft(doc, member, files, mode=mode, meta=meta, owner=await owner())
            return {"draft_id": draft["id"], "preview_markdown": importer.preview(draft),
                    "blocking_warnings": [w["message"] for w in draft["warnings"] if is_blocking(w)],
                    "next": "Cho người dùng xem preview_markdown. Chỉ gọi commit_import khi họ đồng ý."}

        @tool(annotations=DRAFT_ONLY)
        async def prepare_import(document: ExtractedDocument, member: str | None = None,
                                 new_member: NewMember | None = None, source_files: list[str] | None = None,
                                 upload_files: list[UploadedFile] | None = None) -> dict:
            """MODE MCP: tạo BẢN NHÁP từ dữ liệu bạn đã tự đọc trên phiếu (chưa ghi gì vào hồ sơ).

            Args:
                document: nội dung phiếu theo lược đồ — chép nguyên văn số liệu, đủ mọi dòng xét nghiệm.
                member: thành viên có sẵn (id hoặc một phần tên, xem list_family_members).
                new_member: người chưa có hồ sơ: {name, birth_date YYYY-MM-DD, gender male|female}.
                source_files: đường dẫn file gốc TRÊN MÁY CHẠY SERVER để đính kèm (tuỳ chọn).
                upload_files: file gốc gửi kèm từ máy KHÁC (ảnh/PDF, base64, tối đa 12 file) — server lưu lại để đính kèm.
            """
            async def run(_members, _g):
                sent = []
                for f in upload_files or []:
                    if len(f.content_base64) > importer.MAX_FILE_BYTES * 4 // 3 + 4:   # chặn trước khi giải mã vào RAM
                        raise ImportFailed(f"File quá lớn (>{importer.MAX_FILE_BYTES // 1024 // 1024} MB): {f.name}")
                    try:
                        sent.append((f.name, base64.b64decode(f.content_base64, validate=True)))
                    except (binascii.Error, ValueError) as exc:
                        raise ImportFailed(f"Nội dung base64 của {f.name} không hợp lệ.") from exc
                paths = importer.check_files(source_files, external=True) + importer.save_uploads(sent)
                return await _draft_reply(document, member, new_member.model_dump() if new_member else None, paths, "mcp")
            return await guarded(run)

        @tool(annotations=DRAFT_ONLY)
        async def extract_document(files: list[str], member: str | None = None, new_member: NewMember | None = None) -> dict:
            """MODE API qua MCP: server gửi file cho AI đọc (OpenRouter hoặc Gemini, theo khoá trong .env của server)
            rồi tạo BẢN NHÁP.
            Dùng khi bạn không tự đọc được file (ảnh mờ, PDF scan nhiều trang). File phải nằm trên máy chạy server.

            Args:
                files: đường dẫn các trang của CÙNG một lần khám (PDF/JPG/PNG/WEBP/HEIC).
                member: thành viên có sẵn (id hoặc một phần tên).
                new_member: người chưa có hồ sơ: {name, birth_date, gender}.
            """
            async def run(_members, _g):
                paths = importer.check_files(files, external=True)
                doc, meta = await asyncio.to_thread(extract_ai.extract, paths)
                return await _draft_reply(doc, member, new_member.model_dump() if new_member else None, paths, "api", meta)
            return await guarded(run)

        @tool(annotations=WRITES)
        async def commit_import(draft_id: str, force: bool = False, attach_files: bool = True) -> dict:
            """GHI bản nháp vào hồ sơ (tạo một nguồn hồ sơ mới). CHỈ gọi sau khi người dùng đã xem bản xem
            trước và đồng ý. force=true chỉ khi người dùng xác nhận rõ các cảnh báo ⛔ là chấp nhận được.

            Args:
                draft_id: id từ prepare_import / extract_document.
                force: bỏ qua cảnh báo nghiêm trọng (sai người, ngày lạ, file đã nhập).
                attach_files: đính kèm file gốc để xem lại trên web (mục Tài liệu).
            """
            async def run(_members, _g):
                return await importer.commit(client, draft_id, force=force, attach_files=attach_files, owner=await owner())
            return await guarded(run)

        @tool(annotations=READ_ONLY)
        async def list_import_drafts() -> dict:
            """Các bản nháp nhập hồ sơ chưa ghi."""
            async def run(_members, _g):
                return {"drafts": importer.list_drafts(await owner())}
            return await guarded(run)

        @tool(annotations=DRAFT_ONLY)
        async def discard_import(draft_id: str) -> dict:
            """Bỏ một bản nháp (không ảnh hưởng hồ sơ đã ghi)."""
            async def run(_members, _g):
                importer.discard_draft(draft_id, await owner())
                return {"discarded": draft_id}
            return await guarded(run)

    # ------------------------------------------------------------------ bảo hiểm & bồi thường
    async def _member_identity(member: str, members: list[dict] | None, g: PrivacyGuard | None) -> tuple[dict, str]:
        await owner()   # MCP chưa gắn tài khoản → báo rõ trước khi tra
        m = await _resolve(member, members, g)
        return m, records.ledger_key(m)

    # Bảo hiểm chỉ ghi ở Ví (quyết định 3): hai tool ghi sổ bảo hiểm riêng của app chỉ đăng ký khi đặt
    # MCP_ALLOW_INSURANCE_WRITE=1 (tạm, cho việc chuyển dần); đọc (list_insurance, list_claims) giữ nguyên.
    if not strict and settings.mcp_allow_insurance_write:
        @tool(annotations=WRITES)
        async def set_insurance(member: str, kind: Literal["bhyt", "tu_nhan"], insurer: str,
                                card_number: str | None = None, benefit_percent: int | None = None,
                                primary_facility: str | None = None, annual_limit_vnd: int | None = None,
                                claim_deadline_days: int | None = None, valid_from: str | None = None,
                                valid_to: str | None = None, note: str | None = None) -> dict:
            """Khai báo / cập nhật thẻ bảo hiểm của một thành viên (ghi vào sổ bảo hiểm, không vào hồ sơ y khoa).

            Args:
                member: id hoặc một phần tên thành viên.
                kind: 'bhyt' (bảo hiểm y tế — thanh toán trực tiếp tại viện) hoặc 'tu_nhan' (bồi thường sau).
                insurer: 'BHYT' hoặc tên công ty bảo hiểm của KỲ hợp đồng này (công ty có thể đổi mỗi năm).
                card_number: số thẻ BHYT / số hợp đồng / số thẻ bảo hiểm.
                benefit_percent: mức hưởng BHYT (80, 95, 100).
                primary_facility: nơi đăng ký khám chữa bệnh ban đầu (BHYT).
                annual_limit_vnd: hạn mức chi trả mỗi năm (bảo hiểm tư nhân), đơn vị đồng.
                claim_deadline_days: số ngày tối đa từ ngày khám đến khi nộp hồ sơ bồi thường.
                valid_from: ngày hiệu lực YYYY-MM-DD. valid_to: ngày hết hạn YYYY-MM-DD. Mỗi kỳ (năm) hợp đồng là một
                    bản ghi riêng — gia hạn hay đổi công ty thì khai kỳ mới, KHÔNG sửa kỳ cũ (hồ sơ cũ vẫn gắn kỳ cũ).
            """
            async def run(members, g):
                m, key = await _member_identity(member, members, g)
                with ledger.connect() as conn:
                    cid = ledger.upsert_coverage(
                        conn, owner=await owner(), member_name=m["name"], birth_date=m.get("birth_date"), kind=kind, insurer=insurer,
                        card_number=card_number, benefit_percent=benefit_percent, primary_facility=primary_facility,
                        annual_limit=annual_limit_vnd, claim_deadline_days=claim_deadline_days, valid_from=valid_from,
                        valid_to=valid_to, note=note)
                    covs = [sanitize_coverage_dict(c) for c in ledger.coverages(conn, key)]
                    return {"coverage_id": cid, "coverages": covs}
            return await guarded(run)

        @tool(annotations=WRITES)
        async def update_claim(claim_id: int,
                               status: Literal["chua_nop", "da_nop", "cho_bo_sung", "da_tra", "tu_choi", "khong_nop"] | None = None,
                               amount_paid_vnd: int | None = None, claim_number: str | None = None,
                               note: str | None = None, on_date: str | None = None) -> dict:
            """Cập nhật một hồ sơ bồi thường khi người dùng báo (đã nộp qua app, bảo hiểm yêu cầu bổ sung, đã nhận tiền…).

            Args:
                claim_id: số hồ sơ trong sổ (từ list_claims).
                status: da_nop (đã nộp) | cho_bo_sung | da_tra (cần amount_paid_vnd) | tu_choi | khong_nop | chua_nop.
                amount_paid_vnd: số tiền bảo hiểm thực trả, đơn vị đồng.
                claim_number: mã hồ sơ trên app bảo hiểm.
                note: ghi chú (vd giấy cần bổ sung, lý do từ chối).
                on_date: ngày xảy ra YYYY-MM-DD (mặc định hôm nay).
            """
            async def run(_members, _g):
                with ledger.connect() as conn:
                    return sanitize_claim_dict(
                        ledger.update_claim(conn, claim_id, owner=await owner(), status=status, amount_paid=amount_paid_vnd,
                                            claim_number=claim_number, note=note, on=on_date))
            return await guarded(run)

    if not strict or not settings.mcp_privacy_hide_insurance:
        @tool(annotations=READ_ONLY)
        async def list_insurance(member: str | None = None) -> dict:
            """Thẻ BHYT / hợp đồng bảo hiểm tư nhân đã khai của cả nhà (hoặc một người), kèm hạn mức còn lại năm nay.
            Không trả số thẻ hay mã định danh."""
            async def run(members, g):
                key = None
                if member and not (g and g.is_all(member)):
                    key = (await _member_identity(member, members, g))[1]
                with ledger.connect() as conn:
                    covs = ledger.coverages(conn, key, owner=await owner())
                    out = []
                    for c in covs:
                        left = [x for x in ledger.private_limit_left(conn, c["member_key"]) if x["coverage_id"] == c["id"]]
                        if c["kind"] == "tu_nhan" and left:
                            c["limit_left_this_year"] = vnd(left[0]["left"])
                        out.append(sanitize_coverage_dict(c, guard=g))
                    return {"coverages": out, "evidence_note": evidence.INSURANCE_NOTE}
            return await guarded(run)

        @tool(annotations=READ_ONLY)
        async def get_insurance_terms(member: str | None = None,
                                      kind: Literal["suc_khoe", "nhan_tho", "tat_ca"] = "suc_khoe",
                                      query: str | None = None, include_inactive: bool = False) -> dict:
            """ĐIỀU KHOẢN bảo hiểm sức khoẻ / nhân thọ: bảng quyền lợi của từng hợp đồng (số tiền, cách tính, điều kiện,
            thời gian chờ, giới hạn mỗi năm / lần / ngày, đã dùng và còn lại trong năm hợp đồng), kèm phí, số tiền bảo
            hiểm, giá trị tài khoản theo sao kê gần nhất — đọc từ sổ bảo hiểm Home Wallet.
            Dùng khi hỏi 'bảo hiểm có chi trả … không', 'hạn mức nằm viện / răng / ngoại trú', 'thời gian chờ',
            'hợp đồng nhân thọ bảo vệ những gì'. BHXH bắt buộc → get_social_insurance.
            Đây là phần quyền lợi gia đình đã chép từ hợp đồng, KHÔNG phải toàn văn quy tắc bảo hiểm: không thấy điều
            khoản (kể cả loại trừ) thì nói là chưa khai, đừng suy ra là được chi trả hay không được chi trả.

            Args:
                member: id / tên / bí danh thành viên; bỏ trống = cả nhà.
                kind: suc_khoe (hợp đồng sức khoẻ + sản phẩm bổ trợ y tế / bệnh hiểm nghèo / tai nạn trong hợp đồng
                    khác) | nhan_tho (hợp đồng nhân thọ, mọi quyền lợi) | tat_ca.
                query: từ khoá lọc quyền lợi (không cần dấu), vd 'nằm viện', 'nha khoa', 'thai sản'.
                include_inactive: kèm cả hợp đồng không còn hiệu lực.
            """
            async def run(members, g):
                user = await owner()
                if not homewallet.allowed_for(user, settings.mcp_owner):
                    return {"error": "Tài khoản MCP này không được đọc sổ bảo hiểm Home Wallet (xem WALLET_OWNER)."}
                data = await asyncio.to_thread(homewallet.read_terms)
                if data["status"] != "ok":
                    return {"error": data["error"] or "Chưa nối sổ bảo hiểm Home Wallet (WALLET_MCP_TOKEN)."}
                everyone = members if members is not None else await records.members()
                wanted = None
                if member and not (g and g.is_all(member)):
                    wanted = (await _resolve(member, members, g))["id"]

                def person(name: str | None, birth: str | None) -> dict | None:
                    probe = {"id": 0, "insured": name, "insured_birth": birth}
                    return homewallet.match_members([probe], everyone).get(0)

                contracts, strangers, own_names = [], set(), set()
                needle = fold(query or "")
                for c in data["contracts"]:
                    if c["status"] != "active" and not include_inactive:
                        continue
                    picked = homewallet.terms_for_kind(c, kind)
                    if picked is None:
                        continue
                    holder = person(c["insured"], c["insured_birth"])
                    benefits = []
                    for b in picked:
                        birth = b.pop("insured_birth", None) or (
                            c["insured_birth"] if b.get("insured") == c["insured"] else None)
                        who = person(b.get("insured"), birth)
                        (own_names if who else strangers).add(homewallet.person_name(b.get("insured")))
                        if wanted and (who or {}).get("id") != wanted:
                            continue
                        text = " ".join(str(b.get(k) or "") for k in
                                        ("name", "product", "category_label", "basis", "conditions", "notes"))
                        if needle and needle not in fold(text):
                            continue
                        if g is not None:
                            alias = g.alias_for(real_id=who["id"]) if who else None
                            b["insured"] = alias.alias if alias else "Người ngoài hồ sơ"
                            if _is_birthday(b.get("benefit_end"), (who or {}).get("birth_date") or birth):
                                b["benefit_end"] = b["benefit_end"][:4]   # mốc "đủ N tuổi" → lộ ngày sinh
                        benefits.append(b)
                    (own_names if holder else strangers).add(homewallet.person_name(c["insured"]))
                    if wanted and not benefits and (holder or {}).get("id") != wanted:
                        continue
                    item = {k: v for k, v in c.items() if k not in ("insured_birth", "benefits") and v is not None}
                    if g is not None:
                        alias = g.alias_for(real_id=holder["id"]) if holder else None
                        item["insured"] = alias.alias if alias else "Người ngoài hồ sơ"
                        # ghi chú hợp đồng là chữ tự do hành chính (số thẻ, mã hồ sơ, đại lý…) → không trả
                        if item.pop("notes", None):
                            item["notes_hidden"] = True
                    item["benefits"] = benefits
                    if not picked:
                        item["no_benefits_recorded"] = True
                    contracts.append(item)
                if g is not None:
                    known = {fold(m["name"]) for m in everyone}
                    g.add_secrets([s for s in data["secrets"] if fold(homewallet.person_name(s)) not in known]
                                  + [n for n in strangers - own_names if len(n) >= 3])
                detail = sum(len(c["benefits"]) for c in contracts) <= TERMS_FULL_MAX
                for c in contracts:
                    c["benefits"] = [_benefit_full(b, c) if detail else _benefit_line(b, c) for b in c["benefits"]]
                    if not detail:
                        for k in ("summary", "notes", "notes_hidden"):
                            c.pop(k, None)
                out = {} if detail else {"shortened": "Nhiều quyền lợi nên mỗi quyền lợi chỉ một dòng. Gọi lại với "
                                                      "member và/hoặc query để xem điều kiện, cách tính, thời gian chờ."}
                return {**out, "evidence_note": evidence.INSURANCE_NOTE, "contracts": contracts,
                        "note": "Số tiền tính bằng đồng. Điều khoản theo bảng quyền lợi đã khai trong Home Wallet, không phải "
                                "toàn văn quy tắc bảo hiểm — đối chiếu hợp đồng gốc trước khi quyết định."}
            return await guarded(run)

        @tool(annotations=READ_ONLY)
        async def get_social_insurance(member: str | None = None) -> dict:
            """BẢO HIỂM XÃ HỘI bắt buộc: thời gian đã đóng, điều kiện hưởng lương hưu (tuổi, số năm), ước tính lương
            hưu, mức đóng hằng tháng hiện tại của người lao động / công ty (gồm phần BHYT) — tính từ lịch sử lương đóng
            khai trong Home Wallet và tham số luật của Home Wallet. Là ƯỚC TÍNH, số chính thức do cơ quan BHXH tính.

            Args:
                member: id / tên / bí danh thành viên; bỏ trống = mọi người đã khai BHXH.
            """
            async def run(members, g):
                user = await owner()
                if not homewallet.allowed_for(user, settings.mcp_owner):
                    return {"error": "Tài khoản MCP này không được đọc sổ BHXH Home Wallet (xem WALLET_OWNER)."}
                data = await asyncio.to_thread(homewallet.read_social)
                if data["status"] != "ok":
                    return {"error": data["error"] or "Chưa nối Home Wallet (WALLET_MCP_TOKEN)."}
                everyone = members if members is not None else await records.members()
                wanted = None
                if member and not (g and g.is_all(member)):
                    wanted = (await _resolve(member, members, g))["id"]
                sex_of = {"male": ("male", "nam"), "female": ("female", "nu", "nữ")}
                out, unmatched = [], 0
                for p in data["people"]:
                    # Home Wallet lưu BHXH theo hồ sơ tài chính (không có họ tên) → nối thành viên bằng ngày sinh + giới tính
                    same = [m for m in everyone if m.get("birth_date") == p["birth"]
                            and (not m.get("gender") or str(m["gender"]).lower() in sex_of.get(p["sex"], ()))]
                    who = same[0] if len(same) == 1 else None
                    if who is None:
                        unmatched += 1
                        continue
                    if wanted and who["id"] != wanted:
                        continue
                    res = p["result"]
                    if g is not None and res.get("configured"):
                        # ngày đủ tuổi / ngày bắt đầu hưởng suy ra được ngày sinh → chỉ giữ năm
                        res["conditions"]["age"]["retire_year"] = res["conditions"]["age"].pop("retire_day")[:4]
                        res["pension_estimate"]["start_year"] = res["pension_estimate"].pop("start")[:4]
                    out.append({"member_id": who["id"], "member": who["name"], **res})
                if wanted and not out:
                    return {"people": [], "note": "Người này chưa khai BHXH trong Home Wallet (hoặc ngày sinh / giới tính "
                                                  "không khớp hồ sơ sức khoẻ)."}
                result = {"people": out, "note": "Ước tính theo tham số luật trong Home Wallet (xem params.checked_at); "
                                                 "số tiền tính bằng đồng."}
                if unmatched and not wanted:
                    result["not_in_health_records"] = unmatched
                result["evidence_note"] = evidence.INSURANCE_NOTE
                return result
            return await guarded(run)

        @tool(annotations=READ_ONLY)
        async def list_claims(member: str | None = None,
                              status: Literal["chua_nop", "da_nop", "cho_bo_sung", "da_tra", "tu_choi", "khong_nop"] | None = None,
                              open_only: bool = False) -> dict:
            """Hồ sơ bồi thường bảo hiểm tư nhân: trạng thái, số tiền, HẠN NỘP (days_left), giấy tờ còn thiếu
            (checklist). Chế độ riêng tư ẩn mã hồ sơ, họ tên và đường dẫn file cục bộ."""
            async def run(members, g):
                key = None
                if member and not (g and g.is_all(member)):
                    key = (await _member_identity(member, members, g))[1]
                with ledger.connect() as conn:
                    rows = ledger.claims(conn, owner=await owner(), status=status, key=key, open_only=open_only)
                sources = await client.list_sources()
                for c in rows:
                    code = await evidence.claim_source(client, c, sources)
                    if code:
                        c["evidence"] = code
                    c["open"] = proof._url(f"/boi-thuong/{c['id']}") if c.get("id") is not None else None
                return await proof.attach({"claims": [sanitize_claim_dict(c, guard=g) for c in rows],
                                           "insurance_note": evidence.INSURANCE_NOTE})
            return await guarded(run)

        @tool(annotations=READ_ONLY)
        async def get_cost_summary(year: int | None = None, member: str | None = None) -> dict:
            """Chi phí khám chữa bệnh trong năm: tổng, BHYT đã trả, gia đình đã trả, bảo hiểm tư nhân đã hoàn, đang chờ,
            thực chi từ túi. Chỉ tính các hoá đơn đã nhập."""
            async def run(members, g):
                key = None
                if member and not (g and g.is_all(member)):
                    key = (await _member_identity(member, members, g))[1]
                with ledger.connect() as conn:
                    s = ledger.money_summary(conn, year, key, owner=await owner())
                    return {**s, "formatted": {k: vnd(v) for k, v in s.items() if k != "year"},
                            "evidence_note": "Tổng cộng từ các hoá đơn đã nhập (chứng từ từng hoá đơn: list_claims hoặc "
                                             "get_records record_type=documents)."}
            return await guarded(run)

    return mcp


def http_app(settings: Settings, *, read_only: bool = False):
    """MCP qua Streamable HTTP (dùng cho cả `server --http` lẫn dịch vụ web gắn MCP ở /mcp): chặn host lạ (421), nhận
    request lớn (file gửi kèm base64). Chưa bọc xác thực — nơi gọi bọc bằng TokenAuth."""
    from mcp.server.transport_security import TransportSecuritySettings
    return build_server(settings, read_only=read_only).streamable_http_app(
        stateless_http=True, json_response=True, host=settings.http_host,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=settings.mcp_hosts),
        max_request_body_size=importer.MCP_MAX_REQUEST_BYTES)


def merge_lifespan(main_app, extra_app) -> None:
    """Chạy lifespan (session manager MCP) của extra_app cùng main_app: uvicorn chỉ gửi lifespan cho một app."""
    from contextlib import asynccontextmanager

    inner = main_app.router.lifespan_context

    @asynccontextmanager
    async def both(app):
        async with extra_app.router.lifespan_context(extra_app):
            async with inner(app) as state:
                yield state

    main_app.router.lifespan_context = both


MIN_READ_TOKEN_LEN = 24
HEALTHZ_PATH = "/healthz"


async def healthz(scope, send) -> None:
    """GET/HEAD /healthz: tiến trình còn sống và nhận request. Không cần token, không đọc dữ liệu nào, không trả gì
    ngoài "ok" — để watchdog / deadman canh mà không phải giữ token MCP."""
    head = scope.get("method") == "HEAD"
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"text/plain"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": b"" if head else b"ok"})


class TokenAuth:
    """ASGI cho /mcp theo quy ước MCP nội bộ:
    `Bearer MCP_AUTH_TOKEN` → đủ tool (đọc + ghi, cho người dùng qua Claude/Cursor);
    `Bearer MCP_READ_TOKEN` → server CHỈ ĐỌC (tool ghi không được đăng ký, không chỉ bị ẩn); sai/thiếu → 401.
    Token nào để trống thì lối đó tắt."""

    def __init__(self, full_app, full_token: str, read_app=None, read_token: str = ""):
        if full_token and read_token and hmac.compare_digest(full_token.encode(), read_token.encode()):
            raise ValueError("MCP_READ_TOKEN phải khác MCP_AUTH_TOKEN")
        if read_token and read_app is None:
            raise ValueError("có MCP_READ_TOKEN nhưng thiếu app chỉ đọc")
        # token mới: bắt độ dài ngay (tránh MCP_READ_TOKEN=1 kiểu cờ bật/tắt). MCP_AUTH_TOKEN đã dùng sẵn nên không ép,
        # để không làm hỏng bản đang chạy khi nâng cấp.
        if read_token and len(read_token) < MIN_READ_TOKEN_LEN:
            raise ValueError(f"MCP_READ_TOKEN phải ≥ {MIN_READ_TOKEN_LEN} ký tự ngẫu nhiên (openssl rand -hex 32)")
        self.full_app = full_app
        self.routes = [(b"Bearer " + tok.encode(), app) for tok, app in ((full_token, full_app), (read_token, read_app))
                       if tok]

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == HEALTHZ_PATH and scope.get("method") in ("GET", "HEAD"):
            return await healthz(scope, send)
        if scope["type"] == "http":
            header = dict(scope.get("headers") or []).get(b"authorization", b"")
            target = None
            for expected, app in self.routes:  # so hết (không dừng sớm): thời gian không lộ token nào khớp
                if hmac.compare_digest(header, expected) and target is None:
                    target = app
            if target is None:
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
            return await target(scope, receive, send)
        await self.full_app(scope, receive, send)


def mcp_asgi(settings: Settings):
    """App HTTP cho `server --http`: MCP đầy đủ (MCP_AUTH_TOKEN) + MCP chỉ đọc (MCP_READ_TOKEN) cùng cổng /mcp."""
    full = http_app(settings)
    read = None
    if settings.mcp_read_token:
        read = http_app(settings, read_only=True)
        merge_lifespan(full, read)
    return TokenAuth(full, settings.mcp_auth_token, read, settings.mcp_read_token)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--http", action="store_true", help="chạy Streamable HTTP thay vì stdio")
    parser.add_argument("--read-only", action="store_true", help="stdio: chỉ đăng ký tool đọc")
    args = parser.parse_args(argv)
    # stdio dùng stdout cho giao thức — log phải ra stderr
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()

    if not args.http:
        build_server(settings, read_only=args.read_only).run("stdio")
        return

    if not settings.mcp_auth_token and not settings.mcp_read_token:
        raise SystemExit("Chế độ --http cần MCP_AUTH_TOKEN và/hoặc MCP_READ_TOKEN (chuỗi ngẫu nhiên) trong mcp/.env")
    import uvicorn

    logger.info("[home_health] HTTP tại http://%s:%d/mcp (host cho phép: %s)", settings.http_host, settings.http_port,
                settings.mcp_hosts)
    uvicorn.run(mcp_asgi(settings), host=settings.http_host, port=settings.http_port, log_level="info")


if __name__ == "__main__":
    main()
