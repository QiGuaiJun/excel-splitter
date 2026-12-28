// -*- coding: utf-8 -*-
/* 异常工作台 · 全库 ≤70 分订单在一个地方处理完
 *
 * 与「分析清单」的区别：这里不按任务/时间区间组织，直接列全库所有低分订单。
 * 一个订单只有一条当前结论（ads_analysis_result.订单号 唯一），所以这里的数字是真的。
 */
(function(){
  "use strict";

  const EX = {
    rows: [],
    total: 0,
    matched: 0,
    byReason: [],
    byMarket: [],
    filterReason: "",   // 原因筛选（点击筛选条）
    filterMarket: "",
    loading: false,
  };

  const $ = id => document.getElementById(id);
  const esc = s => String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  function toast(msg, type){
    const t = document.createElement("div");
    t.className = "toast " + (type||"ok");
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(()=>t.remove(), 2600);
  }

  function fmtTime(s){
    if(!s) return "—";
    const d = new Date(s);
    if(isNaN(d.getTime())) return String(s).slice(0, 16);
    const pad = n=>String(n).padStart(2,"0");
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function hpClass(v){
    v = Number(v);
    return v >= 100 ? "s100" : (v > 70 ? "s80" : "s60");
  }

  /* 原因归类：把「顾问离职+花名册冲突+自购唯一命中」这种拆成主因，便于筛选 */
  function reasonKind(r){
    const s = String(r||"");
    if(s.indexOf("无法归属") >= 0) return "无法归属";
    if(s.indexOf("无法区分") >= 0) return "无法区分";
    if(s.indexOf("顾问离职") >= 0) return "顾问离职";
    if(s.indexOf("多顾问") >= 0) return "多顾问";
    if(s.indexOf("收货人") >= 0) return "收货人兜底";
    if(s.indexOf("手机号脏") >= 0) return "手机号脏";
    if(s.indexOf("花名册冲突") >= 0) return "花名册冲突";
    return "其他";
  }

  /* ---------- 加载 ---------- */
  async function loadExceptions(){
    EX.loading = true;
    renderAll();
    const params = new URLSearchParams();
    if(EX.filterReason) params.set("reason", EX.filterReason);
    if(EX.filterMarket) params.set("market", EX.filterMarket);
    try{
      const r = await fetch("/api/analysis/exceptions?" + params.toString());
      const j = await r.json();
      if(j.ok){
        const d = j.data || {};
        EX.rows = d.rows || [];
        EX.total = d.total || 0;
        EX.matched = d.matched || 0;
        EX.byReason = d.by_reason || [];
        EX.byMarket = d.by_market || [];
      } else {
        toast(j.msg || "加载异常失败", "err");
      }
    }catch(e){
      toast("加载异常失败："+e.message, "err");
    }
    EX.loading = false;
    renderAll();
  }

  /* ---------- 渲染 ---------- */
  function renderAll(){
    renderKpis();
    renderFilters();
    renderTable();
  }

  function renderKpis(){
    const el = $("exKpis");
    if(!el) return;
    const pending = EX.total;
    // 已确认归属 = 全库订单 - 待处理异常
    el.innerHTML = `
      <div class="ex-kpi"><div class="l">待处理异常（≤70 分）</div>
        <div class="n">${pending}<small>单</small></div>
        <div class="bar"><i style="width:100%;background:var(--err)"></i></div></div>
      <div class="ex-kpi ok"><div class="l">当前筛选命中</div>
        <div class="n">${EX.matched}<small>单</small></div>
        <div class="bar"><i style="width:${pending?Math.round(EX.matched/pending*100):0}%"></i></div></div>
      <div class="ex-kpi"><div class="l">原因类型</div>
        <div class="n">${EX.byReason.length}<small>类</small></div>
        <div class="bar"><i style="width:100%;background:var(--blue)"></i></div></div>
      <div class="ex-kpi"><div class="l">涉及市场</div>
        <div class="n">${EX.byMarket.length}<small>个</small></div>
        <div class="bar"><i style="width:100%;background:#ff9f0a"></i></div></div>`;
  }

  function renderFilters(){
    const el = $("exFilters");
    if(!el) return;
    const reasonChips = EX.byReason.map(x=>{
      const k = x.原因;
      const on = EX.filterReason === k ? "on" : "";
      return `<button class="ex-chip ${on}" onclick="EX_filter('reason','${esc(k)}')">${esc(k)} <b>${x.数}</b></button>`;
    }).join("");
    const marketChips = EX.byMarket.slice(0, 8).map(x=>{
      const k = x.市场;
      const on = EX.filterMarket === k ? "on" : "";
      return `<button class="ex-chip ok ${on}" onclick="EX_filter('market','${esc(k)}')">${esc(k)} <b>${x.数}</b></button>`;
    }).join("");
    el.innerHTML = `
      <span class="ex-flabel">按原因</span>
      <button class="ex-chip ${EX.filterReason?'':'on'}" onclick="EX_filter('reason','')">全部 ${EX.total}</button>
      ${reasonChips}
      <span class="spacer"></span>
      <button class="ex-chip" onclick="EX_refresh()"><svg width="13" height="13" viewBox="0 0 24 24" fill="none"><path d="M20 12a8 8 0 10-2.34 5.66M20 12V6m0 6h-6" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>刷新</button>`;
    const el2 = $("exFiltersMarket");
    if(el2){
      el2.innerHTML = `
        <span class="ex-flabel">按市场</span>
        <button class="ex-chip ok ${EX.filterMarket?'':'on'}" onclick="EX_filter('market','')">全部</button>
        ${marketChips}
        <span class="spacer"></span>
        <span class="ex-tip">点「处理」可看完整证据链并改归属</span>`;
    }
  }

  function renderTable(){
    const el = $("exTableWrap");
    if(!el) return;
    if(EX.loading){
      el.innerHTML = `<div class="ex-loading"><span class="spinner"></span> 正在读取…</div>`;
      return;
    }
    if(!EX.rows.length){
      el.innerHTML = `<div class="ex-empty"><div class="big"><svg width="36" height="36" viewBox="0 0 24 24" fill="none" style="color:var(--ok)"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.6"/><path d="M8.5 12.5l2.5 2.5 4.5-5.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg></div>
        没有待处理的异常订单<br>
        <span style="font-size:12px;">全库 ≤70 分的订单都已确认归属</span></div>`;
      return;
    }
    const rows = EX.rows.map(r=>{
      const reason = String(r.健康值原因 || "");
      return `<tr>
        <td class="ex-order">${esc(r.订单号)}</td>
        <td>${esc(r.健康顾问 || "—")}</td>
        <td>${esc(r.归属市场 || "—")}</td>
        <td>${esc(r.购买属性 || "—")}</td>
        <td><span class="ex-hp ${hpClass(r.健康值)}">${r.健康值}</span></td>
        <td class="ex-reason">${esc(reason)}</td>
        <td class="ex-time">${fmtTime(r.订单创建时间)}</td>
        <td><button class="ex-btn" onclick="EX_open('${esc(r.订单号)}')">处理</button></td>
      </tr>`;
    }).join("");
    el.innerHTML = `
      <div class="ex-card">
        <div class="ex-card-head">
          <h3>异常订单</h3>
          <span class="fn">· 一条订单就是一条结论</span>
          <span class="spacer"></span>
          <span class="cnt">${EX.matched} 条</span>
        </div>
        <table class="ex-table">
          <thead><tr>
            <th style="width:186px">订单号</th><th>健康顾问</th><th>归属市场</th><th>属性</th>
            <th style="width:66px">健康值</th><th>原因（证据链）</th><th style="width:132px">订单时间</th><th style="width:74px"></th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
        <div class="ex-card-foot">
          <span class="ftxt">共 ${EX.matched} 条，最紧急的排最前 · 每次修改都会留痕</span>
          <span class="spacer"></span>
          <button class="ex-btn gray" onclick="EX_refresh()">刷新</button>
        </div>
      </div>`;
  }

  /* ---------- 交互 ---------- */
  window.EX_filter = function(kind, val){
    if(kind === "reason") EX.filterReason = val;
    if(kind === "market") EX.filterMarket = val;
    loadExceptions();
  };
  window.EX_refresh = function(){ return loadExceptions(); };

  window.EX_open = function(orderNo){
    const r = EX.rows.find(x=>String(x.订单号) === String(orderNo));
    if(!r) return;
    const mask = $("exDrawerMask"), drawer = $("exDrawer"), body = $("exDrawerBody");
    if(!drawer) return;
    drawer.dataset.order = r.订单号;
    const inp = $("exNewConsultant");
    if(inp) inp.value = "";
    body.innerHTML = `
      <div class="ex-field"><div class="k">订单号</div><div class="v">${esc(r.订单号)}</div></div>
      <div class="ex-field"><div class="k">健康值</div><div class="v"><span class="ex-hp ${hpClass(r.健康值)}">${r.健康值}</span></div></div>
      <div class="ex-field"><div class="k">当前顾问</div><div class="v">${esc(r.健康顾问 || "（空）")}</div></div>
      <div class="ex-field"><div class="k">归属市场</div><div class="v">${esc(r.归属市场 || "（空）")}</div></div>
      <div class="ex-field"><div class="k">购买属性</div><div class="v">${esc(r.购买属性 || "（空）")}</div></div>
      <div class="ex-field"><div class="k">买家</div><div class="v">${esc(r.买家姓名 || "—")}</div></div>
      <div class="ex-field"><div class="k">商品</div><div class="v">${esc(r.商品名称 || "—")}</div></div>
      <div class="ex-field"><div class="k">下单时间</div><div class="v">${fmtTime(r.订单创建时间)}</div></div>
      <div class="ex-field"><div class="k">批次号</div><div class="v">${esc(r.批次号 || "—")}</div></div>
      <div class="ex-field"><div class="k">原因</div><div class="v pre">${esc(r.健康值原因 || "—")}</div></div>`;
    if(mask) mask.classList.add("show");
    drawer.classList.add("show");
  };
  window.EX_close = function(){
    const mask = $("exDrawerMask"), drawer = $("exDrawer");
    if(mask) mask.classList.remove("show");
    if(drawer) drawer.classList.remove("show");
  };

  window.EX_doOverride = async function(){
    const orderNo = ($("exDrawer")||{}).dataset.order || "";
    const input = $("exNewConsultant");
    if(!input) return;
    const name = (input.value||"").trim();
    if(!name){ toast("请输入顾问姓名", "err"); return; }
    try{
      const r = await fetch("/api/analysis/override", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body: JSON.stringify({order_no: orderNo, new_consultant: name, operator: "管理员"})
      });
      const j = await r.json();
      if(j.ok){
        toast(`已把 ${orderNo} 的顾问改为 ${name}`, "ok");
        EX_close();
        loadExceptions();
      } else {
        toast(j.msg || "修改失败", "err");
      }
    }catch(e){ toast("网络错误："+e.message, "err"); }
  };

  window.EX_init = loadExceptions;
  window.EX = EX;
})();
