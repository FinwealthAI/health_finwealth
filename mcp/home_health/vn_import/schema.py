"""Lược đồ dữ liệu đọc ra từ MỘT phiếu khám/xét nghiệm/đơn thuốc Việt Nam.

Dùng chung cho hai mode: Gemini nhận nó làm `response_schema`, MCP client nhận nó làm JSON Schema
của tham số `document`. Mô tả trường là chỉ dẫn cho model — viết rõ "chép đúng như trên phiếu".
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

DocumentKind = Literal[
    "xet_nghiem",        # phiếu kết quả xét nghiệm (sinh hoá, huyết học, nước tiểu, miễn dịch…)
    "don_thuoc",         # đơn thuốc
    "phieu_kham",        # phiếu khám bệnh / sổ khám ngoại trú
    "giay_ra_vien",      # giấy ra viện / tóm tắt bệnh án
    "chan_doan_hinh_anh",  # siêu âm, X-quang, CT, MRI, nội soi, điện tim
    "kham_suc_khoe",     # phiếu khám sức khoẻ định kỳ
    "tiem_chung",        # phiếu/sổ tiêm chủng
    "hoa_don",           # hoá đơn điện tử / biên lai / bảng kê chi phí khám chữa bệnh
    "khac",
]

VisitKind = Literal["ngoai_tru", "noi_tru", "cap_cuu", "kham_suc_khoe", "tu_xa"]

Flag = Literal["cao", "thap", "bat_thuong", "binh_thuong"]


class PatientOnDocument(BaseModel):
    name: Optional[str] = Field(None, description="Họ tên người bệnh đúng như trên phiếu (có dấu).")
    birth_date: Optional[str] = Field(
        None, description="Ngày sinh YYYY-MM-DD nếu phiếu ghi đủ; chỉ có năm sinh thì ghi YYYY. Không đoán.")
    gender: Optional[Literal["male", "female"]] = Field(None, description="Giới tính trên phiếu: Nam=male, Nữ=female.")
    patient_code: Optional[str] = Field(None, description="Mã bệnh nhân / mã y tế trên phiếu, nếu có.")


class Diagnosis(BaseModel):
    name: str = Field(description="Tên chẩn đoán đúng như trên phiếu.")
    icd10: Optional[str] = Field(
        None, description="Mã ICD-10 nếu phiếu GHI SẴN (vd 'E11', 'I10'). Phiếu không ghi thì để null, KHÔNG tự tra.")
    is_primary: Optional[bool] = Field(None, description="true nếu là bệnh chính.")
    is_chronic: Optional[bool] = Field(
        None, description="true nếu rõ là bệnh mạn tính (tăng huyết áp, đái tháo đường…); không chắc thì null.")


class LabResult(BaseModel):
    name: str = Field(description="Tên xét nghiệm/chỉ số đúng như trên phiếu (vd 'Glucose', 'HbA1c', 'Ure', 'WBC').")
    value: str = Field(
        description="Kết quả chép NGUYÊN VĂN như trên phiếu, giữ dấu phẩy/chấm thập phân, dấu < >, hoặc chữ "
                    "('Âm tính', 'Dương tính'). Không làm tròn, không đổi đơn vị.")
    unit: Optional[str] = Field(None, description="Đơn vị đúng như trên phiếu (mmol/L, µmol/L, g/L, U/L, G/L, T/L, %…).")
    reference_range: Optional[str] = Field(
        None, description="Khoảng tham chiếu / trị số bình thường đúng như trên phiếu (vd '3.9 - 6.4', '< 5.2').")
    flag: Optional[Flag] = Field(
        None, description="Chỉ điền khi phiếu ĐÁNH DẤU (H/L, ↑/↓, *, in đậm/đỏ): cao, thap, bat_thuong. Không tự suy.")
    group: Optional[str] = Field(None, description="Nhóm trên phiếu nếu có (Sinh hoá, Huyết học, Nước tiểu…).")
    loinc: Optional[str] = Field(
        None, description="Mã LOINC nếu bạn CHẮC CHẮN (vd Glucose máu 2345-7). Không chắc thì null.")
    method_or_note: Optional[str] = Field(None, description="Ghi chú cạnh kết quả (lúc đói, sau ăn 2h…).")


class VitalSign(BaseModel):
    kind: Literal["huyet_ap", "mach", "nhiet_do", "can_nang", "chieu_cao", "bmi", "spo2", "nhip_tho", "vong_bung"] = Field(
        description="Loại chỉ số sinh tồn.")
    value: str = Field(description="Giá trị nguyên văn. Huyết áp ghi dạng '130/85'.")
    unit: Optional[str] = Field(None, description="Đơn vị trên phiếu (mmHg, lần/phút, °C, kg, cm…).")


class Medication(BaseModel):
    name: str = Field(description="Tên thuốc đúng như trên đơn, kèm hàm lượng nếu có (vd 'Metformin 500mg').")
    active_ingredient: Optional[str] = Field(None, description="Hoạt chất nếu đơn ghi riêng.")
    dosage: Optional[str] = Field(
        None, description="Cách dùng nguyên văn (vd 'Uống 1 viên x 2 lần/ngày sau ăn sáng, tối').")
    quantity: Optional[str] = Field(None, description="Số lượng kê (vd '60 viên').")
    duration_days: Optional[int] = Field(None, description="Số ngày dùng nếu đơn ghi.")


class ImagingOrProcedure(BaseModel):
    name: str = Field(description="Tên kỹ thuật (Siêu âm ổ bụng, X-quang ngực thẳng, Nội soi dạ dày, Điện tim…).")
    findings: Optional[str] = Field(None, description="Mô tả/kết quả nguyên văn (có thể rút gọn câu quá dài).")
    conclusion: Optional[str] = Field(None, description="Kết luận nguyên văn.")


class Immunization(BaseModel):
    vaccine: str = Field(description="Tên vắc-xin đúng như trên phiếu/sổ (vd 'Vaxigrip Tetra', 'MMR II', 'Gardasil').")
    disease: Optional[str] = Field(None, description="Phòng bệnh gì (vd 'Cúm', 'Sởi – Quai bị – Rubella').")
    date: Optional[str] = Field(
        None, description="Ngày tiêm MŨI NÀY YYYY-MM-DD (sổ tiêm chủng có nhiều mũi khác ngày). Chỉ ghi mũi ĐÃ tiêm — "
                          "ô chỉ có ngày hẹn mà chưa có ngày tiêm thì KHÔNG đưa vào.")
    dose: Optional[str] = Field(None, description="Mũi thứ mấy như trên phiếu (vd 'Mũi 1', 'Mũi 2', 'Nhắc lại').")
    dose_ml: Optional[str] = Field(None, description="Liều lượng (ml) nguyên văn.")
    lot: Optional[str] = Field(None, description="Số lô / hạn dùng nguyên văn.")
    manufacturer: Optional[str] = Field(None, description="Nhà sản xuất / nước sản xuất.")
    route_site: Optional[str] = Field(None, description="Đường và vị trí tiêm (vd 'TB/cánh tay trái').")
    next_due: Optional[str] = Field(None, description="Ngày hẹn mũi kế tiếp YYYY-MM-DD nếu phiếu ghi.")
    note: Optional[str] = Field(None, description="Ghi chú cạnh mũi tiêm.")


class BillingLine(BaseModel):
    description: str = Field(description="Tên dịch vụ / thuốc trên bảng kê.")
    amount: Optional[str] = Field(None, description="Thành tiền nguyên văn (vd '350.000').")


class BillingInfo(BaseModel):
    invoice_number: Optional[str] = Field(None, description="Số hoá đơn / số biên lai / ký hiệu hoá đơn.")
    invoice_date: Optional[str] = Field(None, description="Ngày hoá đơn YYYY-MM-DD.")
    total_amount: Optional[str] = Field(
        None, description="TỔNG chi phí khám chữa bệnh nguyên văn (vd '1.250.000'), trước khi BHYT trả.")
    insurance_paid: Optional[str] = Field(
        None, description="Số tiền quỹ BHYT chi trả nguyên văn, nếu bảng kê có ghi; không có thì null.")
    patient_paid: Optional[str] = Field(
        None, description="Số tiền NGƯỜI BỆNH đã trả (người bệnh cùng chi trả + tự chi trả), nguyên văn.")
    lines: list[BillingLine] = Field(default_factory=list, description="Các dòng chi phí chính (nếu có bảng kê).")


class ExtractedDocument(BaseModel):
    """Toàn bộ thông tin đọc được từ MỘT phiếu (hoặc một bộ trang của cùng một lần khám)."""

    document_kind: DocumentKind = Field(description="Loại giấy tờ.")
    document_date: Optional[str] = Field(
        None, description="Ngày của phiếu (ngày khám / ngày trả kết quả / ngày kê đơn) dạng YYYY-MM-DD. Thường nằm "
                          "cuối trang, ngay trên chữ ký bác sĩ ('…, ngày dd tháng mm năm yyyy') — dò kỹ chỗ này trước "
                          "khi để null. Không lấy ngày sinh, ngày hẹn tái khám, hạn thẻ BHYT.")
    facility: Optional[str] = Field(None, description="Tên bệnh viện / phòng khám / phòng xét nghiệm.")
    department: Optional[str] = Field(None, description="Khoa / phòng khám.")
    doctor: Optional[str] = Field(None, description="Bác sĩ chỉ định / khám / ký phiếu.")
    visit_kind: Optional[VisitKind] = Field(None, description="Hình thức khám nếu xác định được.")
    reason: Optional[str] = Field(None, description="Lý do khám, một câu ngắn.")
    situation: Optional[str] = Field(
        None, description="Tình huống dẫn tới lần khám: chuyện gì, lúc nào, thế nào (bệnh sử trên phiếu hoặc người nhà kể). "
                          "Chỉ ghi điều được ghi/kể, không suy đoán.")
    symptoms: Optional[str] = Field(
        None, description="Triệu chứng và diễn biến trước khi khám (trên phiếu hoặc người nhà kể), gồm cả dấu hiệu được "
                          "nói rõ là KHÔNG có. Không tự thêm.")
    doctor_notes: Optional[str] = Field(
        None, description="Lời bác sĩ NÓI khi khám do người nhà thuật lại (nhận định, điều đã loại trừ, dặn miệng). "
                          "Chỉ có ảnh phiếu thì để null; chữ in/viết tay trên phiếu ghi vào conclusion.")
    patient: PatientOnDocument = Field(description="Thông tin người bệnh ghi trên phiếu.")
    diagnoses: list[Diagnosis] = Field(default_factory=list, description="Chẩn đoán (kể cả bệnh kèm theo).")
    lab_results: list[LabResult] = Field(default_factory=list, description="Mọi dòng kết quả xét nghiệm, đủ cả các dòng bình thường.")
    vital_signs: list[VitalSign] = Field(default_factory=list, description="Mạch, huyết áp, nhiệt độ, cân nặng…")
    medications: list[Medication] = Field(default_factory=list, description="Thuốc được kê.")
    imaging_or_procedures: list[ImagingOrProcedure] = Field(default_factory=list,
                                                            description="Siêu âm, X-quang, nội soi, điện tim, thủ thuật.")
    immunizations: list[Immunization] = Field(default_factory=list,
                                              description="Các mũi tiêm đã tiêm (phiếu/sổ tiêm chủng), mỗi mũi một dòng.")
    conclusion: Optional[str] = Field(
        None, description="Kết luận / lời dặn của bác sĩ GHI TRÊN phiếu (kể cả viết tay), nguyên văn.")
    follow_up_date: Optional[str] = Field(None, description="Ngày hẹn tái khám YYYY-MM-DD nếu có.")
    billing: Optional[BillingInfo] = Field(
        None, description="Thông tin viện phí — điền khi giấy là hoá đơn/biên lai/bảng kê hoặc có phần chi phí.")
    unreadable_notes: Optional[str] = Field(
        None, description="Những phần mờ / không đọc chắc được — nêu rõ để người soát kiểm tra lại.")
