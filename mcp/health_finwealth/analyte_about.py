"""Giải thích ngắn từng chỉ số (để hiện tooltip trên web và trả kèm qua MCP).

Viết cho người nhà đọc: chỉ số đo cái gì, dùng để làm gì, cao/thấp thường gặp khi nào. Chỉ là thông tin chung —
không chẩn đoán, ngưỡng của từng phiếu (khoảng tham chiếu của phòng xét nghiệm) luôn được ưu tiên.

Tra theo thứ tự: chỉ số chuẩn (analytes) → chỉ số sinh tồn (mã LOINC / tên) → mẫu tên cho các xét nghiệm chưa có
trong danh mục chuẩn (đông máu, hô hấp ký, sàng lọc nhiễm trùng…). Không khớp → None (không hiện gì, không đoán).
"""
from __future__ import annotations

import re

from . import analytes
from .compact import fold

# ---- bạch cầu: một câu chung cho cả dạng % và dạng số lượng tuyệt đối
_CELLS = {
    "neut": ("bạch cầu trung tính", "loại bạch cầu nhiều nhất, chống vi khuẩn. Tăng hay gặp khi nhiễm khuẩn, viêm, "
                                     "căng thẳng; giảm làm cơ thể dễ nhiễm trùng."),
    "lymph": ("bạch cầu lympho", "tế bào miễn dịch chống virus và tạo kháng thể. Tăng hay gặp khi nhiễm virus; giảm "
                                 "khi miễn dịch suy yếu hoặc dùng corticoid."),
    "mono": ("bạch cầu mono", "dọn dẹp vi khuẩn và tế bào chết. Tăng có thể gặp khi nhiễm trùng kéo dài hoặc đang hồi "
                              "phục sau nhiễm trùng."),
    "eos": ("bạch cầu ái toan", "liên quan đến dị ứng và ký sinh trùng. Tăng hay gặp khi dị ứng, hen, viêm da cơ địa, "
                                "nhiễm giun sán."),
    "baso": ("bạch cầu ái kiềm", "loại ít nhất, tham gia phản ứng dị ứng. Bình thường rất thấp."),
    "ig": ("bạch cầu non (chưa trưởng thành)", "bình thường gần như không có trong máu; tăng có thể gặp khi nhiễm "
                                               "trùng nặng, viêm, mang thai hoặc bệnh tuỷ xương."),
}

