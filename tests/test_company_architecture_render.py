from scripts.render_company_architecture import OUTPUT_PATH, render


def test_company_architecture_is_rendered_from_the_operating_model():
    expected = render()
    assert "__DEPARTMENTS__" not in expected
    assert "__PHASE_DETAILS__" not in expected
    assert "经营管理委员会" in expected
    assert "验收与返工" in expected
    assert "algorithm-engineer" in expected
    assert OUTPUT_PATH.exists()
    assert OUTPUT_PATH.read_text(encoding="utf-8") == expected
