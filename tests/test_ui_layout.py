# -*- coding: utf-8 -*-
"""前端布局 / 组件交互回归测试。

这里锁定的是几类真实发生过的"组件显示不完整 / 点了没反应"缺陷，
改动前端时如果把它们改回去，这些断言会立刻失败：

1. 面板淡入动画依赖 opacity —— 浏览器节流动画时整页停在 opacity:0，看着像空白页。
2. renderFields 用全局 ``.fcard`` 选择器 —— 会选中步骤 3 的汇总卡（复选框是 .gchk），
   取到 null 后在绑定 onchange 时抛错，步骤 2 渲染中断。
3. 模块 init 在 sources.js 加载期用 ``typeof CL_init`` 判断 —— 那时 clean.js / calc.js /
   logs.js 还没加载，永远是 false，导致三个模块进入后列表从不渲染。
4. 汇总设置的标题 / 单选项 / 说明在窄容器里被压成竖排（flex 不换行、标题没有 nowrap）。
5. 运行历史表头用固定 180px + 1fr 列宽 —— 窄容器下 1fr 被压到 0，"数据源"竖排成三行。
6. 脱敏正则输入框过窄 —— 正则表达式被截断，看不出自己填了什么。
7. 清洗 / 计算 / 运行历史在接口失败时整块留白，没有任何提示。

只做静态断言，不依赖 MySQL 与运行中的服务，任何环境都能跑。
"""

from pathlib import Path
import re

BASE_DIR = Path(__file__).resolve().parent.parent
INDEX_HTML = BASE_DIR / "templates" / "index.html"
LOGS_CSS = BASE_DIR / "static" / "logs.css"
SOURCES_JS = BASE_DIR / "static" / "sources.js"
LOGS_JS = BASE_DIR / "static" / "logs.js"
ANALYSIS_JS = BASE_DIR / "static" / "analysis.js"


def _read(path: Path) -> str:
    assert path.exists(), f"文件不存在：{path}"
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 整页可见性


def test_panel_fade_animation_does_not_depend_on_opacity():
    """面板淡入只能做位移，不能靠 opacity —— 否则动画卡住时整页不可见。"""
    html = _read(INDEX_HTML)
    fade_block = html.split("@keyframes fade", 1)[1].split("}", 1)[0]
    assert "opacity" not in fade_block, "面板动画不要用 opacity，否则可能整页空白"


def test_page_head_is_flex_row():
    """模块页头要有 flex 布局，标题与右侧操作按钮才能同行。"""
    html = _read(INDEX_HTML)
    assert ".page-head{display:flex" in html.replace(" ", "")
    assert ".page-sub{" in html


# ---------------------------------------------------------------- 字段与脱敏


def test_render_fields_binds_only_field_grid_cards():
    """字段卡的点击 / 勾选事件只能绑定在 #fieldGrid 内，避免选中步骤 3 的汇总卡。"""
    html = _read(INDEX_HTML)
    assert 'document.querySelectorAll("#fieldGrid .fcard")' in html
    assert 'document.querySelectorAll(".fcard")' not in html


def test_regex_input_is_wide_enough():
    """正则输入框宽度足够显示完整正则（历史缺陷：172px 把正则截断）。"""
    html = _read(INDEX_HTML)
    line = [l for l in html.splitlines() if ".opt-extra input.re" in l][0]
    width = int(line.split("width:", 1)[1].split("px", 1)[0])
    assert width >= 240, f"正则输入框只有 {width}px，会把正则表达式截断"


def test_lab_title_wraps_without_squeezing():
    """.sub-block 的标题不能因为提示文字太长而被压成竖排。"""
    html = _read(INDEX_HTML)
    assert ".sub-block .lab{" in html
    block = html.split(".sub-block .lab{", 1)[1].split("}", 1)[0]
    assert "flex-wrap:wrap" in block
    assert ".sub-block .lab .lab-t{" in html
    title_block = html.split(".sub-block .lab .lab-t{", 1)[1].split("}", 1)[0]
    assert "white-space:nowrap" in title_block
    # 三处带提示的标题都要包 lab-t
    assert html.count('class="lab-t"') >= 3


