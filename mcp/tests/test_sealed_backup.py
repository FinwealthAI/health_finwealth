"""Mã hoá file ngoài DB (ảnh/PDF phiếu gốc, bản nháp) bằng HF_DB_KEY; sao lưu hằng đêm (bản chụp DB mở thử bằng khoá,
file đã mã hoá, không kèm khoá); đổi khoá (DB + mọi file, làm tiếp được khi bị ngắt)."""
import hashlib
import json

import pytest
from starlette.testclient import TestClient

from health_finwealth import ledger, sealed
from health_finwealth.errors import DatabaseLocked
from health_finwealth.store import __main__ as store
from health_finwealth.store import users
from health_finwealth.vn_import import importer
from health_finwealth.vn_import.schema import ExtractedDocument, PatientOnDocument

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
KEY = "khoa-cu-" + "a" * 40


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """DB mã hoá + thư mục file gốc / bản nháp trong tmp; .env riêng; cổng web không có ai nghe."""
    monkeypatch.setenv("HF_DB_KEY", KEY)
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", "1")
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "data" / "family.db")
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    env_file = tmp_path / ".env"
    env_file.write_text(f"MCP_PORT=1\nHF_DB_KEY={KEY}\nGEMINI_API_KEY=\n")
    monkeypatch.setattr(store, "ENV_FILE", env_file)
    ledger._raw_keys.clear()
    ledger._schema_ready.clear()
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin")
    yield tmp_path
    ledger._raw_keys.clear()
    ledger._schema_ready.clear()


