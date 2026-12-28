# -*- coding: utf-8 -*-
"""Obsidian Slate 深空双色设计系统（DESIGN.md）主题与静态资源回归测试。"""
from pathlib import Path

from app import app


ROOT = Path(__file__).resolve().parent.parent


def test_design_md_and_tokens_exist():
    design_md = ROOT / "DESIGN.md"
    tokens_css = ROOT / "static" / "design-tokens.css"
    assert design_md.exists(), "缺少仓库根目录 DESIGN.md"
    assert tokens_css.exists(), "缺少 static/design-tokens.css"
    assert "Obsidian Slate" in design_md.read_text(encoding="utf-8")
    tokens_text = tokens_css.read_text(encoding="utf-8")
    assert "--obs-primary: #4f46e5;" in tokens_text
    assert "--obs-side-top: #0f172a;" in tokens_text
    assert "--ease-out: cubic-bezier(0.22, 1, 0.36, 1);" in tokens_text


def test_index_loads_obsidian_design_tokens():
    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/static/design-tokens.css" in html
    assert "--obs-primary" in html
    assert "#ffed00" not in html
    assert "demoModal" not in html

    tokens_resp = client.get("/static/design-tokens.css")
    assert tokens_resp.status_code == 200
    assert "#4f46e5" in tokens_resp.get_data(as_text=True)
    assert 'data-module="home"' not in html
    assert "/static/home.css" not in html