# ---------------------------------------------------------------- 汇总设置


def test_sum_toggle_wraps_and_labels_do_not_squeeze():
    """汇总设置顶部的开关行要能换行，标题与单选项不能被压成竖排。"""
    html = _read(INDEX_HTML)
    block = html.split(".sum-toggle{", 1)[1].split("}", 1)[0]
    assert "flex-wrap:wrap" in block
    assert ".sum-toggle .sum-label{" in html
    label_block = html.split(".sum-toggle .sum-label{", 1)[1].split("}", 1)[0]
    assert "white-space:nowrap" in label_block


def test_summary_grid_falls_back_to_single_column():
    """汇总设置两栏在窄视口要退化成单列，否则右侧预览被压得只剩两百像素。"""
    html = _read(INDEX_HTML)
    assert ".sum-grid{" in html
    assert re.search(
        r"@media\s*\(max-width:1280px\)\s*\{\s*\.sum-grid\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\)",
        html,
    ), "汇总设置缺少窄屏单列回退"


def test_suffix_ai_suggest():
    """文件后缀要能按源文件名自动联想，且允许重新联想 / 留空。"""
    html = _read(INDEX_HTML)
    assert "function smartSuffix(name)" in html
    assert "if(n===4)ensureSuffix()" in html, "进入命名步骤时应自动联想后缀"
    assert "S.suffixAuto" in html, "需要区分自动联想值与用户手填值"
    assert "smartSuffix(j.filename)" in html, "上传文件后应按源文件名联想"
    assert 'id="bSuffixSmart"' in html and 'id="bSuffixClear"' in html
    # 日期统一成（MMDD），常见噪音（副本/(1)/导出）要去掉
    assert "副本" in html and "20\\d{2}" in html
    # 后缀尾部统一用"当日"日期（如 1116），文件名里的旧日期要被替换而不是叠加
    assert "function todayStamp()" in html
    assert 'base+"（"+todayStamp()+"）"' in html
    assert "if(!S.suffix||S.suffixAuto)" in html, "自动联想值每次进第 4 步要按当天重算"


def test_sum_fields_can_be_reordered():
    """汇总字段要能拖拽调顺序：pointer 拖拽 + 把手，松手后写回顺序并传给后端。"""
    html = _read(INDEX_HTML)
    assert "sumOrderDim" in html and "sumOrderNum" in html
    assert "function orderList(" in html and "function enableDragSort(" in html
    # 用 pointer 事件而不是 HTML5 drag：卡片大面积是 select，dragstart 会被控件吃掉
    assert 'container.addEventListener("pointerdown"' in html
    assert 'container.addEventListener("pointermove"' not in html  # 移动监听挂在 document 上
    assert "document.addEventListener(\"pointermove\"" in html
    assert 'class="grip"' in html, "字段卡/指标行缺少拖拽把手"
    # 拖拽结束后要把 DOM 顺序写回状态并重绘
    assert 'S[container.__sortKey]=items().map(x=>x.dataset.c)' in html
    # 拖动过程只显示插入指示线，松手才真正插入（避免整块卡片来回跳）
    assert "drop-before" in html and "drop-after" in html
    assert 'enableDragSort($("sumGroupGrid"),".gcard","sumOrderDim")' in html
    assert 'enableDragSort($("sumMetricBody"),"tr","sumOrderNum")' in html
    # 顺序必须随 summary 一起发给后端，否则预览与导出还是老顺序
    assert "order,sort_label:S.sortLabel" in html
    # ↑↓ 按钮已按用户反馈移除，避免两套排序入口并存
    assert 'class="ord"' not in html


def test_preview_header_is_sticky():
    """预览表头吸顶：纵向滚动时列名要一直可见（border-collapse 用内阴影补分隔线）。"""
    html = _read(INDEX_HTML)
    block = html.split("#pvThead th{", 1)[1].split("}", 1)[0]
    assert "position:sticky" in block
    assert "top:0" in block.replace(" ", "")
    assert "z-index:2" in block.replace(" ", "")


