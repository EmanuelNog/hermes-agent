"""``image.render`` reads ``display.inline_images`` (and its cell budget) through the gateway's real
config loader."""

import pytest

from tui_gateway import methods_images, server

PIL = pytest.importorskip("PIL.Image")


def _call(params):
    response = server.handle_request({"id": "img", "method": "image.render", "params": params})
    assert "error" not in response, response
    return response["result"]


def _home(tmp_path, monkeypatch, display_yaml: str):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(f"display:\n{display_yaml}")
    monkeypatch.setattr(server, "_hermes_home", home)  # the launch home, bound at import


@pytest.mark.parametrize(("value", "expected"), [("off", "off"), ("unicode", "unicode")])
def test_config_yaml_inline_images_reaches_image_render(tmp_path, monkeypatch, value, expected):
    _home(tmp_path, monkeypatch, f"  inline_images: {value}\n")
    photo = tmp_path / "big.png"
    PIL.new("RGBA", (4096, 4096), (10, 20, 30, 255)).save(photo)

    result = _call({"path": str(photo), "cols": 5000, "rows": 5000})

    assert result["mode"] == expected
    if expected == "unicode":  # a preview, never the caller's own budget
        assert result["cols"] <= methods_images._MAX_PREVIEW_COLS
        assert result["rows"] <= methods_images._MAX_PREVIEW_ROWS


def test_the_configured_cell_budget_caps_a_larger_request(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "  inline_images: unicode\n  inline_image_max_cols: 20\n  inline_image_max_rows: 6\n")
    photo = tmp_path / "square.png"
    PIL.new("RGBA", (800, 800), (10, 20, 30, 255)).save(photo)

    result = _call({"path": str(photo), "cols": 5000, "rows": 5000})

    assert result["mode"] == "unicode"
    assert result["cols"] <= 20 and result["rows"] <= 6
    assert result["rows"] == 6  # the cap is what stopped it, not the image's own size


def test_a_budget_past_the_hard_ceiling_is_clamped_not_obeyed(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "  inline_images: unicode\n  inline_image_max_cols: 5000\n  inline_image_max_rows: 5000\n")
    photo = tmp_path / "big.png"
    PIL.new("RGBA", (4096, 4096), (10, 20, 30, 255)).save(photo)

    result = _call({"path": str(photo), "cols": 5000, "rows": 5000})

    assert result["cols"] <= methods_images._HARD_MAX_PREVIEW_COLS
    assert result["rows"] <= methods_images._HARD_MAX_PREVIEW_ROWS


def test_a_junk_budget_falls_back_to_the_default(tmp_path, monkeypatch):
    from agent.terminal_image import _grid_for

    _home(tmp_path, monkeypatch, "  inline_images: unicode\n  inline_image_max_cols: wide\n  inline_image_max_rows: 0\n")
    photo = tmp_path / "big.png"
    PIL.new("RGBA", (4096, 4096), (10, 20, 30, 255)).save(photo)

    result = _call({"path": str(photo), "cols": 5000, "rows": 5000})

    expected = _grid_for(4096, 4096, max_cols=methods_images._MAX_PREVIEW_COLS,
                         max_rows=methods_images._MAX_PREVIEW_ROWS)
    assert (result["cols"], result["rows"]) == expected

def test_quadrant_glyphs_ride_the_request_and_shape_the_cells(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, "  inline_images: unicode\n")
    photo = tmp_path / "photo.png"
    PIL.new("RGBA", (64, 64), (10, 20, 30, 255)).save(photo)

    quadrant = _call({"path": str(photo), "cols": 8, "rows": 4, "glyphs": "quadrant"})
    assert quadrant["mode"] == "unicode" and quadrant["glyphs"] == "quadrant"
    assert (quadrant["cols"], quadrant["rows"]) == (8, 4)
    cell = quadrant["cells"][0][0]
    assert len(cell) == 7 and 32 <= cell[0] <= 0x259F  # [codepoint, r,g,b, br,bg,bb]

    # A client that does not ask keeps the historical half-block cells: this is an additive
    # payload, not a swap, because an older desktop build paints `cells` as (top, bottom) pairs.
    half = _call({"path": str(photo), "cols": 8, "rows": 4})
    assert half.get("glyphs") is None
    assert len(half["cells"][0][0]) == 8
