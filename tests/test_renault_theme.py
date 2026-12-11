# -*- coding: utf-8 -*-
"""Apple 设计系统（DESIGN.md）主题与静态资源回归测试。"""
from pathlib import Path

from app import app


ROOT = Path(__file__).resolve().parent.parent


def test_design_md_and_tokens_exist():
    design_md = ROOT / "DESIGN.md"
    tokens_css = ROOT / "static" / "design-tokens.css"
    assert design_md.exists(), "缺少仓库根目录 DESIGN.md"
    assert tokens_css.exists(), "缺少 static/design-tokens.css"
    tokens_text = tokens_css.read_text(encoding="utf-8")
    assert "--ap-color-primary-focus: #0071e3;" in tokens_text
    assert "--ap-color-canvas-parchment: #f5f5f7;" in tokens_text
    assert "--ap-radius-lg: 18px;" in tokens_text


def test_index_loads_apple_design_tokens():
    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/static/design-tokens.css" in html
    assert "--ap-color-primary-focus" in html
    assert "#ffed00" not in html

    tokens_resp = client.get("/static/design-tokens.css")
    assert tokens_resp.status_code == 200
    assert "#0071e3" in tokens_resp.get_data(as_text=True)

    assert "/static/home.css" in html
    assert 'data-module="home"' in html
    home_css = client.get("/static/home.css")
    assert home_css.status_code == 200
    assert ".home-poster" in home_css.get_data(as_text=True)

    assert "/static/hero-promo.jpg" in html
    hero_img = client.get("/static/hero-promo.jpg")
    assert hero_img.status_code == 200
    assert len(hero_img.data) > 10000
