// -*- coding: utf-8 -*-
/* 分析清单模块 · 前端逻辑 */
(function(){
  "use strict";

  const A = {
    tasks: [],
    curTask: null,       // 当前选中的任务键
    curRangeStart: "",   // 开始月份 YYYY-MM
    curRangeEnd: "",     // 结束月份 YYYY-MM
    result: null,
    stats: null,
    sync: [],
    progress: null,      // 当前批次进度
    lastBatch: "",       // 最近一次运行的批次号
    snapshot: "",        // 规则快照
  };

  const $ = id => document.getElementById(id);
  const esc = s => String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  function toast(msg, type){
    // 注意：必须用 window.toast 调用，写成 toast.call(...) 会调回本函数自己 → 无限递归
    if(typeof window.toast === "function" && window.toast !== toast){
      window.toast.call(window, msg, type); return;
    }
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
    // 每个维度类型取最新一条。注意：行数是「本次同步了多少行」，不是「库里现有多少」
    const latest = {};
    A.sync.forEach(s=>{
      const k = s.维度类型 || "未知";
      if(!latest[k]) latest[k] = s;
    });
    const dims = ["花名册","商品字典","小票","有赞订单"];
    const order = {};
    dims.forEach((d,i)=>order[d]=i);
    const items = Object.values(latest).sort((a,b)=>(order[a.维度类型]??99)-(order[b.维度类型]??99));
    el.innerHTML = `<span class="an-sync-title">🔄 数据源同步</span>` +
      items.map(s=>{
        const ok = s.状态 === "成功";
        const pending = s.状态 === "待治理";
        const lbl = pending ? "文件已变更，待重新治理" : (s.状态 || "—");
        const dotCls = pending ? "warn" : (ok ? "" : "err");
        const tip = pending
          ? "花名册文件已变更，但人员主档由治理流程维护，不会自动写库；需要重新跑一次花名册治理"
          : "这里是「本次同步的行数」，库里现有多少请到「数据采集」页看";
        return `<div class="an-sync-item" title="${tip}">
          <span class="an-sync-dot ${dotCls}"></span>${esc(s.维度类型)}
          <b>${esc(String(s.行数||''))}</b> 行
          <span class="an-sync-meta">${esc(lbl)} · ${fmtTime(s.created_at)}</span>
        </div>`;
      }).join("");
  }

  /* ---------- 时间区间 ---------- */
  function currentMonthStr(){
    const d = new Date();
    const pad = n=>String(n).padStart(2,"0");
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}`;
  }
  function rangeArg(){
    const s = A.curRangeStart, e = A.curRangeEnd;
    if(s === e) return s;
    return `${s}~${e}`;
  }
  window.AN_thisMonth = function(){
    const m = currentMonthStr();
    A.curRangeStart = m; A.curRangeEnd = m;
    $("anRangeStart").value = m;
    $("anRangeEnd").value = m;
  };

  /* ---------- 运行分析（带进度轮询） ---------- */
  let pollTimer = null;

  function renderProgress(){
    const el = $("anProgress");
    if(!el) return;
    const p = A.progress;
    if(!p){ el.innerHTML = ""; return; }
    const steps = ["源数据体检","加载规则","读取订单","匹配完成","清洗入库","写入结果","完成"];
    const curIdx = steps.indexOf(p.当前步骤);
    const alive = p.状态 === "运行中";
    const rowHtml = steps.map((s,i)=>{
      let cls = "wait", ic = String(i+1);
      if(alive){
        if(curIdx >= 0 && i < curIdx){ cls = "done"; ic = "✓"; }
        else if(i === curIdx){ cls = "now"; ic = "▶"; }
      } else if(p.状态 === "成功"){
        cls = "done"; ic = "✓";
      } else if(p.状态 === "失败"){
        if(curIdx >= 0 && i < curIdx){ cls = "done"; ic = "✓"; }
        else if(i === curIdx){ cls = "now"; ic = "✕"; }
      }
      return `<div class="an-step ${cls}"><span class="ic">${ic}</span>${s}</div>`;
    }).join("");
    const pct = Number(p.进度||0);
    const badge = p.状态 === "成功" ? `<span class="an-prog-badge ok">成功</span>`
      : p.状态 === "失败" ? `<span class="an-prog-badge err">失败</span>`
      : `<span class="an-prog-badge run">运行中</span>`;
    el.innerHTML = `
      <div class="an-prog-card">
        <div class="an-prog-head">
          <b>${esc(p.时间区间||"")}</b> ${badge}
          <span class="spacer"></span>
          <span class="an-prog-meta">${p.当前步骤||""} · ${pct}% · ${p.耗时秒||0}s</span>
        </div>
        <div class="an-steps">${rowHtml}</div>
        <div class="an-track"><i style="width:${pct}%"></i></div>
        ${p.错误信息 ? `<div class="an-prog-err">失败原因：${esc(p.错误信息)}</div>` : ""}
        ${p.规则快照 ? `<div class="an-prog-snap">规则快照：${esc(p.规则快照)}</div>` : ""}
      </div>`;
  }

  function stopPoll(){
    if(pollTimer){ clearInterval(pollTimer); pollTimer = null; }
  }

  async function pollOnce(batchNo){
    if(!batchNo) return null;   // 还没拿到批次号时不要发请求（会 404 刷错误）
    try{
      const r = await fetch(`/api/analysis/progress?batch=${encodeURIComponent(batchNo)}`);
      const j = await r.json();
      if(j.ok){ A.progress = j.data; renderProgress(); return j.data; }
    }catch(e){ /* 忽略单次失败 */ }
    return null;
  }

  window.AN_run = async function(taskKey){
    const s = ($("anRangeStart")||{}).value || "";
    const e = ($("anRangeEnd")||{}).value || "";
    if(!s || !e){ toast("请先选择时间区间", "err"); return; }
    if(e < s){ toast("结束月份不能早于开始月份", "err"); return; }
    const month = (s === e) ? s : `${s}~${e}`;
    const btn = event && event.target;
    if(btn){ btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 分析中…'; }

    // 先建一个「准备中」的本地进度，让用户立刻看到
    A.progress = {时间区间: month, 当前步骤: "启动", 进度: 2, 状态: "运行中", 耗时秒: 0};
    renderProgress();
    stopPoll();
    let curBatch = "";
    pollTimer = setInterval(async ()=>{
      const p = await pollOnce(curBatch);
      if(p && (p.状态 === "成功" || p.状态 === "失败")) stopPoll();
    }, 800);

    try{
      const r = await fetch("/api/analysis/run", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body: JSON.stringify({task_key: taskKey, month})
      });
      const j = await r.json();
      // 接口返回是 {ok, data:{batch_no,...}}，批次号在 data 里，不在顶层
      if(j.data && j.data.batch_no) curBatch = j.data.batch_no;
      if(j.ok){
        A.curTask = taskKey;
        A.curRangeStart = s; A.curRangeEnd = e;
        A.stats = j.data.stats;
        A.lastBatch = j.data.batch_no;
        A.snapshot = j.data.snapshot;
        if(j.data.batch_no) await pollOnce(j.data.batch_no);
        toast(`分析完成：共 ${j.data.rows} 单 · 耗时 ${j.data.elapsed_sec}s`, "ok");
        await loadResult();
      } else {
        if(j.batch_no) await pollOnce(j.batch_no);
        toast(j.msg || "分析失败", "err");
      }
    }catch(e){ toast("网络错误："+e.message, "err"); }
    finally{
      stopPoll();
      if(btn){ btn.disabled = false; btn.innerHTML = '▶ 开始分析'; }
      loadTasks(); // 刷新最后运行时间
    }
  };

  async function loadResult(){
    if(!A.curTask || !A.curRangeStart) return;
    const month = rangeArg();
    try{
      const r = await fetch(`/api/analysis/result?task_key=${encodeURIComponent(A.curTask)}&month=${encodeURIComponent(month)}`);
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
        <h3>${esc(A.curTask)} · ${esc(rangeArg())} 分析结果</h3>
        <span class="spacer"></span>
        <a class="btn btn-ghost" href="/api/analysis/download?task_key=${encodeURIComponent(A.curTask)}&month=${encodeURIComponent(rangeArg())}">⬇ 下载明细总表</a>
        <button class="btn btn-primary" onclick="AN_generateDelivery()">📦 生成交差文件</button>
        <button class="btn btn-ghost" onclick="AN_close()">关闭</button>
      </div>
      <div class="an-stats">
        <div class="an-stat"><div class="n">${stats.总数??A.result.length}</div><div class="l">订单总数</div></div>
        <div class="an-stat"><div class="n">${stats.自购??0}</div><div class="l">自购</div></div>
        <div class="an-stat"><div class="n">${stats.顾客??0}</div><div class="l">顾客</div></div>
        <div class="an-stat warn"><div class="n">${stats.异常??0}</div><div class="l">异常（≤70分）</div></div>
        <div class="an-stat err"><div class="n">${stats.无法归属??0}</div><div class="l">无法归属</div></div>
        ${Number(stats.商品未识别||0) > 0
          ? `<div class="an-stat err" title="这些订单的商品名在商品字典里查不到，无法判断是否属于本分析，已跳过"><div class="n">${stats.商品未识别}</div><div class="l">商品未识别</div></div>`
          : ``}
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
  /* ---------- 生成交差文件（按市场拆分 xlsx） ---------- */
  window.AN_generateDelivery = async function(){
    if(!A.lastBatch){ toast("请先运行分析，再生成交差文件", "err"); return; }
    toast("正在打开文件夹选择窗口…");
    let outDir = "";
    try{
      const r = await fetch("/api/delivery/browse_folder", {method:"POST"});
      const j = await r.json();
      if(j.ok && j.path){ outDir = j.path; }
      else if(j.msg && !j.msg.includes("取消")){
        // 弹窗不可用时允许直接粘贴路径
        const typed = prompt("无法弹出选择窗口，请粘贴输出文件夹的完整路径：", "");
        if(typed) outDir = typed.trim();
      } else {
        toast("已取消选择"); return;
      }
    }catch(e){ console.error(e); toast("选择文件夹失败", "err"); return; }
    if(!outDir) return;

    toast("正在生成交差文件，请稍候…");
    try{
      const r = await fetch("/api/delivery/generate", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({task_key:A.curTask||"jfqjg", batch:A.lastBatch, output_dir:outDir})
      });
      const j = await r.json();
      if(!j.ok){ toast(j.msg||"生成失败", "err"); return; }
      const d = j.data||{};
      const extra = d["其他无法归属"] ? "（含 1 份「其他-无法归属」文件）" : "";
      toast(`已生成 ${d["总文件数"]} 份文件 / ${d["总订单数"]} 单${extra} → ${outDir}`, "ok");
    }catch(e){ console.error(e); toast("生成失败："+e.message, "err"); }
  };

  async function init(){
    const m = currentMonthStr();
    A.curRangeStart = m;
    A.curRangeEnd = m;
    const s = $("anRangeStart"), e = $("anRangeEnd");
    if(s) s.value = m;
    if(e) e.value = m;
    loadTasks();
    loadSync();
    // 进来先看看最近一次批次是什么状态（可能是失败/中断，需要让用户看见）
    try{
      const r = await fetch("/api/analysis/progress?task_key=jfqjg");
      if(r.ok){
        const j = await r.json();
        if(j.ok && j.data){ A.progress = j.data; renderProgress(); }
      }
    }catch(e2){ /* 没有历史批次也很正常 */ }
  }

  if(document.readyState === "loading"){
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.AN = A;
  window.AN_init = init;
})();