ABOUT: dict[str, str] = {
    # ---- huyết học
    "wbc": "Số lượng bạch cầu — tế bào chống nhiễm trùng. Tăng thường gặp khi nhiễm trùng, viêm; giảm có thể do nhiễm "
           "virus, do thuốc hoặc bệnh tuỷ xương.",
    "rbc": "Số lượng hồng cầu — tế bào chở oxy đi nuôi cơ thể. Thấp gợi ý thiếu máu; cao có thể do mất nước, hút "
           "thuốc lá hoặc bệnh tăng hồng cầu.",
    "hgb": "Huyết sắc tố (hemoglobin) — chất chở oxy trong hồng cầu. Đây là chỉ số chính để xác định có thiếu máu "
           "hay không.",
    "hct": "Tỷ lệ thể tích máu do hồng cầu chiếm. Thấp đi cùng thiếu máu; cao khi máu cô đặc (mất nước) hoặc tăng "
           "hồng cầu.",
    "mcv": "Thể tích trung bình của một hồng cầu. Giúp phân loại thiếu máu: hồng cầu nhỏ (thiếu sắt, thalassemia) "
           "hay hồng cầu to (thiếu vitamin B12, folate, rượu).",
    "mch": "Lượng huyết sắc tố trung bình trong một hồng cầu. Thấp thường đi cùng hồng cầu nhỏ (thiếu sắt, "
           "thalassemia).",
    "mchc": "Nồng độ huyết sắc tố trung bình trong hồng cầu — hồng cầu \"đậm\" hay \"nhạt\" màu. Thấp hay gặp khi "
            "thiếu sắt.",
    "rdw-cv": "Độ chênh lệch kích thước giữa các hồng cầu (tính theo %). Cao nghĩa là hồng cầu to nhỏ không đều, hay "
              "gặp khi thiếu sắt, thiếu B12 hoặc folate.",
    "rdw-sd": "Độ chênh lệch kích thước hồng cầu tính theo thể tích (fL). Ý nghĩa như RDW-CV: cao là hồng cầu không "
              "đều cỡ.",
    "plt": "Số lượng tiểu cầu — tế bào giúp cầm máu. Thấp dễ chảy máu, bầm tím (hay gặp khi sốt xuất huyết); cao có "
           "thể do viêm, thiếu sắt hoặc bệnh tuỷ xương.",
    "mpv": "Thể tích trung bình của tiểu cầu. Tiểu cầu to thường là tiểu cầu mới được tuỷ xương sinh ra; đọc cùng "
           "số lượng tiểu cầu.",
    "pdw": "Độ chênh lệch kích thước giữa các tiểu cầu. Đọc cùng số lượng tiểu cầu và MPV, ít có ý nghĩa riêng lẻ.",
    "pct-plt": "Thể tích khối tiểu cầu — tỷ lệ máu do tiểu cầu chiếm. Thay đổi cùng chiều với số lượng tiểu cầu.",
    "p-lcr": "Tỷ lệ tiểu cầu kích thước lớn. Đọc cùng MPV và số lượng tiểu cầu.",
    "nrbc-pct": "Hồng cầu non còn nhân trong máu (tính trên 100 bạch cầu). Người lớn bình thường bằng 0; hay gặp ở "
                "trẻ sơ sinh.",
    "nrbc-abs": "Số lượng hồng cầu non còn nhân trong máu. Người lớn bình thường bằng 0; hay gặp ở trẻ sơ sinh.",
    # ---- đường máu, mỡ máu
    "glucose": "Lượng đường trong máu, thường đo lúc đói (nhịn ăn ít nhất 8 giờ). Lúc đói 5,6–6,9 mmol/L "
               "(100–125 mg/dL) là rối loạn đường huyết; từ 7,0 mmol/L (126 mg/dL) ở hai lần đo gợi ý đái tháo đường.",
    "hba1c": "Đường huyết trung bình 2–3 tháng gần nhất (tỷ lệ huyết sắc tố gắn đường), không cần nhịn đói. "
             "5,7–6,4% là tiền đái tháo đường; từ 6,5% gợi ý đái tháo đường.",
    "chol": "Tổng lượng cholesterol trong máu (gồm LDL, HDL và phần khác). Cao lâu dài làm tăng nguy cơ xơ vữa mạch, "
            "bệnh tim và đột quỵ.",
    "hdl": "Cholesterol \"tốt\" — mang mỡ thừa từ thành mạch về gan. Càng cao càng tốt; thấp làm tăng nguy cơ tim "
           "mạch.",
    "ldl": "Cholesterol \"xấu\" — đọng vào thành mạch gây xơ vữa. Là mục tiêu chính khi điều trị mỡ máu; mức cần đạt "
           "tuỳ nguy cơ tim mạch của từng người.",
    "non-hdl": "Cholesterol toàn phần trừ HDL — mọi loại cholesterol gây xơ vữa. Dùng thay LDL khi triglycerid cao.",
    "tg": "Mỡ trung tính trong máu, tăng nhiều sau ăn nên cần nhịn đói khi xét nghiệm. Cao liên quan ăn nhiều đường, "
          "rượu bia, béo phì, đái tháo đường; rất cao có thể gây viêm tuỵ.",
    # ---- thận
    "urea": "Chất thải từ quá trình phân huỷ đạm, được thận lọc ra ngoài. Tăng khi thận lọc kém, mất nước, ăn nhiều "
            "đạm hoặc xuất huyết tiêu hoá. BUN là cách tính theo lượng nitơ của urê.",
    "creat": "Chất thải từ cơ bắp, được thận lọc ra — chỉ số chính đánh giá chức năng thận. Tăng khi thận lọc kém; "
             "người nhiều cơ có thể hơi cao hơn bình thường.",
    "egfr": "Mức thận lọc máu mỗi phút, tính từ creatinin, tuổi và giới. Từ 90 trở lên là bình thường; dưới 60 kéo dài "
            "trên 3 tháng là suy giảm chức năng thận. Giảm dần theo tuổi.",
    "uric": "Chất thải từ phân huỷ purin (nhiều trong nội tạng, hải sản, thịt đỏ, bia). Cao kéo dài có thể gây bệnh "
            "gút và sỏi thận.",
    # ---- gan
    "ast": "Men gan có trong gan, tim và cơ. Tăng khi tế bào gan bị tổn thương (viêm gan, gan nhiễm mỡ, rượu), nhưng "
           "cũng tăng sau vận động mạnh hoặc tổn thương cơ.",
    "alt": "Men gan, đặc hiệu cho gan hơn AST. Tăng khi tế bào gan bị tổn thương: viêm gan virus, gan nhiễm mỡ, do "
           "thuốc hoặc rượu.",
    "ggt": "Men của gan và đường mật. Tăng khi uống rượu bia, gan nhiễm mỡ, tắc mật hoặc dùng một số thuốc.",
    # ---- viêm, điện giải, nội tiết, dấu ấn
    "crp": "Protein do gan tiết ra khi cơ thể bị viêm hoặc nhiễm trùng; tăng nhanh khi nhiễm khuẩn. Cho biết mức độ "
           "viêm, không chỉ ra viêm ở đâu.",
    "hs-crp": "CRP đo bằng phương pháp siêu nhạy, phát hiện viêm mức rất thấp — dùng ước lượng nguy cơ tim mạch: dưới "
              "1 mg/L nguy cơ thấp, 1–3 trung bình, trên 3 mg/L nguy cơ cao.",
    "na": "Natri — muối khoáng chính giữ nước trong cơ thể. Lệch (do nôn, tiêu chảy, thuốc lợi tiểu, uống quá ít hoặc "
          "quá nhiều nước) gây mệt, lú lẫn.",
    "k": "Kali — khoáng chất quan trọng cho tim và cơ. Quá cao hay quá thấp đều có thể gây rối loạn nhịp tim; hay lệch "
         "khi bệnh thận hoặc dùng thuốc lợi tiểu, thuốc huyết áp.",
    "cl": "Clo — điện giải đi cùng natri, giúp cân bằng nước và độ toan kiềm của máu.",
    "ca": "Canxi trong máu — cần cho xương, cơ và thần kinh. Lệch có thể do tuyến cận giáp, vitamin D, bệnh thận; "
          "canxi toàn phần còn phụ thuộc lượng albumin máu.",
    "tsh": "Hormone tuyến yên điều khiển tuyến giáp — xét nghiệm tầm soát tuyến giáp đầu tiên. TSH cao thường do suy "
           "giáp; TSH thấp thường do cường giáp.",
    "ft4": "Hormone tuyến giáp T4 dạng tự do (dạng có tác dụng). Đọc cùng TSH để biết tuyến giáp hoạt động kém hay "
           "quá mức.",
    "ft3": "Hormone tuyến giáp T3 dạng tự do — dạng hoạt động mạnh nhất. Thường làm thêm khi nghi cường giáp.",
    "vitd": "Lượng vitamin D dự trữ (25-OH). Cần cho hấp thu canxi và sức khoẻ xương; dưới 20 ng/mL (50 nmol/L) "
            "thường được xem là thiếu, hay gặp khi ít ra nắng.",
    "psa": "Kháng nguyên đặc hiệu tuyến tiền liệt (nam giới). Tăng khi phì đại lành tính, viêm hoặc ung thư tuyến "
           "tiền liệt — chỉ là xét nghiệm tầm soát, một mình không đủ để chẩn đoán.",
    "afp": "Alpha-fetoprotein — dấu ấn hỗ trợ tầm soát ung thư gan, hay làm cho người viêm gan B/C hoặc xơ gan, đọc "
           "cùng siêu âm gan. Cũng tăng khi mang thai hoặc viêm gan đang hoạt động.",
    # ---- viêm gan
    "hbsag": "Kháng nguyên bề mặt của virus viêm gan B. Dương tính nghĩa là đang nhiễm virus viêm gan B; dương tính "
             "quá 6 tháng là viêm gan B mạn.",
    "hbsab": "Kháng thể chống virus viêm gan B — có sau tiêm vắc-xin hoặc sau khi đã khỏi bệnh. Từ 10 mIU/mL trở lên "
             "được xem là có miễn dịch bảo vệ; dưới 10 nên hỏi bác sĩ về tiêm nhắc.",
    "hbeag": "Kháng nguyên e của virus viêm gan B. Dương tính thường cho thấy virus đang nhân lên mạnh và dễ lây hơn.",
    "hcv-ab": "Kháng thể chống virus viêm gan C. Dương tính nghĩa là đã từng nhiễm; cần xét nghiệm HCV RNA để biết "
              "virus còn trong máu hay không.",
    "hbv-dna": "Tải lượng virus viêm gan B — lượng virus trong máu (IU/mL). Dùng để quyết định và theo dõi điều trị; "
               "\"dưới ngưỡng phát hiện\" nghĩa là virus đang được kiểm soát tốt.",
    # ---- nước tiểu (que thử)
    "u-sg": "Tỷ trọng nước tiểu — nước tiểu đặc hay loãng. Cao khi uống ít nước, mất nước; thấp khi uống nhiều nước.",
    "u-ph": "Độ toan / kiềm của nước tiểu, thay đổi theo chế độ ăn. Lệch kéo dài có thể liên quan sỏi thận hoặc "
            "nhiễm khuẩn tiết niệu.",
    "u-pro": "Đạm trong nước tiểu. Bình thường âm tính; dương tính có thể do thận bị tổn thương, nhưng cũng thoáng "
             "qua khi sốt hoặc vận động mạnh.",
    "u-glu": "Đường trong nước tiểu. Bình thường âm tính; dương tính thường do đường huyết cao vượt khả năng giữ lại "
             "của thận, hoặc do thuốc tiểu đường nhóm SGLT2.",
    "u-ket": "Thể ceton trong nước tiểu — sinh ra khi cơ thể đốt mỡ thay cho đường. Có thể gặp khi nhịn đói, ăn kiêng "
             "ít tinh bột, nôn nhiều hoặc đái tháo đường mất kiểm soát.",
    "u-bil": "Bilirubin (sắc tố mật) trong nước tiểu. Bình thường âm tính; dương tính gợi ý bệnh gan hoặc tắc mật.",
    "u-blood": "Máu / hồng cầu trong nước tiểu. Có thể do sỏi, nhiễm khuẩn tiết niệu, bệnh thận, hoặc lẫn máu kinh "
               "ở nữ.",
    "u-nit": "Nitrit — chất do vi khuẩn tạo ra trong nước tiểu. Dương tính gợi ý nhiễm khuẩn tiết niệu.",
    "u-leu": "Bạch cầu trong nước tiểu. Dương tính gợi ý viêm hoặc nhiễm khuẩn đường tiết niệu.",
    "u-ubg": "Urobilinogen — sản phẩm chuyển hoá bilirubin. Bình thường có một lượng nhỏ; tăng gặp khi bệnh gan hoặc "
             "tan máu.",
    "u-asc": "Vitamin C trong nước tiểu. Không phải chỉ số bệnh; nhiều vitamin C có thể làm que thử glucose, máu, "
             "nitrit âm tính giả.",
    "u-color": "Màu nước tiểu (vàng nhạt đến vàng là bình thường). Sẫm màu khi uống ít nước; đỏ, nâu cần kiểm tra thêm.",
    "u-clarity": "Độ trong của nước tiểu. Bình thường trong; đục có thể do nhiễm khuẩn, tinh thể hoặc chất nhầy.",
    "ca-ion": "Calci ion hoá — phần calci tự do, có tác dụng sinh học trong máu (khác calci toàn phần). Liên quan "
              "tuyến cận giáp, xương, thần kinh – cơ.",
    "pt": "Thời gian đông máu theo đường ngoại sinh (PT, giây), so với mẫu chứng. Kéo dài khi bệnh gan, thiếu "
          "vitamin K hoặc dùng thuốc chống đông.",
    "pt-ctrl": "Giá trị của mẫu chứng (mẫu chuẩn của phòng xét nghiệm) để so sánh — không phải kết quả của người "
               "được xét nghiệm.",
    "pt-pct": "Tỷ lệ prothrombin (%) — hoạt tính yếu tố đông máu đường ngoại sinh so với người bình thường. Thấp khi "
              "bệnh gan hoặc dùng thuốc kháng vitamin K.",
    "pt-ratio": "Tỷ số PT của người bệnh so với mẫu chứng. Gần 1 là đông máu bình thường; tăng là máu đông chậm hơn.",
    "inr": "Chỉ số chuẩn hoá quốc tế của thời gian prothrombin (PT). Người không dùng thuốc chống đông thường "
           "khoảng 0,8–1,2; người dùng thuốc kháng vitamin K có mục tiêu riêng.",
    "aptt": "Thời gian đông máu theo đường nội sinh (APTT, giây). Kéo dài khi thiếu yếu tố đông máu hoặc đang dùng "
            "heparin; thường làm trước phẫu thuật, thủ thuật.",
    "aptt-ctrl": "Giá trị của mẫu chứng (mẫu chuẩn của phòng xét nghiệm) để so sánh — không phải kết quả của người "
                 "được xét nghiệm.",
    "aptt-ratio": "Tỷ số APTT của người bệnh so với mẫu chứng. Gần 1 là bình thường; tăng là đông máu đường nội sinh "
                  "chậm hơn.",
    "fibrinogen": "Yếu tố đông máu do gan sản xuất. Thấp dễ chảy máu; tăng khi viêm, nhiễm trùng và khi mang thai.",
    "abo": "Nhóm máu hệ ABO (A, B, AB, O) — cần biết khi truyền máu, phẫu thuật, mang thai. Không thay đổi suốt đời.",
    "rhd": "Nhóm máu Rh(D): dương hay âm. Mẹ Rh âm mang thai con Rh dương cần được theo dõi và tiêm dự phòng.",
    "hiv": "Xét nghiệm sàng lọc HIV (tìm cả kháng nguyên và kháng thể). Âm tính là không phát hiện nhiễm; kết quả "
           "dương tính cần xét nghiệm khẳng định.",
    "syphilis": "Sàng lọc giang mai (kháng thể Treponema pallidum) — bệnh lây qua đường tình dục và từ mẹ sang con. "
                "Dương tính cần làm thêm xét nghiệm khẳng định.",
    "afb": "Soi đờm tìm vi khuẩn lao (trực khuẩn kháng acid, nhuộm Ziehl-Neelsen). Âm tính là không thấy vi khuẩn "
           "trong mẫu soi, chưa loại trừ hoàn toàn lao.",
    "head-circ": "Vòng đầu (chu vi vòng đầu) của trẻ — theo dõi sự phát triển của não, so với biểu đồ tăng trưởng "
                 "theo tuổi và giới.",
    "vag-wbc": "Bạch cầu trong dịch âm đạo khi soi tươi. Nhiều (++, +++) gợi ý viêm âm đạo – cổ tử cung.",
    "vag-epi": "Tế bào biểu mô âm đạo bong ra — có trong mẫu là bình thường; dùng để đánh giá chất lượng mẫu soi.",
    "vag-rbc": "Hồng cầu trong dịch âm đạo khi soi tươi. Có thể do đang hành kinh, viêm hoặc tổn thương niêm mạc.",
    "vag-yeast": "Nấm (Candida) trong dịch âm đạo khi soi tươi. Có là gợi ý viêm âm đạo do nấm.",
    "vag-tricho": "Trùng roi Trichomonas vaginalis — tác nhân viêm âm đạo lây qua đường tình dục. Âm tính là không thấy.",
    "vag-mixed": "Tạp trùng — vi khuẩn hỗn hợp trong dịch âm đạo. Nhiều (+++) gợi ý mất cân bằng hệ vi sinh, viêm "
                 "âm đạo do vi khuẩn.",
    "vag-clue": "Tế bào \"clue\" (tế bào biểu mô phủ vi khuẩn) — có thì gợi ý viêm âm đạo do vi khuẩn.",
    "vag-lacto": "Lactobacillus — vi khuẩn có lợi giữ môi trường âm đạo acid. Giảm hoặc mất gợi ý mất cân bằng hệ "
                 "vi sinh âm đạo.",
    "vag-gpr": "Trực khuẩn Gram dương khi nhuộm soi dịch âm đạo — phần lớn là Lactobacillus có lợi.",
    "vag-gnr": "Trực khuẩn Gram âm khi nhuộm soi dịch âm đạo — nhiều có thể gợi ý viêm âm đạo do vi khuẩn.",
    "vag-gpc": "Cầu khuẩn Gram dương khi nhuộm soi dịch âm đạo — nhiều có thể gợi ý viêm nhiễm do vi khuẩn.",
    "vag-gnd": "Song cầu Gram âm khi nhuộm soi dịch âm đạo — gợi ý lậu cầu; cần xét nghiệm khẳng định.",
    "pap": "Xét nghiệm tế bào cổ tử cung tầm soát ung thư cổ tử cung, trả lời theo hệ Bethesda. \"Không có tổn thương "
           "trong biểu mô hoặc ác tính\" (NILM) là bình thường.",
}
for _k, (_cell, _txt) in _CELLS.items():
    ABOUT[f"{_k}-pct"] = f"Tỷ lệ {_cell} trong tổng số bạch cầu — {_txt}"
    ABOUT[f"{_k}-abs"] = f"Số lượng {_cell} trong máu (tỷ lệ % nhân tổng bạch cầu) — {_txt}"

