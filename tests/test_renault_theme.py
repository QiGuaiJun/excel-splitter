# -*- coding: utf-8 -*-
"""Renault 设计系统（DESIGN.md）主题与静态资源回归测试。"""
from pathlib import Path

from app import app


ROOT = Path(__file__).resolve().parent.parent


def test_design_md_and_tokens_exist():
    design_md = ROOT / "DESIGN.md"
    tokens_css = ROOT / "static" / "design-tokens.css"
    assert design_md.exists(), "缺少仓库根目录 DESIGN.md"
    assert tokens_css.exists(), "缺少 static/design-tokens.css"
    tokens_text = tokens_css.read_text(encoding="utf-8")
    assert "--rn-color-primary: #ffed00;" in tokens_text
    assert "--rn-color-surface-dark: #000000;" in tokens_text
    assert "--rn-radius-xs: 2px;" in tokens_text


def test_index_loads_renault_design_tokens():
    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/static/design-tokens.css" in html
    assert "--rn-color-primary" in html
    assert "#0071e3" not in html

    tokens_resp = client.get("/static/design-tokens.css")
    assert tokens_resp.status_code == 200
    assert "#ffed00" in tokens_resp.get_data(as_text=True)
