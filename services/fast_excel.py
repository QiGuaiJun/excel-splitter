# -*- coding: utf-8 -*-
"""高性能 Excel 读写引擎（Rust calamine 读 + xlsxwriter 流式单遍写）。

设计原则：
1. 读侧优先使用 python_calamine（Rust 解析器），读取速度比 openpyxl 快 20x-60x；
   未安装或遇异常时透明回退 openpyxl，不破坏任何环境兼容性。
2. 写侧优先使用 xlsxwriter constant_memory 流式模式，单遍写入数据、样式、底色
   并同步统计列宽（彻底消灭 openpyxl DOM 构建 + _autofit_ws 二次全表扫描）；
   未安装时回退 openpyxl。
3. 严格保持所有既有行为与格式约定：
   - 表头加粗、行高 22、首行冻结 (A2)
   - 汇总 Sheet 标签红色 (#FF0000)、末行（合计行）加粗
   - 脱敏列设为文本格式 (@)，避免手机号/身份证号科学计数法
   - 按行锚点与源表列位精确还原源表单元格底色
"""
import io
import math
from datetime import date, datetime

import pandas as pd

try:
    from python_calamine import CalamineWorkbook
    HAS_CALAMINE = True
except ImportError:
    CalamineWorkbook = None
    HAS_CALAMINE = False

try:
    import xlsxwriter
    HAS_XLSXWRITER = True
except ImportError:
    xlsxwriter = None
    HAS_XLSXWRITER = False


# ---------------------------------------------------------------------------
# 单元格值规范化（与 openpyxl 读出字符串语义对齐）
# ---------------------------------------------------------------------------
def _cell_to_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return ""
        # calamine 常把 Excel 里的整数数值返回为 float（如 100.0），
        # 与 openpyxl 返回 int("100") 对齐，避免单号/数量多出 ".0"
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return str(v)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    return str(v)


def _display_width(text: str) -> int:
    """估算单元格显示宽度（中文/宽字符按 2，ASCII 按 1）。"""
    if not text:
        return 0
    w = 0
    for line in text.split("\n"):
        lw = sum(2 if ord(ch) > 127 else 1 for ch in line)
        if lw > w:
            w = lw
    return w


# ---------------------------------------------------------------------------
# 高速读侧：python_calamine 优先
# ---------------------------------------------------------------------------
def open_calamine(path: str):
    """打开 CalamineWorkbook；不可用时返回 None。"""
    if not HAS_CALAMINE:
        return None
    try:
        return CalamineWorkbook.from_path(path)
    except Exception:
        return None


def calamine_sheet_to_df(cwb, name: str, nrows=None, with_layout: bool = False):
    """用 python_calamine 将单个子表读成字符串 DataFrame，语义与 _sheet_to_df 完全一致。"""
    raw_rows = cwb.get_sheet_by_name(name).to_python(skip_empty_area=False)
    if not raw_rows:
        return (pd.DataFrame(), {}) if with_layout else pd.DataFrame()

    header = raw_rows[0]
    keep_idx = [
        i for i, h in enumerate(header)
        if h is not None and _cell_to_str(h).strip() != ""
    ]
    if not keep_idx:
        return (pd.DataFrame(), {}) if with_layout else pd.DataFrame()

    cols = []
    col_pos = {}
    seen = {}
    for i in keep_idx:
        cname = _cell_to_str(header[i]).strip()
        if cname in seen:
            seen[cname] += 1
            cname = f"{cname}.{seen[cname]}"
        else:
            seen[cname] = 0
        cols.append(cname)
        col_pos[cname] = i + 1  # 源表 1-based 列号

    data = []
    excel_rows = []
    empty_streak = 0
    valid_count = 0
    max_ci = max(keep_idx)

    for idx_offset, row in enumerate(raw_rows[1:]):
        if not row:
            empty_streak += 1
            if empty_streak >= 100:
                break
            continue
        rlen = len(row)
        picked = []
        has_value = False
        if rlen > max_ci:
            for ci in keep_idx:
                sv = _cell_to_str(row[ci])
                if not has_value and sv.strip() != "":
                    has_value = True
                picked.append(sv)
        else:
            for ci in keep_idx:
                sv = _cell_to_str(row[ci]) if ci < rlen else ""
                if not has_value and sv.strip() != "":
                    has_value = True
                picked.append(sv)

        if not has_value:
            empty_streak += 1
            if empty_streak >= 100:
                break
            continue
        empty_streak = 0
        data.append(picked)
        excel_rows.append(idx_offset + 2)
        valid_count += 1
        if nrows is not None and valid_count >= nrows:
            break

    frame = pd.DataFrame(data, columns=cols)
    frame.index = excel_rows
    return (frame, col_pos) if with_layout else frame


