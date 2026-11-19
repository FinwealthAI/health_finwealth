"""Kho hồ sơ của Health Finwealth.

Dữ liệu nằm cùng file SQLite với sổ bảo hiểm (ledger.DB_PATH; mã hoá SQLCipher khi có HF_DB_KEY):
  app_user       tài khoản đăng nhập (users.py)
  fhir_source    một lần tải bundle = một nguồn, tách theo tài khoản (owner)
  fhir_resource  bản ghi FHIR gốc (JSON) + sort_date / sort_title để sắp xếp, lọc

`LocalStore` (local.py) là MỘT kết nối DB theo tài khoản; web, MCP và trình nhập phiếu đều đi qua nó.
"""