def test_excel_header_is_frozen():
    """导出的明细/汇总都要冻结首行，否则长表滚动后看不清列名。"""
    src = (BASE_DIR / "api" / "distribute.py").read_text(encoding="utf-8")
    assert 'ws.freeze_panes = "A2"' in src


# ---------------------------------------------------------------- 配置模板栏


def test_template_select_can_shrink():
    """模板栏下拉框要能收缩，否则删除按钮会被挤到第二行。"""
    html = _read(INDEX_HTML)
    line = [l for l in html.splitlines() if l.startswith(".tplbar select{")][0]
    assert "flex:1" in line and "max-width:240px" in line


# ---------------------------------------------------------------- 运行历史


def test_log_table_columns_are_shrinkable():
    """运行历史列宽不能再是固定 180px + 1fr，否则窄容器里表头文字竖排。"""
    css = _read(LOGS_CSS)
    header = css.split(".log-header {", 1)[1].split("}", 1)[0]
    assert "180px" not in header
    assert "minmax(0, 1fr)" in header
    assert "white-space: nowrap" in css
    assert ".log-pagination:empty" in css, "空分页容器不应留下一条空白占位条"


# ---------------------------------------------------------------- 空态与失败提示


def test_module_init_resolved_by_name_at_runtime():
    """模块 init 必须在点击时按名字解析，不能在加载期用 typeof 求值。"""
    js = _read(SOURCES_JS)
    assert 'initName: "LOG_init"' in js
    assert 'initName: "AN_init"' in js
    assert 'typeof window[cfg.initName] === "function"' in js


def test_warehouse_cards_use_unified_skeleton():
    """数据采集卡片统一骨架：2 关键统计 + 更多统计折叠 + 同步沉底，卡片高度一致。"""
    css = _read(BASE_DIR / "static" / "sources.css")
    flat = css.replace(" ", "")
    assert "grid-template-columns:repeat(2,1fr)" in flat, \
        "关键统计固定两列等宽，卡片高度才能一致"
    assert ".wh-more" in css and ".wh-more-body" in css, \
        "多余统计必须折叠，不能撑高卡片"
    assert ".wh-card-foot{margin-top:auto" in flat, \
        "同步信息必须沉底对齐"
    assert ".wh-sync-l2" in css and "text-overflow:ellipsis" in css, \
        "长文件名必须省略，不能换行撑高卡片"
    assert "align-items:stretch" in flat, \
        "网格必须 stretch 让同排卡片等高"

    js = _read(SOURCES_JS)
    assert "KEY_STATS" in js, "必须有每张卡的关键统计配置"
    assert 'while(primary.length < 2)' in js, "不足 2 个统计要补占位，保持骨架一致"
    assert '<details class="wh-more">' in js, "多余统计要渲染成可折叠区"


def test_topbar_is_single_title_and_sidebar_groups_are_short():
    """顶栏只留一个模块名（不重复侧栏品牌/分组），侧栏分组名精简。"""
    js = _read(SOURCES_JS)
    # MODULES 不再有 crumb 字段
    assert "crumb:" not in js, "模块配置不该再声明 crumb 前缀"
    assert 'crumb.textContent = ""' in js, "进入模块时应清空面包屑，只留模块名"
    html = _read(INDEX_HTML)
    assert '<div class="nav-title">数据与分析</div>' in html
    assert '<div class="nav-title">记录</div>' in html
    assert '<div class="nav-title">数据链路</div>' not in html, \
        "侧栏不该再用「数据链路」这种泛化分组名"


def test_page_subtitles_only_on_workbench():
    """副标题只在异常工作台保留一句操作提示，其余页面靠顶栏单标题，不再重复说明。"""
    html = _read(INDEX_HTML)
    subs = re.findall(r'<p class="page-sub">(.*?)</p>', html, re.S)
    assert len(subs) == 1, "只应保留 1 个 page-sub（异常工作台），实际 %d 个" % len(subs)
    text = re.sub(r"<[^>]+>", "", subs[0]).strip()
    assert "归属" in text and "确认" in text, "保留的应是异常工作台操作提示"
    jargon = ("data-converter", "ads_", "dws_", "dim_", "log_", "→过滤", "写库")
    for word in jargon:
        assert word not in text, "副标题暴露了技术标识 %s" % word