def draft_with_upload(owner="nha"):
    [img] = importer.save_uploads([("phiếu khám.png", PNG)])
    doc = ExtractedDocument(document_kind="khac", patient=PatientOnDocument(name="Nguyễn Văn Bình"))
    return img, importer.create_draft(doc, {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05"}, [img], mode="tay",
                                      owner=owner)


# ------------------------------------------------------------------ mã hoá file
def test_seal_round_trip_plain_passthrough_and_wrong_key(monkeypatch):
    monkeypatch.setenv("HF_DB_KEY", KEY)
    blob = sealed.seal(PNG)
    assert sealed.is_sealed(blob) and PNG not in blob and sealed.unseal(blob) == PNG
    assert sealed.seal(blob) == blob                                   # đã mã hoá thì không mã hoá chồng
    assert sealed.unseal(PNG) == PNG                                   # file cũ chưa mã hoá vẫn đọc được
    assert sealed.seal(PNG) != blob                                    # nonce ngẫu nhiên mỗi lần
    with pytest.raises(sealed.SealError, match="sai HF_DB_KEY"):
        sealed.unseal(blob, "khoa-khac-" + "b" * 40)
    monkeypatch.delenv("HF_DB_KEY")
    assert sealed.seal(PNG) == PNG                                     # không có khoá (máy thử) → ghi trần như DB
    with pytest.raises(sealed.SealError, match="chưa đặt HF_DB_KEY"):
        sealed.unseal(blob)
    assert sealed.fingerprint(KEY) == hashlib.sha256(KEY.encode()).hexdigest()[:8]
    assert sealed.file_key(KEY) != hashlib.sha256(KEY.encode()).digest()   # khoá file tách khỏi khoá gốc


def test_uploads_and_drafts_are_encrypted_on_disk_but_work_as_before(vault):
    img, draft = draft_with_upload()
    on_disk = img.read_bytes()
    assert sealed.is_sealed(on_disk) and PNG not in on_disk and sealed.read(img) == PNG
    raw = (importer.DRAFT_DIR / f"{draft['id']}.json").read_bytes()
    assert sealed.is_sealed(raw) and b"Nguy" not in raw                # tên người bệnh không nằm trần trên đĩa
    assert importer.load_draft(draft["id"], "nha")["member"]["name"] == "Nguyễn Văn Bình"
    assert importer._sha256([img]) == hashlib.sha256(PNG).hexdigest()  # nhận ra file đã nhập theo nội dung gốc
    assert importer.check_files([str(img)]) == [img.resolve()]
    old = importer.DRAFT_DIR / "cu.json"                               # bản nháp có từ trước khi mã hoá
    old.write_text(json.dumps({"id": "cu", "owner": "nha"}))
    assert importer._read_json(old)["id"] == "cu"


def test_web_serves_the_original_file_decrypted(vault):
    from tests.test_viewer_access import app
    _, draft = draft_with_upload()
    c = TestClient(app(), base_url="http://testserver")
    assert c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1"}, follow_redirects=False).status_code == 303
    r = c.get(f"/nhap-phieu/{draft['id']}/tep/0")
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    assert "inline" in r.headers["content-disposition"] and r.headers["x-content-type-options"] == "nosniff"


def test_seal_files_encrypts_what_was_left_plain(vault, capsys):
    files = ledger.DB_PATH.parent / "files" / "cu"
    files.mkdir(parents=True)
    (files / "a.jpg").write_bytes(b"\xff\xd8\xff" + b"anh cu" * 10)
    importer._ensure_dir()
    (importer.DRAFT_DIR / "committed" / "d1.json").write_text('{"id": "d1"}')
    store.main(["seal-files"])
    assert sealed.is_sealed((files / "a.jpg").read_bytes()) and sealed.read(files / "a.jpg").startswith(b"\xff\xd8\xff")
    assert sealed.is_sealed((importer.DRAFT_DIR / "committed" / "d1.json").read_bytes())
    store.main(["seal-files"])                                          # chạy lại: không đổi gì
    assert "mã hoá 0 file" in capsys.readouterr().out.splitlines()[-1]
    store.main(["key-info"])
    out = capsys.readouterr().out
    assert sealed.fingerprint(KEY) in out and "0 file chưa mã hoá" in out and KEY not in out


# ------------------------------------------------------------------ sao lưu hằng đêm
def test_backup_snapshot_opens_with_the_key_has_no_plain_files_and_keeps_n(vault, capsys):
    img, _ = draft_with_upload()
    plain = ledger.DB_PATH.parent / "files" / "cu" / "b.pdf"           # file trần còn sót: phải được mã hoá trước khi chép
    plain.parent.mkdir(parents=True)
    plain.write_bytes(b"%PDF-1.4 bi mat")
    out = vault / "bk"
    (out / "db").mkdir(parents=True)
    for i in range(3):                                                  # bản cũ hơn → bị bỏ khi quá --keep
        (out / "db" / f"family-2020010{i}-0000-kdeadbeef.db").write_bytes(b"x")
    store.main(["backup", "--dir", str(out), "--keep", "2"])
    line = capsys.readouterr().out.strip()
    assert " OK family-" in line and "mở thử bằng khoá" in line
    snaps = sorted((out / "db").glob("family-*.db"))
    assert len(snaps) == 2 and snaps[-1].name.endswith(f"-k{sealed.fingerprint(KEY)}.db")
    assert not snaps[-1].read_bytes().startswith(b"SQLite format 3")   # bản chụp mã hoá
    assert ledger.verify_copy(snaps[-1], KEY) >= 0
    with pytest.raises(DatabaseLocked):
        ledger.verify_copy(snaps[-1], "khoa-sai-" + "c" * 40)
    copied = [f for f in (out / "files").rglob("*") if f.is_file()] + [f for f in (out / "drafts").rglob("*") if f.is_file()]
    assert copied and all(sealed.is_sealed(f.read_bytes()) for f in copied)
    assert sealed.read(out / "files" / "cu" / "b.pdf") == b"%PDF-1.4 bi mat"
    assert not list(out.rglob(".env*"))                                 # không bao giờ kèm khoá
    assert all(d.stat().st_mode & 0o077 == 0 for d in [out, *out.rglob("*")])   # chỉ chủ đọc được (700 / 600)
    img.unlink()                                                        # file bị xoá ở máy chủ → bản sao đồng bộ cũng xoá
    store.main(["backup", "--dir", str(out), "--keep", "2"])
    assert not (out / "files" / img.parent.name / img.name).exists()


# ------------------------------------------------------------------ đổi khoá
def test_rekey_changes_db_and_every_file_and_keeps_a_snapshot_with_the_old_key(vault, capsys):
    img, draft = draft_with_upload()
    store.main(["rekey", "--generate", "--dir", str(vault / "bk")])
    out = capsys.readouterr().out
    env_lines = dict(l.split("=", 1) for l in (vault / ".env").read_text().splitlines())
    new = env_lines["HF_DB_KEY"]
    assert new != KEY and len(new) == 64 and env_lines["MCP_PORT"] == "1" and "GEMINI_API_KEY" in env_lines
    assert new not in out and sealed.fingerprint(new) in out and sealed.fingerprint(KEY) in out
    assert not (vault / ".env.rekey-pending").exists()
    assert ledger.verify_copy(ledger.DB_PATH, new) >= 0
    with pytest.raises(DatabaseLocked):
        ledger.verify_copy(ledger.DB_PATH, KEY)
    assert sealed.read(img, new) == PNG
    with pytest.raises(sealed.SealError):
        sealed.read(img, KEY)
    assert importer.load_draft(draft["id"], "nha")["id"] == draft["id"]   # app dùng khoá mới (đã nạp lại)
    [snap] = (vault / "bk" / "db").glob("pre-rekey-*.db")
    assert snap.name.endswith(f"-k{sealed.fingerprint(KEY)}.db") and ledger.verify_copy(snap, KEY) >= 0


def test_rekey_resumes_after_an_interruption_and_refuses_while_web_runs(vault, monkeypatch, capsys):
    img, _ = draft_with_upload()
    new = "khoa-moi-" + "d" * 40
    monkeypatch.setattr(store, "_web_running", lambda: True)
    with pytest.raises(SystemExit, match="Web đang chạy"):
        store.main(["rekey", "--generate"])
    monkeypatch.setattr(store, "_web_running", lambda: False)
    (vault / ".env.rekey-pending").write_text(new)                      # bị ngắt ngay sau khi đổi khoá DB
    ledger.rekey(new)
    store.main(["rekey", "--dir", str(vault / "bk")])
    out = capsys.readouterr().out
    assert "Tiếp tục" in out and "DB: đã ở khoá mới" in out
    assert "HF_DB_KEY=" + new in (vault / ".env").read_text() and sealed.read(img, new) == PNG
    assert not (vault / ".env.rekey-pending").exists()


def test_rekey_rejects_weak_or_same_key(vault, monkeypatch):
    import io
    for bad in ("ngan", KEY, "co khoang trang " + "x" * 30):
        monkeypatch.setattr("sys.stdin", io.StringIO(bad + "\n"))
        with pytest.raises(SystemExit, match="Khoá mới"):
            store.main(["rekey"])
    assert ledger.verify_copy(ledger.DB_PATH, KEY) >= 0                 # không đổi gì