# ---- chỉ số sinh tồn: theo mã LOINC
VITALS: dict[str, str] = {
    "85354-9": "Áp lực máu lên thành mạch: số trên (tâm thu) khi tim co, số dưới (tâm trương) khi tim nghỉ. Dưới "
               "130/85 mmHg là bình thường, 130–139/85–89 bình thường cao, từ 140/90 (đo tại phòng khám) là tăng "
               "huyết áp.",
    "39156-5": "Chỉ số khối cơ thể = cân nặng (kg) ÷ chiều cao² (m). Theo chuẩn người châu Á: dưới 18,5 gầy, "
               "18,5–22,9 bình thường, 23–24,9 thừa cân, từ 25 béo phì.",
    "29463-7": "Cân nặng cơ thể. Quan trọng là xu hướng theo thời gian; sụt cân nhanh không rõ lý do nên đi khám.",
    "8302-2": "Chiều cao. Ở trẻ em dùng so với biểu đồ tăng trưởng theo tuổi; ở người lớn dùng để tính BMI.",
    "8867-4": "Mạch — số lần tim đập mỗi phút. Người lớn lúc nghỉ thường 60–100 lần/phút; trẻ nhỏ nhanh hơn.",
    "8310-5": "Thân nhiệt. Bình thường khoảng 36–37,5 °C (đo nách thấp hơn đo miệng, hậu môn); từ 38 °C trở lên là sốt.",
    "9279-1": "Nhịp thở — số lần thở mỗi phút. Người lớn lúc nghỉ thường 12–20 lần/phút; trẻ nhỏ thở nhanh hơn.",
    "59408-5": "SpO₂ — độ bão hoà oxy trong máu (kẹp ngón tay). Bình thường từ 95% trở lên.",
    "8280-0": "Vòng bụng (vòng eo) — đánh giá mỡ nội tạng. Người châu Á: nam từ 90 cm, nữ từ 80 cm là béo bụng.",
}
VITALS["55284-4"] = VITALS["85354-9"]
VITALS["2708-6"] = VITALS["59408-5"]
_VITAL_NAMES = [
    (r"huyet ap|blood pressure", "85354-9"), (r"\bbmi\b|body mass", "39156-5"),
    (r"can nang|body weight", "29463-7"), (r"chieu cao|body height", "8302-2"),
    (r"^mach\b|nhip tim|heart rate|pulse", "8867-4"), (r"nhiet do|temperature", "8310-5"),
    (r"nhip tho|respiratory rate", "9279-1"), (r"spo2|bao hoa oxy", "59408-5"), (r"vong bung|vong eo|waist", "8280-0"),
]