def read_rows_fast(path: str, sheet_name: str, min_row: int = 1):
    """按行流式/快速读取原始值列表（供花名册、门店字典、企微源文件读取复用）。"""
    cwb = open_calamine(path)
    if cwb is not None:
        try:
            raw = cwb.get_sheet_by_name(sheet_name).to_python(skip_empty_area=False)
            start = max(0, min_row - 1)
            return raw[start:]
        except Exception:
            pass
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb[sheet_name]
        return list(ws.iter_rows(min_row=min_row, values_only=True))
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# 高速写侧：xlsxwriter constant_memory 单遍流式写盘
# ---------------------------------------------------------------------------
def _clean_scalar(v):
    tv = type(v)
    if tv is str:
        return v
    if v is None:
        return ""
    if tv is int or tv is bool:
        return v
    if tv is float:
        return "" if (math.isnan(v) or math.isinf(v)) else v
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return v


def write_split_workbook(
    fpath: str,
    detail_df,
    summary_df,
    keep_cols: list,
    mask_cols: set,
    fill_map: dict,
    row_keys: list,
    col_pos: dict,
    header_key=None,
    write_detail: bool = True,
    summary_tab_color: str = "FF0000",
) -> int:
    """用 xlsxwriter 流式写出单份拆分文件（明细 + 汇总），返回实际染色的单元格数。"""
    wb = xlsxwriter.Workbook(
        fpath,
        {
            "constant_memory": True,
            "strings_to_urls": False,
            "strings_to_numbers": False,
            "nan_inf_to_errors": True,
        },
    )
    fmt_cache = {}

    def _get_fmt(bold=False, text=False, bg=None):
        key = (bold, text, bg)
        f = fmt_cache.get(key)
        if f is None:
            props = {}
            if bold:
                props["bold"] = True
            if text:
                props["num_format"] = "@"
            if bg:
                props["bg_color"] = "#" + bg[-6:]
                props["pattern"] = 1
            f = wb.add_format(props)
            fmt_cache[key] = f
        return f

    painted = 0
    try:
        if write_detail and detail_df is not None:
            ws = wb.add_worksheet("明细")
            ws.freeze_panes(1, 0)
            ws.set_row(0, 22)

            ncols = len(keep_cols)
            is_mask = [c in mask_cols for c in keep_cols]
            widths = [max(9, _display_width(str(c)) + 3) for c in keep_cols]

            # 预计算每张源表对应的列位映射列表，避免内层循环做字典查找
            hdr_colors = (fill_map.get(header_key) or {}) if (fill_map and header_key) else {}
            hdr_pos = (col_pos.get(header_key[0]) or {}) if header_key else {}

            # 写表头（第 0 行）
            for j, cname in enumerate(keep_cols):
                idx = hdr_pos.get(cname)
                bg = hdr_colors.get(idx) if idx else None
                if bg:
                    painted += 1
                ws.write_string(0, j, str(cname), _get_fmt(bold=True, text=is_mask[j], bg=bg))

            # 预建 sheet_name -> [col_idx_in_source or None, ...]
            sheet_col_idx = {}
            if fill_map:
                for sname, smap in (col_pos or {}).items():
                    sheet_col_idx[sname] = [smap.get(c) for c in keep_cols]

            # 写数据行（单遍流式写入 + 前 400 行同步估算列宽）
            plain_text_fmt = _get_fmt(text=True)
            rows_iter = detail_df.itertuples(index=False, name=None)
            has_fills = bool(fill_map and row_keys)

            for r_idx, row_vals in enumerate(rows_iter):
                out_r = r_idx + 1
                row_colors = None
                sc_list = None
                if has_fills and r_idx < len(row_keys):
                    rk = row_keys[r_idx]
                    row_colors = fill_map.get(rk)
                    if row_colors:
                        sc_list = sheet_col_idx.get(rk[0])

                sample_w = r_idx < 400
                if not row_colors:
                    for j, raw_v in enumerate(row_vals):
                        v = _clean_scalar(raw_v)
                        if sample_w and v != "":
                            w = _display_width(str(v)) + 3
                            if w > widths[j]:
                                widths[j] = w
                        if is_mask[j]:
                            ws.write_string(out_r, j, str(v), plain_text_fmt)
                        elif isinstance(v, str):
                            ws.write_string(out_r, j, v)
                        else:
                            ws.write(out_r, j, v)
                else:
                    for j, raw_v in enumerate(row_vals):
                        v = _clean_scalar(raw_v)
                        if sample_w and v != "":
                            w = _display_width(str(v)) + 3
                            if w > widths[j]:
                                widths[j] = w
                        s_col = sc_list[j] if sc_list else None
                        bg = row_colors.get(s_col) if s_col else None
                        if bg:
                            painted += 1
                            fmt = _get_fmt(text=is_mask[j], bg=bg)
                            if is_mask[j] or isinstance(v, str):
                                ws.write_string(out_r, j, str(v), fmt)
                            else:
                                ws.write(out_r, j, v, fmt)
                        else:
                            if is_mask[j]:
                                ws.write_string(out_r, j, str(v), plain_text_fmt)
                            elif isinstance(v, str):
                                ws.write_string(out_r, j, v)
                            else:
                                ws.write(out_r, j, v)

            for j in range(ncols):
                ws.set_column(j, j, min(max(widths[j], 9), 52))

        if summary_df is not None:
            ws_sum = wb.add_worksheet("汇总")
            ws_sum.set_tab_color("#" + summary_tab_color[-6:])
            ws_sum.freeze_panes(1, 0)
            ws_sum.set_row(0, 22)

            s_cols = [str(c) for c in summary_df.columns]
            s_widths = [max(9, _display_width(c) + 3) for c in s_cols]
            bold_fmt = _get_fmt(bold=True)
            for j, cname in enumerate(s_cols):
                ws_sum.write_string(0, j, cname, bold_fmt)

            nrows_sum = len(summary_df)
            for r_idx, row_vals in enumerate(summary_df.itertuples(index=False, name=None)):
                out_r = r_idx + 1
                is_last = (r_idx == nrows_sum - 1) and nrows_sum >= 1
                fmt = bold_fmt if is_last else None
                sample_w = r_idx < 400
                for j, raw_v in enumerate(row_vals):
                    v = _clean_scalar(raw_v)
                    if sample_w and v != "":
                        w = _display_width(str(v)) + 3
                        if w > s_widths[j]:
                            s_widths[j] = w
                    if fmt is not None:
                        ws_sum.write(out_r, j, v, fmt)
                    else:
                        ws_sum.write(out_r, j, v)

            for j in range(len(s_cols)):
                ws_sum.set_column(j, j, min(max(s_widths[j], 9), 52))
    finally:
        wb.close()

    return painted


def write_multi_sheet_buffer(sheets: list, keep: list) -> io.BytesIO:
    """用 xlsxwriter 流式将多市场 (sheet_name, detail_rows, summary_df) 写入内存 BytesIO。"""
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(
        buf,
        {
            "in_memory": True,
            "constant_memory": True,
            "strings_to_urls": False,
            "strings_to_numbers": False,
            "nan_inf_to_errors": True,
        },
    )
    bold = wb.add_format({"bold": True})
    try:
        for name, detail, summary in sheets:
            ws = wb.add_worksheet(name)
            ws.write_row(0, 0, keep, bold)
            r = 1
            for row in detail:
                ws.write_row(r, 0, [row.get(c, "") for c in keep])
                r += 1
            if summary is not None and len(summary) > 0:
                r += 1  # 空一行
                s_cols = list(summary.columns)
                ws.write_row(r, 0, s_cols, bold)
                r += 1
                for srow in summary.itertuples(index=False, name=None):
                    ws.write_row(r, 0, [_clean_scalar(v) for v in srow])
                    r += 1
    finally:
        wb.close()
    buf.seek(0)
    return buf
