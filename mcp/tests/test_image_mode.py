"""IMAGE_MODE: ảnh phiếu khám có được gửi lên AI đám mây không (tên biến chung với central-brain)."""
import pytest

from health_finwealth.errors import ExtractionError
from health_finwealth.vn_import import extract_ai, extract_local


@pytest.fixture
def keys(monkeypatch):
    for name in ("IMAGE_MODE", "VN_IMPORT_PROVIDER", "LOCAL_LLM_MODEL", "LOCAL_LLM_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-gia")
    monkeypatch.setenv("OPENROUTER_MODEL", "hang/model-tra-phi")
    monkeypatch.setenv("GEMINI_API_KEY", "gia")
    return monkeypatch


def local_up(monkeypatch, up: bool):
    monkeypatch.setattr(extract_local, "probe", lambda *a, **k: (up, "vlm-gia" if up else "", "" if up else "tắt"))


def test_bo_trong_giu_cach_cu(keys):
    local_up(keys, False)
    assert extract_ai.provider() == "openrouter"
    keys.setenv("LOCAL_LLM_MODEL", "vlm-gia")
    assert extract_ai.provider() == "local"


def test_local_khong_bao_gio_gui_anh_ra_ngoai(keys, tmp_path):
    local_up(keys, False)
    keys.setenv("IMAGE_MODE", "local")
    keys.setenv("VN_IMPORT_PROVIDER", "gemini")
    assert extract_ai.provider() == "local"
    opts = {o["id"]: o for o in extract_ai.providers()}
    assert not opts["openrouter"]["available"] and not opts["gemini"]["available"]
    assert "IMAGE_MODE" in opts["gemini"]["note"]
    with pytest.raises(ExtractionError, match="IMAGE_MODE=cloud"):
        extract_ai.extract([tmp_path / "phieu.jpg"], provider_id="gemini")


def test_local_khi_model_tren_may_tat_bao_ro_cach_doi(keys, tmp_path):
    keys.setenv("IMAGE_MODE", "local")

    def tat(*a, **k):
        raise ExtractionError("LM Studio chưa chạy")
    keys.setattr(extract_local, "extract", tat)
    with pytest.raises(ExtractionError, match="IMAGE_MODE=cloud / auto"):
        extract_ai.extract([tmp_path / "phieu.jpg"])


def test_cloud_dung_api_da_cau_hinh(keys):
    local_up(keys, True)
    keys.setenv("IMAGE_MODE", "cloud")
    assert extract_ai.provider() == "openrouter"
    keys.setenv("VN_IMPORT_PROVIDER", "gemini")
    assert extract_ai.provider() == "gemini"
    keys.setenv("VN_IMPORT_PROVIDER", "local")
    assert extract_ai.provider() == "local"


def test_auto_chon_theo_model_tren_may(keys, caplog):
    keys.setenv("IMAGE_MODE", "auto")
    local_up(keys, True)
    assert extract_ai.provider() == "local"
    local_up(keys, False)
    with caplog.at_level("INFO"):
        assert extract_ai.provider() == "openrouter"
    assert any("IMAGE_MODE=auto" in r.message for r in caplog.records)


def test_gia_tri_la_coi_nhu_local(keys):
    local_up(keys, False)
    keys.setenv("IMAGE_MODE", "dammay")
    assert extract_ai.provider() == "local"