_POST_BD = (" Kết quả đo lại sau khi xịt thuốc giãn phế quản: cải thiện rõ (FEV1 tăng từ 12% và 200 mL) gợi ý "
            "tắc nghẽn có hồi phục, hay gặp ở hen.")

# ---- xét nghiệm chưa có trong danh mục chuẩn: mẫu tên (đã bỏ dấu) → giải thích. Thứ tự quan trọng.
PATTERNS: list[tuple[str, str]] = [
    # đông máu
    (r"^(pt|aptt) chung$", "Giá trị của mẫu chứng (mẫu chuẩn của phòng xét nghiệm) để so sánh — không phải kết quả "
                           "của người được xét nghiệm."),
    (r"\binr\b", "Chỉ số chuẩn hoá quốc tế của thời gian prothrombin (PT). Người không dùng thuốc chống đông thường "
                 "khoảng 0,8–1,2; người dùng thuốc kháng vitamin K có mục tiêu riêng do bác sĩ đặt."),
    (r"aptt|thromboplastin", "Thời gian đông máu theo đường nội sinh (APTT), so với mẫu chứng. Kéo dài khi thiếu yếu "
                             "tố đông máu hoặc đang dùng heparin; thường làm trước phẫu thuật, thủ thuật."),
    (r"\bpt\b|prothrombin", "Thời gian đông máu theo đường ngoại sinh (PT), kèm tỷ lệ % và INR. Dùng kiểm tra đông "
                            "máu trước phẫu thuật, đánh giá chức năng gan và theo dõi thuốc chống đông."),
    (r"fibrinogen", "Yếu tố đông máu do gan sản xuất. Thấp dễ chảy máu; tăng khi viêm, mang thai."),
    # hô hấp ký
    (r"fev1/(fvc|svc)", "Tỷ lệ thể tích thở ra trong giây đầu so với dung tích sống. Dưới 0,7 (70%) gợi ý tắc nghẽn "
                        "đường thở như hen hoặc bệnh phổi tắc nghẽn mạn tính (COPD)."),
    (r"^fev1\b", "Thể tích khí thở ra gắng sức trong giây đầu tiên (hô hấp ký). Giảm khi đường thở bị hẹp: hen, COPD."),
    (r"^fvc\b", "Dung tích sống gắng sức — tổng lượng khí thở ra hết sức sau khi hít vào tối đa. Giảm khi phổi giãn "
                "nở kém (bệnh phổi hạn chế) hoặc tắc nghẽn nặng."),
    (r"^svc\b", "Dung tích sống chậm — lượng khí thở ra từ từ hết mức sau khi hít vào tối đa. So với FVC giúp phát "
                "hiện khí bị giữ lại trong phổi."),
    (r"fef ?25-75", "Lưu lượng thở ra ở đoạn giữa (25–75%) của hơi thở ra gắng sức — phản ánh các đường thở nhỏ."),
    (r"^pefr?\b|luu luong dinh", "Lưu lượng thở ra đỉnh — tốc độ thở ra mạnh nhất. Hay dùng để theo dõi hen tại nhà."),
    # viêm gan, nhiễm trùng
    (r"anti-?hbc|hbcab|hbc ab|hbc total", "Kháng thể lõi viêm gan B. Dương tính nghĩa là đã từng nhiễm virus viêm gan B "
                                          "(đang nhiễm hoặc đã khỏi); không xuất hiện sau tiêm vắc-xin."),
    (r"anti-?hbe|hbeab|hbe ab", "Kháng thể chống HBeAg của viêm gan B. Thường xuất hiện khi virus nhân lên chậm lại."),
    (r"hcv rna|hcv-rna", "Lượng virus viêm gan C trong máu. Có virus nghĩa là đang nhiễm và cần điều trị; dùng theo "
                         "dõi khỏi bệnh sau điều trị."),
    (r"\bhiv\b", "Xét nghiệm sàng lọc HIV (tìm cả kháng nguyên và kháng thể). Âm tính là không phát hiện nhiễm; kết "
                 "quả dương tính cần xét nghiệm khẳng định."),
    (r"syphilis|giang mai|\btpha\b|\brpr\b|\bvdrl\b", "Sàng lọc giang mai — bệnh lây qua đường tình dục và từ mẹ sang "
                                                       "con. Dương tính cần làm thêm xét nghiệm khẳng định."),
    (r"clo ?test|urease", "Test urease nhanh (CLO test) trên mẫu sinh thiết dạ dày lấy khi nội soi — tìm vi khuẩn H. pylori "
                          "(gây viêm loét dạ dày). Âm tính là không phát hiện H. pylori trong mẫu."),
    (r"pylori", "Kháng thể với vi khuẩn H. pylori (gây viêm loét dạ dày). Dương tính cho biết đã từng hoặc đang "
                "nhiễm, chưa phân biệt được — thường cần test hơi thở hoặc nội soi để xác định."),
    (r"rubella.*igm", "Kháng thể IgM chống virus rubella (sởi Đức) — dấu hiệu nhiễm gần đây. Âm tính là không có nhiễm "
                      "cấp; quan trọng khi đang hoặc sắp mang thai."),
    (r"rubella", "Kháng thể IgG chống virus rubella (sởi Đức). Dương tính là đã có miễn dịch (do tiêm vắc-xin hoặc "
                 "đã mắc) — nên kiểm tra trước khi mang thai."),
    (r"\bafb\b|ziehl", "Soi đờm tìm vi khuẩn lao (trực khuẩn kháng acid, nhuộm Ziehl-Neelsen). Âm tính là không thấy "
                       "vi khuẩn trong mẫu soi, chưa loại trừ hoàn toàn lao."),
    (r"\bhpv\b", "Tìm virus HPV nhóm nguy cơ cao — nguyên nhân chính gây ung thư cổ tử cung. Dương tính không có nghĩa "
                 "là ung thư, nhưng cần theo dõi sát theo hẹn của bác sĩ."),
    # nước tiểu
    (r"uacr|albumin/creatinin", "Tỷ lệ albumin/creatinin trong nước tiểu — cách đo đạm niệu chính xác hơn que thử. "
                                "Dưới 30 mg/g (3 mg/mmol) là bình thường; tăng là dấu hiệu sớm của tổn thương thận."),
    (r"microalbumin", "Lượng nhỏ albumin (đạm) trong nước tiểu — dấu hiệu sớm thận bị tổn thương, hay theo dõi ở người "
                      "đái tháo đường, tăng huyết áp."),
    (r"creatinin(e)? (nieu|nuoc tieu)|urine creatinin", "Creatinin trong nước tiểu — chủ yếu dùng làm mẫu số để tính "
                                                        "các tỷ lệ như albumin/creatinin, ít có ý nghĩa riêng lẻ."),
    # thai sản, phụ khoa
    (r"dung nap glucose|ogtt", "Nghiệm pháp đường huyết: đo lúc đói rồi sau khi uống 75 g glucose (1 giờ, 2 giờ). Dùng "
                               "chẩn đoán đái tháo đường, nhất là đái tháo đường thai kỳ."),
    (r"plgf", "Yếu tố tăng trưởng nhau thai — dùng trong tầm soát tiền sản giật. Thấp hơn mong đợi theo tuổi thai làm "
              "tăng nguy cơ."),
    (r"tien san giat", "Nguy cơ tiền sản giật trước mốc tuổi thai, tính từ huyết áp, siêu âm Doppler, PlGF… Kết quả "
                       "dạng 1:N — N càng lớn nguy cơ càng thấp; bác sĩ so với ngưỡng (thường 1:100) để quyết định "
                       "dự phòng."),
    (r"\bpap\b|thinprep|te bao hoc co tu cung|bethesda", "Xét nghiệm tế bào cổ tử cung tầm soát ung thư cổ tử cung, trả "
                                                     "lời theo hệ Bethesda. \"Không có tổn thương trong biểu mô hoặc "
                                                     "ác tính\" (NILM) là bình thường."),
    (r"soi dich am dao.*clue", "Tế bào \"clue\" (tế bào biểu mô phủ vi khuẩn) — có thì gợi ý viêm âm đạo do vi khuẩn."),
    (r"soi dich am dao.*\bnam\b", "Tìm nấm (thường là Candida) trong dịch âm đạo — có thì gợi ý viêm âm đạo do nấm."),
    (r"soi dich am dao.*trichomonas", "Tìm trùng roi Trichomonas — có thì là viêm âm đạo do trùng roi, lây qua đường "
                                      "tình dục, cần điều trị cả bạn tình."),
    (r"soi dich am dao", "Soi dịch âm đạo dưới kính hiển vi tìm nấm, trùng roi, vi khuẩn và tế bào viêm — giúp chẩn "
                         "đoán nguyên nhân viêm âm đạo."),
    # gan, dấu ấn khác
    (r"m2bpgi|mac-2", "Dấu ấn xơ hoá gan đo trong máu. Giúp ước lượng mức độ xơ hoá gan ở người viêm gan B, C hoặc gan "
                      "nhiễm mỡ mà không cần sinh thiết."),
    (r"bilirubin", "Sắc tố vàng sinh ra khi hồng cầu già bị phá huỷ, được gan xử lý và thải qua mật. Tăng gây vàng da — "
                   "do bệnh gan, tắc mật hoặc tan máu."),
    (r"^albumin\b", "Đạm chính trong máu, do gan sản xuất. Thấp khi suy dinh dưỡng, bệnh gan mạn hoặc mất đạm qua thận."),
    (r"protein toan phan|total protein", "Tổng lượng đạm trong máu (albumin và globulin). Phản ánh dinh dưỡng, chức "
                                         "năng gan và tình trạng viêm."),
    (r"ferritin", "Lượng sắt dự trữ trong cơ thể. Thấp là thiếu sắt; cao có thể do viêm, bệnh gan hoặc ứ sắt."),
    (r"\bsat huyet thanh\b|serum iron|^sat\b|^iron\b", "Lượng sắt lưu hành trong máu; dao động trong ngày, nên đọc "
                                                        "cùng ferritin."),
    (r"toc do (mau )?lang|mau lang|\besr\b", "Tốc độ lắng máu — tăng khi có viêm, nhiễm trùng hoặc thiếu máu; không chỉ "
                                             "ra nguyên nhân."),
    (r"nhom mau|\babo\b|\brh\b", "Nhóm máu hệ ABO và Rh — cần biết khi truyền máu, phẫu thuật, mang thai."),
    (r"\bcea\b", "Dấu ấn ung thư (hay dùng theo dõi ung thư đại trực tràng). Cũng tăng ở người hút thuốc, viêm; một "
                 "mình không dùng để chẩn đoán."),
    (r"ca ?19-9", "Dấu ấn ung thư (tuỵ, đường mật, dạ dày). Cũng tăng khi viêm tuỵ, tắc mật; một mình không dùng để "
                  "chẩn đoán."),
    (r"ca ?125", "Dấu ấn ung thư buồng trứng. Cũng tăng khi hành kinh, lạc nội mạc tử cung, viêm; một mình không dùng "
                 "để chẩn đoán."),
    (r"ca ?15-3", "Dấu ấn dùng theo dõi ung thư vú đã điều trị; không dùng để tầm soát."),
]
_PATTERNS = [(re.compile(p), t) for p, t in PATTERNS]


def about(o: dict) -> str | None:
    """Giải thích ngắn cho một bản ghi đã rút gọn (compact.observation), hoặc None nếu không có."""
    a = analytes.identify(o)
    if a and a.id in ABOUT:
        return ABOUT[a.id]
    name = fold(o.get("name"))
    code = o.get("code")
    if code in VITALS:
        return VITALS[code]
    if o.get("category") == "vital-signs":
        for pat, c in _VITAL_NAMES:
            if re.search(pat, name):
                return VITALS[c]
        return None
    for rx, text in _PATTERNS:
        if rx.search(name):
            return text + (_POST_BD if "sau dan phe quan" in name else "")
    return None


def about_key(key: str) -> str | None:
    """Giải thích theo khoá chỉ số chuẩn (analytes.key) — dùng khi chỉ có khoá, không có bản ghi."""
    return ABOUT.get(key) or VITALS.get(key)
