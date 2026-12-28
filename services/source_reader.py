# -*- coding: utf-8 -*-
"""源 Excel 解析唯一入口（2026-12-28 阶段 1 收敛）。

在此之前，「员工花名册[新版本]」「健康顾问人事[在职/离职]」被 5 个地方各自解析：
govern_person.load_xlsx/read_base/read_hr、qwkh.load_roster、auto_ingest._roster_rows、
api/quickentry._roster_rows、data-converter server._read_hr_table。
列位置/列名/离职表两列反义等隐式约定散落各处，2026-12-24 已因口径漂移出过事故。

规则：读花名册、人事表的代码只准调用本模块；列名/sheet 名常量也只在本模块维护。
"""
from __future__ import annotations

from services.fast_excel import read_rows_fast

ROSTER_SHEET = "新版本"
HR_ON_SHEET = "在职"
HR_OFF_SHEET = "离职"

_ROSTER_COL_DEPT = "所在部门"
_ROSTER_COL_NAME = "员工姓名"
_ROSTER_COL_STORE = "门店编码"


def _txt(v) -> str:
    return "" if v is None else str(v).strip()


def read_sheet_rows(path: str, sheet: str) -> list:
    """读某 sheet 的原始行列表（第 1 行起，含表头）；sheet 不存在返回 []。"""
    try:
        return read_rows_fast(path, sheet, min_row=1) or []
    except Exception:
        return []


def read_sheet_dicts(path: str, sheet: str, header_row: int = 0) -> list[dict]:
    """读 sheet 为 [{列名: 值}]（表头在第 header_row+1 行，跳过整行全空）。"""
    raw = read_sheet_rows(path, sheet)
    if not raw or header_row >= len(raw):
        return []
    raw = raw[header_row:]
    hdr = [_txt(c) for c in raw[0]]
    out = []
    for row in raw[1:]:
        d = {h: (row[i] if i < len(row) else None) for i, h in enumerate(hdr) if h}
        if any(v not in (None, "") for v in d.values()):
            out.append(d)
    return out


# ---------------------------------------------------------------- 花名册 ----
def read_roster_rows(path: str, with_row_id: bool = False) -> list[dict]:
    """读 员工花名册[新版本] 的原始行 dict 列表（不跳过空行，保持历史行号）。

    with_row_id=True 时附带 `id` = Excel 行号（数据首行=2），与快速录入的 person_id 对齐。
    """
    raw = read_sheet_rows(path, ROSTER_SHEET)
    if not raw:
        return []
    hdr = list(raw[0])
    out = []
    for i, row in enumerate(raw[1:], start=2):
        d = {h: v for h, v in zip(hdr, row) if h}
        if with_row_id:
            d["id"] = i
        out.append(d)
    return out


def read_roster_dicts(path: str) -> list[dict]:
    """读 员工花名册[新版本] 为 [{列名: 值}]（表头去空白，跳过整行全空）——治理/核对用。"""
    return read_sheet_dicts(path, ROSTER_SHEET)


def read_roster_index(path: str) -> dict[str, list[tuple[str, str]]]:
    """读花名册 → {姓名: [(所在部门, 门店编码), ...]}（企微客户添加匹配用）。"""
    out: dict[str, list[tuple[str, str]]] = {}
    for r in read_roster_dicts(path):
        name = _txt(r.get(_ROSTER_COL_NAME))
        if not name:
            continue
        out.setdefault(name, []).append(
            (_txt(r.get(_ROSTER_COL_DEPT)), _txt(r.get(_ROSTER_COL_STORE))))
    return out


# ---------------------------------------------------------------- 人事表 ----
def read_hr_raw(path: str) -> dict[str, list[dict]]:
    """读人事表两个 sheet 的原始行：[{'在职': [...], '离职': [...]}]。

    注意：离职 sheet 的「促销员名称」列存编码、「促销员编码」列存姓名（历史两列反义），
    需要姓名/编码语义时请用 hr_index()，不要直接取这两列。
    """
    return {
        HR_ON_SHEET: read_sheet_dicts(path, HR_ON_SHEET),
        HR_OFF_SHEET: read_sheet_dicts(path, HR_OFF_SHEET),
    }


def hr_index(hr_path: str) -> tuple[dict[str, dict], dict[str, dict]]:
    """人事表 → (on_map, off_map)，键=手机号；值={姓名, 编码, 部门, 岗位, (离职时间)}。

    离职 sheet 的 促销员名称/促销员编码 两列反义已在这里统一纠正。
    """
    raw = read_hr_raw(hr_path)
    on_map: dict[str, dict] = {}
    for r in raw[HR_ON_SHEET]:
        p = _txt(r.get("手机号码"))
        if not p:
            continue
        on_map[p] = {
            "姓名": _txt(r.get("促销员名称")),
            "编码": _txt(r.get("促销员编码")),
            "部门": _txt(r.get("市场1")) or _txt(r.get("市场")),
            "岗位": _txt(r.get("岗位")),
        }
    off_map: dict[str, dict] = {}
    for r in raw[HR_OFF_SHEET]:
        p = _txt(r.get("手机号码"))
        if not p:
            continue
        off_map[p] = {
            "姓名": _txt(r.get("促销员编码")),   # 反的：这一列其实是姓名
            "编码": _txt(r.get("促销员名称")),   # 反的：这一列其实是编码
            "部门": _txt(r.get("市场1")),
            "岗位": _txt(r.get("岗位")),
            "离职时间": _txt(r.get("离职时间")),
        }
    return on_map, off_map
