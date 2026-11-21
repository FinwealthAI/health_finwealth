"""Lỗi chung của Health Finwealth.

`AppError` = lỗi do DỮ LIỆU hoặc THAO TÁC của người dùng (không phải lỗi lập trình): thông điệp viết sẵn bằng tiếng Việt
để hiện nguyên văn. Mọi lối vào (giao diện web, MCP, dòng lệnh) bắt cùng một bộ `USER_ERRORS` rồi báo lại — không nơi
nào tự liệt kê riêng từng loại lỗi.
"""
from __future__ import annotations


class AppError(Exception):
    """Gốc của mọi lỗi báo được cho người dùng."""


class StoreError(AppError):
    """Kho hồ sơ: chưa gắn tài khoản, không có nguồn/bản ghi, không đủ quyền, file không đọc được."""


class DatabaseLocked(AppError):
    """DB mã hoá mà thiếu/sai khoá, hoặc có khoá mà thư viện SQLCipher chưa cài."""


class MemberNotFound(AppError, ValueError):
    """Không có (hoặc có nhiều) thành viên khớp tên/id đã cho."""


class ImportFailed(AppError, ValueError):
    """Nhập phiếu: bản nháp không hợp lệ, file không nhận, còn cảnh báo chặn…"""


class ExtractionError(AppError):
    """AI đọc phiếu lỗi (chưa cấu hình, không kết nối được, trả JSON sai lược đồ…)."""


class LoginError(AppError):
    """Sai tên đăng nhập / mật khẩu, hoặc tài khoản đang bị khoá."""


# ValueError: kiểm tra dữ liệu nhập ở các module nghiệp vụ (ngày sai dạng, thiếu trường…) cũng là lỗi người dùng.
USER_ERRORS: tuple[type[BaseException], ...] = (AppError, ValueError)