def test_intro_is_three_layers_with_collapsible_help():
    """分发首屏只保留 kicker + h1 + 按钮三层，长说明收进可展开帮助。"""
    html = _read(INDEX_HTML)
    intro = html.split('<section class="intro" id="intro">', 1)[1].split("</section>", 1)[0]
    assert "intro-lead" not in intro, "首屏不该直接铺一大段 lead"
    assert "intro-flow" not in intro, "流程条不该常驻首屏"
    assert "intro-note" not in intro, "note 不该常驻首屏"
    assert '<details class="intro-help">' in intro, "长说明应收进可展开的帮助"
    assert intro.count("<p") <= 2, "首屏文字块过多"

    css = html
    assert ".intro-help summary" in css and ".intro-help p" in css


def test_syncbar_uses_roomy_card_grid():
    """同步条改为留白卡片网格，不再把四项挤成一行。"""
    css = _read(BASE_DIR / "static" / "analysis.css")
    bar = css.split(".an-syncbar{", 1)[1].split("}", 1)[0]
    assert "grid-template-columns:repeat(auto-fit,minmax(200px,1fr))" in bar.replace(" ", ""), \
        "同步条应改为卡片网格"
    item = css.split(".an-syncbar .an-sync-item{", 1)[1].split("}", 1)[0]
    assert "padding:11px14px" in item.replace(" ", ""), "同步卡片需要内边距留白"


def test_exceptions_hides_technical_identifiers():
    """异常工作台用户可见文案不出现数据库表名等技术标识。"""
    js = _read(BASE_DIR / "static" / "exceptions.js")
    visible = [ln for ln in js.splitlines() if "<span" in ln and ("ftxt" in ln or "fn" in ln)]
    for ln in visible:
        assert "log_manual_override" not in ln, "表尾不该出现表名：%s" % ln


def test_sheet_toggle_preserves_wizard_config():
    """改子表选择不能清空第2/3步已填的字段/脱敏/拆分/汇总配置。

    真实事故：用户填完所有模块后回第1步改子表，再往后走发现全部忘光。
    根因是子表勾选处理器无条件调 initCfg()（那是给「载入新文件」用的全量重置）。
    修复为 reconcileCfg()：保留仍存在列的配置、补新列、清消失列；并加空选保护。
    """
    html = _read(INDEX_HTML)

    # 子表勾选必须走 reconcileCfg，而不是全量 initCfg
    toggle = html.split("document.querySelectorAll(\".sheet-opt\").forEach", 1)[1].split("});", 1)[0]
    assert "reconcileCfg()" in toggle, "子表勾选不能用 initCfg 全量重置配置"
    assert "initCfg()" not in toggle, "子表勾选调用了 initCfg，会清空第2/3步配置"

    # reconcileCfg 必须存在，且保留配置 + 空选保护
    fn = html.split("function reconcileCfg(){", 1)[1].split("\n}", 1)[0]
    assert "if(!cols.length)return" in fn, "空选保护：临时取消子表不能冲掉配置"
    assert "oldCfg[c]" in fn and "oldRole[c]" in fn, "要保留仍存在列的字段/脱敏/汇总配置"
    assert "S.split" in fn, "拆分列要按列是否还存在决定保留还是清空"


def test_task_lists_render_visible_error_when_api_fails():
    """运行历史接口失败时要给出可见提示，不能整块留白。"""
    js = _read(LOGS_JS)
    assert "renderLoadError" in js, "logs.js 缺少接口失败时的可见提示"
    assert "empty-state" in js, "logs.js 空态样式没有复用统一类"
    # 分析页接口失败也要有可见空态，不留白
    an_js = _read(ANALYSIS_JS)
    assert "an-empty" in an_js, "analysis.js 缺少空态占位"


