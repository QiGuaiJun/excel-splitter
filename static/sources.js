// -*- coding: utf-8 -*-
/* 数据源管理中心 · 前端逻辑 */
(function(){
  "use strict";

  const SRC = {
    categories: [],
    sources: [],
    stats: {total:0, ready:0, pending:0, error:0},
    curCat: null,
    keyword: "",
    addChannel: "excel",
    view: "overview",
    page: 1,
    pageSize: 20,
    pagination: null,
  };

  const $ = id => document.getElementById(id);
  const esc = s => String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  /* ---------- toast ---------- */
  function toast(msg, type){
    const t = document.createElement("div");
    t.className = "toast " + (type||"");
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(()=>{ t.style.opacity="0"; t.style.transition="opacity .3s"; }, 2200);
    setTimeout(()=>t.remove(), 2600);
  }

  /* ---------- 弹窗（oil-motion-effect 焦点归还 + 背景滚锁 + Esc 关闭） ---------- */
  let _lastModalTrigger = null;
  function showModal(id){
    const el = $(id);
    if(!el) return;
    _lastModalTrigger = document.activeElement;
    el.classList.add("show");
    document.body.style.overflow = "hidden";
    const target = el.querySelector("input:not([disabled]),button:not([disabled]),select:not([disabled]),[tabindex]");
    if(target && typeof target.focus === "function"){
      requestAnimationFrame(() => { try { target.focus(); } catch(_){} });
    }
  }
  function hideModal(id){
    const el = $(id);
    if(!el) return;
    el.classList.remove("show");
    if(!document.querySelector(".modal-mask.show")){
      document.body.style.overflow = "";
      if(_lastModalTrigger && typeof _lastModalTrigger.focus === "function"){
        try { _lastModalTrigger.focus(); } catch(_){}
        _lastModalTrigger = null;
      }
    }
  }
  function closeModalOnMask(e){
    if(e.target.classList.contains("modal-mask")) hideModal(e.target.id);
  }
  document.addEventListener("keydown", e => {
    if(e.key === "Escape"){
      const open = document.querySelectorAll(".modal-mask.show");
      if(open.length) hideModal(open[open.length - 1].id);
    }
  });

  /* ---------- 模块切换（数据驱动） ---------- */
  // 模块元数据：每个模块声明自己的面包屑 / 标题 / 上一步下一步可见性 / 进入时调用哪个 init
  // 注意：initName 用字符串惰性解析 —— 本文件先于 clean.js / calc.js / logs.js 加载，
  // 直接写 typeof CL_init === "function" 会在加载期恒为 false，导致模块永不初始化。
  const MODULES = {
    sources:    { crumb: "数据采集", title: "数据源状态", navId: "navSources",
                  initFn: () => loadWarehouseSources(), initName: null, showStepNav: false },
    quickentry: { crumb: "数据采集", title: "快速录入", navId: "navSources",
                  initFn: null, initName: "QE_init",     showStepNav: false },
    audit:      { crumb: "数据采集", title: "变更记录", navId: "navSources",
                  initFn: null, initName: "AU_init",     showStepNav: false },
    distribute: { crumb: "",         title: "数据分发", navId: "navDistribute",
                  initFn: null, initName: null, showStepNav: true  },
    logs:       { crumb: "",         title: "运行历史", navId: "navLogs",
                  initFn: null, initName: "LOG_init",    showStepNav: false },
    analysis:   { crumb: "",         title: "分析清单", navId: "navAnalysis",
                  initFn: null, initName: "AN_init",     showStepNav: false },
    exceptions: { crumb: "",         title: "异常工作台", navId: "navExceptions",
                  initFn: null, initName: "EX_init",     showStepNav: false },
    desensitize:{ crumb: "",         title: "全表脱敏", navId: "navDesensitize",
                  initFn: null, initName: "DES_init",    showStepNav: false },
  };
  // 数据采集子菜单（数据源状态 / 快速录入 / 变更记录）
  const COLLECT_SUB = [
    {mod:"sources",    t:"数据源状态"},
    {mod:"quickentry", t:"快速录入"},
    {mod:"audit",      t:"变更记录"},
  ];

  window.goModule = function(mod){
    if(typeof currentModule !== "undefined") currentModule = mod;

    // 隐藏所有面板
    document.querySelectorAll(".panel").forEach(p=>p.classList.remove("show"));

    const cfg = MODULES[mod];
    if(cfg){
      // 显示当前模块面板
      const panel = document.querySelector(`[data-module="${mod}"]`);
      if(panel) panel.classList.add("show");
      // 顶栏只留模块名一个主标题；面包屑留空（分发向导选中文件后会自己填 STEP n/6）
      const crumb = $("crumb"), title = $("title");
      if(crumb) crumb.textContent = cfg.crumb || "";
      if(title) title.textContent = cfg.title;
      // 配置模板栏：仅分发模块显示
      const tplbar = $("tplbar");
      if(tplbar) tplbar.style.display = (mod === "distribute") ? "flex" : "none";
      // 上一步/下一步：仅分发模块需要
      const prev = $("btnPrev"), next = $("btnNext");
      if(prev) prev.style.visibility = cfg.showStepNav ? "visible" : "hidden";
      if(next) next.style.display = cfg.showStepNav ? "" : "none";
      // 调用模块自己的 init 函数（如果声明了）
      const initFn = (typeof cfg.initFn === "function")
        ? cfg.initFn
        : (cfg.initName && typeof window[cfg.initName] === "function" ? window[cfg.initName] : null);
      if(typeof initFn === "function") initFn();
    }

    // 导航高亮
    document.querySelectorAll(".nav-item").forEach(el=>el.classList.remove("active"));
    if(mod !== "distribute"){
      document.querySelectorAll("#distSubSteps .sub-step").forEach(el=>el.classList.remove("active"));
    }
    if(cfg && cfg.navId){
      $(cfg.navId)?.classList.add("active");
    }
    // 数据采集子菜单：进入其任一子页时展开并高亮
    if(["sources","quickentry","audit"].indexOf(mod) >= 0){
      const sub = $("collectSubSteps"), arrow = $("collectArrow"), item = $("navSources");
      if(sub && sub.classList.contains("collapsed")){
        sub.classList.remove("collapsed"); item?.classList.remove("collapsed");
        if(arrow) arrow.textContent = "▾";
      }
      renderCollectSub();
    }
    if(typeof updateIntro === "function") updateIntro();
  };
  window.goSources = function(){ goModule("sources"); };

  /* 数据采集子菜单渲染 + 展开/折叠 */
  function renderCollectSub(){
    const sub = $("collectSubSteps");
    if(!sub) return;
    sub.innerHTML = COLLECT_SUB.map(s =>
      `<div class="sub-step ${currentModule===s.mod?'active':''}" data-collect="${s.mod}"><span class="t">${s.t}</span></div>`
    ).join("");
    sub.querySelectorAll("[data-collect]").forEach(el=>{
      el.onclick = ()=>goModule(el.dataset.collect);
    });
  }
  window.toggleCollect = function(){
    const sub = $("collectSubSteps"), arrow = $("collectArrow"), item = $("navSources");
    if(!sub) return;
    if(sub.classList.contains("collapsed")){
      sub.classList.remove("collapsed"); item.classList.remove("collapsed");
      if(arrow) arrow.textContent = "▾";
    } else {
      sub.classList.add("collapsed"); item.classList.add("collapsed");
      if(arrow) arrow.textContent = "▸";
    }
  };

  /* 分发模块展开/折叠 */
  window.toggleDistribute = function(){
    const sub = $("distSubSteps"), arrow = $("distArrow"), item = $("navDistribute");
    if(sub.classList.contains("collapsed")){
      sub.classList.remove("collapsed"); item.classList.remove("collapsed");
      if(arrow) arrow.textContent = "▾";
    } else {
      sub.classList.add("collapsed"); item.classList.add("collapsed");
      if(arrow) arrow.textContent = "▸";
    }
    if(typeof currentModule !== "undefined" && currentModule !== "distribute" && typeof goStep === "function"){
      goStep(1);
    }
  };

  /* ---------- 加载 ---------- */
  /* ---------- 数仓数据源展示（数据采集页） ---------- */
  async function loadWarehouseSources(){
    const wrap = $("srcPanelWrap");
    if(!wrap) return;
    wrap.innerHTML = `<div class="wh-loading"><span class="spinner"></span> 正在读取数仓数据源…</div>`;
    try{
      const r = await fetch("/api/analysis/sources-overview");
      const j = await r.json();
      if(!j.ok) throw new Error(j.msg || "读取失败");
      renderWarehouseSources(j.data || [], j.monitor_alive);
    }catch(e){
      wrap.innerHTML = `<div class="empty-state"><div class="big"><svg width="36" height="36" viewBox="0 0 24 24" fill="none"><path d="M12 4l9 16H3L12 4zM12 10v4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><circle cx="12" cy="17" r="1" fill="currentColor"/></svg></div>读取数仓数据源失败：${esc(e.message)}<br><span style="font-size:12px;color:var(--faint)">请确认 data-converter 监测服务正在运行</span></div>`;
    }
  }

  const _SVG = (p) => `<svg width="20" height="20" viewBox="0 0 24 24" fill="none">${p}</svg>`;
  const _IC = {
    users: _SVG('<circle cx="9.5" cy="7.5" r="3.6" fill="#fff" fill-opacity=".28" stroke="#fff" stroke-width="1.6"/><path d="M3 20c0-3.2 2.9-5.5 6.5-5.5S16 16.8 16 20" fill="#fff" fill-opacity=".2" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/><circle cx="17" cy="9" r="2.4" fill="#fff" fill-opacity=".4"/><path d="M17.5 14.5c2 .4 3.5 1.8 3.5 4" stroke="#fff" stroke-width="1.5" stroke-linecap="round" stroke-opacity=".8"/>'),
    tag: _SVG('<path d="M20.2 13.2l-7 7a2 2 0 01-2.8 0L3 12.8V4a1 1 0 011-1h8.8l7.4 7.4a2 2 0 010 2.8z" fill="#fff" fill-opacity=".24" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/><circle cx="8" cy="8" r="1.5" fill="#fff"/>'),
    receipt: _SVG('<path d="M5 3v18l2.3-1.2L9.7 21l2.3-1.2 2.3 1.2 2.4-1.2L19 21V3l-2.3 1.2L14.3 3 12 4.2 9.7 3 7.3 4.2 5 3z" fill="#fff" fill-opacity=".22" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/><path d="M8.5 9h7M8.5 12.5h7M8.5 16h4.5" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/>'),
    cart: _SVG('<path d="M6.2 7h15l-1.6 7.5a2 2 0 01-2 1.6H9.3a2 2 0 01-2-1.6L5.5 4H3" fill="#fff" fill-opacity=".22" stroke="#fff" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><circle cx="9.5" cy="19.5" r="1.6" fill="#fff"/><circle cx="17.5" cy="19.5" r="1.6" fill="#fff"/>'),
    chat: _SVG('<path d="M4 6.5A3.5 3.5 0 017.5 3h9A3.5 3.5 0 0120 6.5v6A3.5 3.5 0 0116.5 16H10l-4.2 3.2A.8.8 0 014.5 18.5V16A3.5 3.5 0 014 14.2v-7.7z" fill="#fff" fill-opacity=".22" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/><circle cx="9.2" cy="9.5" r="1.15" fill="#fff"/><circle cx="12.5" cy="9.5" r="1.15" fill="#fff"/><circle cx="15.8" cy="9.5" r="1.15" fill="#fff"/>'),
    chart: _SVG('<rect x="4" y="13" width="4" height="7" rx="1.2" fill="#fff" fill-opacity=".45"/><rect x="10" y="8.5" width="4" height="11.5" rx="1.2" fill="#fff" fill-opacity=".75"/><rect x="16" y="4.5" width="4" height="15.5" rx="1.2" fill="#fff"/>'),
    link: _SVG('<circle cx="6.5" cy="12" r="3" fill="#fff" fill-opacity=".28" stroke="#fff" stroke-width="1.6"/><circle cx="17.5" cy="6.5" r="2.6" fill="#fff" fill-opacity=".28" stroke="#fff" stroke-width="1.6"/><circle cx="17.5" cy="17.5" r="2.6" fill="#fff" fill-opacity=".28" stroke="#fff" stroke-width="1.6"/><path d="M9.2 10.6l5.6-2.8M9.2 13.4l5.6 2.8" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/>'),
    filter: _SVG('<path d="M21 4H3l7 8.5V19l4 1.8v-8.3L21 4z" fill="#fff" fill-opacity=".24" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/>'),
    phone: _SVG('<rect x="6" y="2.5" width="12" height="19" rx="2.6" fill="#fff" fill-opacity=".22" stroke="#fff" stroke-width="1.6"/><circle cx="12" cy="17.8" r="1.1" fill="#fff"/>'),
    file: _SVG('<path d="M14 2.5H6.5a2 2 0 00-2 2v15a2 2 0 002 2h11a2 2 0 002-2V8l-5.5-5.5z" fill="#fff" fill-opacity=".22" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/><path d="M14 2.5V8h5.5M8.5 13h7M8.5 16.5h4.5" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/>'),
    folderEmpty: '<svg width="36" height="36" viewBox="0 0 24 24" fill="none"><path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z" fill="currentColor" fill-opacity=".1" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>',
  };

  function renderWarehouseSources(rows, monitorAlive){
    const wrap = $("srcPanelWrap");
    if(!wrap) return;
    if(!rows.length){
      wrap.innerHTML = `<div class="empty-state"><div class="big">${_IC.folderEmpty}</div>暂无数据源</div>`;
      return;
    }
    const ICONS = {"dim_person":_IC.users,"dim_roster":_IC.users,"dim_goods_dict":_IC.tag,"dim_ticket":_IC.receipt,"ods_youzan_order":_IC.cart,"ads_qw_contact":_IC.chat};
    // 每张卡的固定骨架：2 个关键统计（短数值），其余收进「更多统计」；长值一律折叠
    const KEY_STATS = {
      "dim_person": ["在职","离职"],
      "dim_goods_dict": ["一级分类数"],
      "dim_ticket": ["唯一手机号"],
      "ods_youzan_order": ["已完成","待发货"],
      "ads_qw_contact": ["匹配成功","未找到"],
    };
    const isLong = v => { const s=String(v??""); return s.includes("~") || s.length>9; };
    const cards = rows.map(r=>{
      const all = r.统计 || [];
      const keys = KEY_STATS[r.表名] || [];
      const primary = keys.map(k=>all.find(s=>s.k===k)).filter(Boolean);
      while(primary.length < 2) primary.push({k:"—", v:"—"});
      const primaryHtml = primary.slice(0,2).map(s=>
        s.k === "—"
          ? `<div class="wh-stat empty"><div class="n">—</div></div>`
          : `<div class="wh-stat"><div class="n">${esc(String(s.v??""))}</div><div class="l">${esc(s.k)}</div></div>`).join("");
      // 折叠区放剩余统计（含时间范围等长值），用「标签 值」一行一条
      const rest = all.filter(s=>!keys.includes(s.k));
      const moreHtml = rest.length
        ? `<details class="wh-more"><summary>更多统计（${rest.length}）</summary><div class="wh-more-body">${
            rest.map(s=>`<div class="wh-more-row"><span>${esc(s.k)}</span><b>${esc(String(s.v??""))}</b></div>`).join("")
          }</div></details>`
        : "";
      const sync = r.同步;
      const tm = s => { const t = String(s||""); return t.length > 16 ? t.slice(5,16) : t; };
      // 人员主档同时由「员工花名册 + 人事表」驱动：明细行把两份源的最新检测都摆出来，
      // 避免更新人事表后只看到花名册时间 → 误以为人事表检测没生效（2026-12-25）。
      const dm = r.同步明细;
      const dmLine = dm ? `<span class="wh-sync-l2">${["花名册","人事表"].map(k=>{
          const x = dm[k];
          return x ? `${esc(k)} ${esc(tm(x.created_at))} ${esc(x.状态||"—")}` : `${esc(k)} 未同步`;
        }).join(" · ")}</span>` : "";
      const dmTitle = dm ? ["花名册","人事表"].map(k=>{
          const x = dm[k];
          return `${k}：${x ? (x.文件名||"—") + "（" + (x.行数??0) + " 行）" : "暂无同步"}`;
        }).join(" / ") : "";
      let syncHtml;
      if(sync && sync.状态 === "待治理"){
        syncHtml = `<div class="wh-sync warn" title="文件已变更，但人员主档由治理流程维护，不会自动写库">
          <span class="wh-sync-l1"><span class="dot"></span>文件已变更，待重新治理${sync.维度类型==="人事表"?" · 人事表":""}</span>
          <span class="wh-sync-l2">${esc(tm(sync.created_at))}</span>${dmLine}</div>`;
      } else if(sync && sync.状态 === "待处理"){
        syncHtml = `<div class="wh-sync warn" title="文件已变更，后台将自动跑企微客户添加并入库">
          <span class="wh-sync-l1"><span class="dot"></span>文件已变更，待自动处理</span>
          <span class="wh-sync-l2">${esc(tm(sync.created_at))}</span></div>`;
      } else if(sync){
        const srcTag = dm && sync.维度类型 ? ` · ${esc(sync.维度类型)}` : "";
        syncHtml = `<div class="wh-sync ${sync.状态==="成功"?"ok":"err"}"${dmTitle?` title="${esc(dmTitle)}"`:""}>
          <span class="wh-sync-l1"><span class="dot"></span>最近同步${srcTag} · ${esc(sync.状态||"—")} · ${esc(tm(sync.created_at))}</span>
          <span class="wh-sync-l2">${esc(sync.文件名||"—")}（${sync.行数??0} 行）</span>${dmLine}</div>`;
      } else {
        syncHtml = `<div class="wh-sync"><span class="wh-sync-l1"><span class="dot"></span>尚无同步记录</span></div>`;
      }
      const latest = r.最新日期 && r.最新日期 !== "—"
        ? `<div class="wh-latest">数据更新至 <b>${esc(r.最新日期)}</b></div>`
        : `<div class="wh-latest muted">数据更新至 —</div>`;
      return `
      <div class="wh-card">
        <div class="wh-head">
          <div class="wh-icon">${ICONS[r.表名]||_IC.file}</div>
          <div class="wh-name">${esc(r.名称)}</div>
          <span class="wh-tbl">${esc(r.表名)}</span>
        </div>
        <div class="wh-count">${r.行数??0} <span class="u">行</span></div>
        ${latest}
        <div class="wh-stats">${primaryHtml}</div>
        ${moreHtml}
        <div class="wh-card-foot">${syncHtml}</div>
      </div>`;
    }).join("");
    const banner = monitorAlive === false
      ? `<div class="wh-monitor-warn">数据源监测服务（data-converter 51978）未运行：源文件变更不会被自动检测，下方是最后一次同步的结果。后台守护正在尝试自动拉起，请稍后刷新。</div>`
      : "";
    wrap.innerHTML = `${banner}<div class="wh-grid">${cards}</div>`;
  }


  // 数仓数据表选择弹窗（读 3306 memberworkbench）
  let PICKER_CACHE = [];

  window.openSourcePicker = async function(){
    showModal("sourcePickerModal");
    $("pickerSearch").value = "";
    $("pickerList").innerHTML = `<div class="empty-state"><span class="spinner"></span> 加载中...</div>`;
    try{
      const r = await fetch("/api/warehouse/tables");
      const j = await r.json();
      if(j.ok){
        PICKER_CACHE = j.data || [];
        renderSourcePicker();
      } else {
        $("pickerList").innerHTML = `<div class="empty-state">加载失败：${esc(j.msg)}</div>`;
      }
    }catch(e){
      $("pickerList").innerHTML = `<div class="empty-state">网络错误：${esc(e.message)}</div>`;
    }
  };

  window.renderSourcePicker = function(){
    const kw = ($("pickerSearch")?.value || "").trim().toLowerCase();
    const list = kw
      ? PICKER_CACHE.filter(s => (s.label + s.table + s.desc).toLowerCase().includes(kw))
      : PICKER_CACHE;
    const el = $("pickerList");
    if(!list.length){
      el.innerHTML = `<div class="empty-state"><div class="big">${_IC.folderEmpty}</div>${kw ? "没有匹配的数据表" : "数仓里暂无可用数据表"}</div>`;
      return;
    }
    el.innerHTML = list.map(ds=>{
      const bad = !!ds.error;
      const disabled = bad || !ds.rows;
      const limitTip = ds.export_limit ? `<span style="color:var(--gold)">导出上限 ${ds.export_limit.toLocaleString()} 行</span>` : "";
      return `
      <div class="src-card" ${disabled ? 'style="opacity:.5;cursor:not-allowed"' : `onclick="pickSource('${esc(ds.table)}')"`}>
        <div class="sc-head">
          <div class="sc-icon">${ICONS_DB[ds.table] || _IC.file}</div>
          <div class="sc-name">${esc(ds.label)}</div>
          <span class="status-tag ${disabled ? "error" : "ready"}">${bad ? "不可用" : (ds.rows ? "可选" : "空表")}</span>
        </div>
        <div class="sc-meta">
          <span>行数 <b>${(ds.rows||0).toLocaleString()}</b></span>
          <span>列数 <b>${ds.cols||0}</b></span>
          ${limitTip ? `<span>${limitTip}</span>` : ""}
        </div>
        <div class="sc-tbl">${esc(ds.table)}</div>
        <div class="sc-desc">${esc(ds.error || ds.desc)}</div>
        <div style="font-size:12px;color:var(--primary-d);font-weight:600;margin-top:auto">${disabled ? "不可选用" : "点击载入 →"}</div>
      </div>`;
    }).join("");
  };

  const ICONS_DB = {
    ads_analysis_result: _IC.chart, dws_order_matched: _IC.link, dwd_order_cleaned: _IC.filter,
    ods_youzan_order: _IC.cart, dim_person: _IC.users, dim_person_phone: _IC.phone,
    dim_ticket: _IC.receipt, dim_goods_dict: _IC.tag, ads_qw_contact: _IC.chat,
  };
  window.pickSource = async function(table){
    const ds = PICKER_CACHE.find(s=>s.table===table);
    if(!ds) return;
    const listEl = $("pickerList");
    if(listEl) listEl.innerHTML = `<div class="empty-state"><span class="spinner"></span> 正在导出「${esc(ds.label)}」…大表可能要十几秒</div>`;
    try{
      const r = await fetch("/api/warehouse/export", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({table}),
      });
      const j = await r.json();
      if(!j.ok) throw new Error(j.msg || "导出失败");
      // 拿到 file_id 后，后续流程与用户自己上传 Excel 完全一样
      if(typeof S !== "undefined"){
        S.data = j;
        S.sheets = j.sheets[0] ? [j.sheets[0].name] : [];
        S.srcName = "来源";
        S.srcMap = {};
        S.includeDetail = true;
        if(typeof syncOutMode === "function") syncOutMode();
        if(typeof initCfg === "function") initCfg();
      }
      const dropBig = $("dropBig");
      if(dropBig) dropBig.textContent = "点击重新选择，或拖拽替换文件";
      const fileInfo = $("fileInfo");
      if(fileInfo){
        const tip = j.truncated ? `<span style="color:var(--gold)">· ${esc(j.note)}</span>` : "";
        fileInfo.innerHTML = `<div class="file-pick"><div class="fi"><svg width="22" height="22" viewBox="0 0 24 24" fill="none"><rect x="4" y="3" width="16" height="18" rx="2" fill="var(--primary-soft)"/><path d="M14 3v4h4" stroke="var(--primary)" stroke-width="1.6"/></svg></div><div><div class="fn">${esc(j.filename)}</div><div class="fs">来自数仓 ${esc(j.table)} · ${j.row_count.toLocaleString()} 行 · 读取成功 ${tip}</div></div><button class="linkbtn" onclick="openSourcePicker()">重新选择</button></div>`;
      }
      const sheetWrap = $("sheetWrap");
      if(sheetWrap) sheetWrap.style.display = "block";
      if(typeof renderSheets === "function") renderSheets();
      hideModal("sourcePickerModal");
      toast(`已载入：${j.filename}（${j.row_count} 行）`, "ok");
    }catch(e){
      if(listEl) listEl.innerHTML = `<div class="empty-state">导出失败：${esc(e.message)}</div>`;
      toast("导出失败：" + e.message, "err");
    }
  };

  /* ---------- 初始化 ---------- */
  function init(){
    const nav = $("nav");
    if(nav){
      nav.addEventListener("click", e=>{
        if(e.target.closest(".step")) $("navSources")?.classList.remove("active");
      });
    }
    document.querySelectorAll(".modal-mask").forEach(m=>m.addEventListener("click", closeModalOnMask));
    renderCollectSub();
  }

  if(document.readyState === "loading"){
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  // 暴露给全局
  window.SRC = SRC;
  window.showModal = showModal;
  window.hideModal = hideModal;
  window.toast = toast;
})();

