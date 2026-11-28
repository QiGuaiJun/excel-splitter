// -*- coding: utf-8 -*-
/* 分析清单模块 · 前端逻辑 */
(function(){
  "use strict";

  const A = {
    tasks: [],
    curTask: null,     // 当前选中的任务键
    curMonth: "",      // 当前月份
    result: null,
    stats: null,
    sync: [],
    runLog: [],
  };

  const $ = id => document.getElementById(id);
  const esc = s => String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  function toast(msg, type){
    if(window.toast){ toast.call(window, msg, type); return; }
    const t = document.createElement("div");
    t.className = "toast " + (type||"");
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(()=>t.remove(), 2600);
  }

  function fmtTime(s){
    if(!s) return "—";
    const d = new Date(s);
    if(isNaN(d.getTime())) return String(s);
    const pad = n=>String(n).padStart(2,"0");
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function hpClass(v){
    v = Number(v);
    if(v > 70) return "hi";
    if(v > 60) return "mid";
    return "low";
  }
  function hpPct(v){
    v = Number(v);
    return Math.max(0, Math.min(100, v));
  }

  /* ---------- 加载任务清单 ---------- */
  async function loadTasks(){
    try{
      const r = await fetch("/api/analysis/tasks");
      const j = await r.json();
      if(j.ok) A.tasks = j.data || [];
    }catch(e){ console.error("加载任务失败", e); }
    renderTasks();
  }

  async function loadSync(){
    try{
      const r = await fetch("/api/analysis/sync-status");
      const j = await r.json();
      if(j.ok) A.sync = j.data || [];
    }catch(e){ console.error("加载同步状态失败", e); }
    renderSync();
  }

  async function loadRunLog(){
    try{
      const r = await fetch("/api/analysis/run-log?limit=50");
      const j = await r.json();
      if(j.ok) A.runLog = j.data || [];
    }catch(e){ console.error("加载运行历史失败", e); }
    renderRunLog();
  }

  function renderRunLog(){
    const el = $("anRunLog");
    if(!el) return;
    if(!A.runLog.length){
      el.innerHTML = `<div class="an-empty">暂无运行历史</div>`;
      return;
    }
    const taskNames = {};
    (A.tasks||[]).forEach(t=>{ taskNames[t.任务键] = t.名称; });
    el.innerHTML = `<div class="table-wrap"><table class="an-table">
      <thead><tr><th>任务</th><th>月份</th><th>订单总数</th><th>自购</th><th>顾客</th><th>异常</th><th>无法归属</th><th>状态</th><th>运行时间</th></tr></thead>
      <tbody>` +
      A.runLog.map(r=>{
        return `<tr>
          <td>${esc(taskNames[r.任务ID]||r.任务ID)}</td>
          <td>${esc(r.所属月)}</td>
          <td>${r.订单总数}</td>
          <td>${r.自购}</td>
          <td>${r.顾客}</td>
          <td class="${Number(r.异常)>0?'warn':''}">${r.异常}</td>
          <td>${r.无法归属}</td>
          <td>${esc(r.状态||'成功')}</td>
          <td>${fmtTime(r.created_at)}</td>
        </tr>`;
      }).join("") +
      `</tbody></table></div>`;
  }

  function renderTasks(){
    const el = $("anTaskList");
    if(!el) return;
    if(!A.tasks.length){
      el.innerHTML = `<div class="an-empty">暂无分析任务</div>`;
      return;
    }
    el.innerHTML = A.tasks.map(t=>{
      const on = t.是否启用 === 1 || t.是否启用 === "1" || t.是否启用 === true;
      return `
      <div class="an-task-card ${on?'':'off'}">
        <div class="an-task-head">
          <div class="an-task-icon">📊</div>
          <div>
            <div class="an-task-name">${esc(t.名称)}</div>
            <div class="an-task-sub">${esc(t.任务键)}</div>
          </div>
          <span class="an-task-tag ${on?'on':'off'}">${on?'已启用':'未启用'}</span>
        </div>
        <div class="an-task-body">
          <label>月份</label>
          <input type="month" id="anMonth_${esc(t.任务键)}" value="${esc(A.curMonth||'')}">
        </div>
        <button class="btn btn-primary an-task-run" ${on?'':`disabled`} onclick="AN_run('${esc(t.任务键)}')">${on?'▶ 开始分析':'暂未启用'}</button>
        <div class="an-task-last">${t.最后运行时间?'上次运行 '+fmtTime(t.最后运行时间):'尚未运行'}</div>
      </div>`;
    }).join("");
  }

  function renderSync(){
    const el = $("anSyncBar");
    if(!el) return;
    if(!A.sync.length){
      el.innerHTML = `<span class="an-sync-empty">暂无数据源同步记录（data-converter 未运行或未同步）</span>`;
      return;
    }
    // 每个维度类型取最新一条
    const latest = {};
    A.sync.forEach(s=>{
      const k = s.维度类型 || "未知";
      if(!latest[k]) latest[k] = s;
    });
    const dims = ["花名册","商品字典","小票","有赞订单"];
    const order = {};
    dims.forEach((d,i)=>order[d]=i);
    const items = Object.values(latest).sort((a,b)=>(order[a.维度类型]??99)-(order[b.维度类型]??99));
    el.innerHTML = `<span class="an-sync-title">🔄 数据源状态</span>` +
      items.map(s=>{
        const ok = s.状态 === "成功";
        return `<span class="an-sync-item"><span class="an-sync-dot ${ok?'':'err'}"></span>${esc(s.维度类型)} <b style="color:var(--ink)">${esc(String(s.行数||''))}</b> 行 · ${fmtTime(s.created_at)}</span>`;
      }).join("");
  }

  /* ---------- 运行分析 ---------- */
  window.AN_run = async function(taskKey){
    const monthInput = $("anMonth_" + taskKey);
    const month = monthInput ? monthInput.value : "";
    if(!month){ toast("请先选择月份", "err"); return; }
    const btn = event && event.target;
    if(btn){ btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 分析中…'; }
    try{
      const r = await fetch("/api/analysis/run", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body: JSON.stringify({task_key: taskKey, month})
      });
      const j = await r.json();
      if(j.ok){
        A.curTask = taskKey; A.curMonth = month;
        A.stats = j.data.stats;
        toast(`分析完成：共 ${j.data.rows} 单`, "ok");
        await loadResult();
        await loadRunLog();
      } else {
        toast(j.msg || "分析失败", "err");
      }
    }catch(e){ toast("网络错误："+e.message, "err"); }
    finally{
      if(btn){ btn.disabled = false; btn.innerHTML = '▶ 开始分析'; }
      loadTasks(); // 刷新最后运行时间
    }
  };

  async function loadResult(){
    if(!A.curTask || !A.curMonth) return;
    try{
      const r = await fetch(`/api/analysis/result?task_key=${encodeURIComponent(A.curTask)}&month=${encodeURIComponent(A.curMonth)}`);
      const j = await r.json();
      if(j.ok) A.result = j.data || [];
    }catch(e){ console.error("加载结果失败", e); }
    renderResult();
  }

  function renderResult(){
    const wrap = $("anResult");
    if(!wrap) return;
    if(!A.result){
      wrap.innerHTML = "";
      return;
    }
    const stats = A.stats || {};
    const abnormal = A.result.filter(r => Number(r.健康值) <= 70);
    const normal = A.result.filter(r => Number(r.健康值) > 70);

    let html = `
    <div class="an-result-card">
      <div class="an-result-head">
        <h3>${esc(A.curTask)} · ${esc(A.curMonth)} 分析结果</h3>
        <span class="spacer"></span>
        <a class="btn btn-ghost" href="/api/analysis/download?task_key=${encodeURIComponent(A.curTask)}&month=${encodeURIComponent(A.curMonth)}">⬇ 下载明细总表</a>
        <button class="btn btn-ghost" onclick="AN_close()">关闭</button>
      </div>
      <div class="an-stats">
        <div class="an-stat"><div class="n">${stats.总数??A.result.length}</div><div class="l">订单总数</div></div>
        <div class="an-stat"><div class="n">${stats.自购??0}</div><div class="l">自购</div></div>
        <div class="an-stat"><div class="n">${stats.顾客??0}</div><div class="l">顾客</div></div>
        <div class="an-stat warn"><div class="n">${stats.异常??0}</div><div class="l">异常（≤70分）</div></div>
        <div class="an-stat err"><div class="n">${stats.无法归属??0}</div><div class="l">无法归属</div></div>
      </div>`;

    // 异常清单
    html += `<div class="an-section-title">⚠️ 异常清单（需人工判断）<span class="badge-count">${abnormal.length}</span></div>`;
    if(abnormal.length){
      html += `<div class="table-wrap"><table class="an-table">
        <thead><tr><th>订单号</th><th>健康顾问</th><th>归属市场</th><th>购买属性</th><th>健康值</th><th>原因</th><th></th></tr></thead>
        <tbody>`;
      abnormal.forEach(r=>{
        html += `<tr>
          <td>${esc(r.订单号)}</td>
          <td>${esc(r.健康顾问||"—")}</td>
          <td>${esc(r.归属市场||"—")}</td>
          <td>${esc(r.购买属性||"—")}</td>
          <td><span class="an-hp ${hpClass(r.健康值)}"><span class="hp-bar"><i style="width:${hpPct(r.健康值)}%"></i></span>${r.健康值}</span></td>
          <td class="an-reason">${esc(r.健康值原因||"")}</td>
          <td><button class="btn btn-ghost an-ov-btn" onclick="AN_openOverride('${esc(r.订单号)}','${esc(r.健康顾问||'')}')">改关系</button></td>
        </tr>`;
      });
      html += `</tbody></table></div>`;
    } else {
      html += `<div class="an-empty">🎉 无异常订单</div>`;
    }

    // 正常清单（折叠显示前 20）
    html += `<div class="an-section-title">✓ 正常订单（${normal.length}）</div>`;
    if(normal.length){
      html += `<div class="table-wrap"><table class="an-table">
        <thead><tr><th>订单号</th><th>健康顾问</th><th>归属市场</th><th>购买属性</th><th>健康值</th><th>原因</th></tr></thead>
        <tbody>`;
      normal.slice(0, 20).forEach(r=>{
        html += `<tr>
          <td>${esc(r.订单号)}</td>
          <td>${esc(r.健康顾问)}</td>
          <td>${esc(r.归属市场)}</td>
          <td>${esc(r.购买属性)}</td>
          <td><span class="an-hp ${hpClass(r.健康值)}"><span class="hp-bar"><i style="width:${hpPct(r.健康值)}%"></i></span>${r.健康值}</span></td>
          <td class="an-reason">${esc(r.健康值原因||"")}</td>
        </tr>`;
      });
      if(normal.length > 20){
        html += `<tr><td colspan="6" class="an-empty">仅展示前 20 条，其余请下载明细总表查看</td></tr>`;
      }
      html += `</tbody></table></div>`;
    }

    html += `</div>`;
    wrap.innerHTML = html;
  }

  window.AN_close = function(){
    A.result = null; A.stats = null;
    renderResult();
  };

  /* ---------- 人工改顾问 ---------- */
  window.AN_openOverride = function(orderNo, current){
    const name = prompt(`订单 ${orderNo} 当前顾问：${current || '（空）'}\n请输入新的健康顾问姓名：`);
    if(name === null) return;
    const newName = name.trim();
    if(!newName){ toast("顾问姓名不能为空", "err"); return; }
    AN_doOverride(orderNo, newName);
  };

  async function AN_doOverride(orderNo, newConsultant){
    try{
      const r = await fetch("/api/analysis/override", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body: JSON.stringify({order_no: orderNo, new_consultant: newConsultant, operator: "管理员"})
      });
      const j = await r.json();
      if(j.ok){
        toast(`已将 ${orderNo} 改为 ${newConsultant}`, "ok");
        await loadResult();
      } else {
        toast(j.msg || "修改失败", "err");
      }
    }catch(e){ toast("网络错误："+e.message, "err"); }
  }

  /* ---------- 初始化 ---------- */
  function init(){
    A.curMonth = (function(){
      const d = new Date();
      const pad = n=>String(n).padStart(2,"0");
      return `${d.getFullYear()}-${pad(d.getMonth()+1)}`;
    })();
    loadTasks();
    loadSync();
    loadRunLog();
  }

  if(document.readyState === "loading"){
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.AN = A;
  window.AN_init = init;
})();