# ---------------------------------------------------------------------------
# 顶栏全局刷新按钮（2026-12-28）：整页重载，重载后回到当前模块（替代 F5）
# ---------------------------------------------------------------------------
def test_topbar_has_global_refresh_button_and_refresh_js():
    html = _read(INDEX_HTML)
    topbar = html.split('<div class="topbar" id="topbar">', 1)[1].split('</div>\n\n    <section', 1)[0]
    assert 'id="btnRefresh"' in topbar, "顶栏右上角必须有全局刷新按钮"
    assert 'onclick="refreshCurrentModule()"' in topbar
    assert "整页重载" in topbar, "按钮提示应说明是整页重载"
    assert '/static/refresh.js' in html, "refresh.js 必须被页面加载"
    css = re.sub(r"\s+", "", html)
    assert ".top-refresh-btn" in css and ".topbar-right" in css


def test_refresh_js_does_full_page_reload_and_restores_current_module():
    rjs = _read(BASE_DIR / "static" / "refresh.js")
    assert "location.reload()" in rjs, "顶栏刷新必须整页重载（等同 F5）"
    assert "sessionStorage" in rjs, "重载前要记住当前模块，避免跳回数据分发首页"
    assert "goModule" in rjs, "重载后要回到刷新前的模块"
    for mod in ("sources", "quickentry", "audit", "distribute", "logs",
                "analysis", "exceptions", "desensitize"):
        assert ('"%s"' % mod) in rjs, "refresh.js 缺少模块 %s" % mod
    # 不再走旧的「各模块自己局部刷新」映射
    for stale in ("SRC_refresh", "QE_refresh", "AU_refresh", "DIST_refresh",
                  "AN_refresh", "DES_refresh", "REFRESH ="):
        assert stale not in rjs, "refresh.js 不应再引用旧的局部刷新钩子 %s" % stale


def test_internal_refresh_buttons_still_work_and_no_stale_topbar_hooks():
    """运行历史/异常工作台自己的刷新按钮保留；顶栏刷新不再依赖各模块钩子。"""
    assert "window.LOG_refresh" in _read(BASE_DIR / "static" / "logs.js")
    assert "window.EX_refresh" in _read(BASE_DIR / "static" / "exceptions.js")
    for rel in ("static/sources.js", "static/quickentry.js", "static/roster_audit.js",
                "static/analysis.js", "static/desensitize.js"):
        js = _read(BASE_DIR / rel)
        for name in ("SRC_refresh", "QE_refresh", "AU_refresh", "AN_refresh", "DES_refresh"):
            assert name not in js, "%s 仍残留旧顶栏钩子 %s" % (rel, name)
    assert "DIST_refresh" not in _read(INDEX_HTML)


def test_quickentry_page_shows_auto_ingest_status_and_edited_records_flow():
    """快速录入页：展示自动录入状态/卡住文件；确认时提交编辑后的 records（不是旧 new）。"""
    js = _read(BASE_DIR / "static" / "quickentry.js")
    assert "/api/quickentry/auto-status" in js
    assert "pending_files" in js
    assert "records: records" in js or "records:records" in js
    assert "need_confirm" in js
    for f in ("岗位编码", "门店编码"):
        assert f in js, "手动预览要显示并允许修改 %s" % f


def test_quickentry_inputs_are_all_editable():
    """人工核对必须能改任意识别字段（2026-12-28 前只有 MISSING 可编辑，其余被锁只读）。"""
    js = _read(BASE_DIR / "static" / "quickentry.js")
    assert "readonly" not in js, "新识别字段输入框不能再加 readonly"


def test_quickentry_inputs_are_all_editable():
    """人工核对必须能改任意识别字段（2026-12-28 前只有 MISSING 可编辑，其余被锁只读）。"""
    js = _read(BASE_DIR / "static" / "quickentry.js")
    assert "readonly" not in js, "新识别字段输入框不能再加 readonly"


def test_analysis_task_enabled_badge_never_wraps():
    """任务卡右上角「已启用/未启用」标签不能折成两行（2026-12-29 截图反馈）。"""
    css = _read(BASE_DIR / "static" / "analysis.css")
    seg = css.split(".an-task-tag{", 1)[1].split("}", 1)[0]
    assert "white-space:nowrap" in seg and "flex:none" in seg
