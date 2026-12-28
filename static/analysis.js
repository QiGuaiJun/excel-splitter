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
    okStats: null,      // 一键关系：分析结果统计（含 batch，兼作下载键）
    okError: "",        // 一键关系：错误提示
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
    const IC_QW = `<img src="/static/icons/qwkh.png" alt="企微客户添加">`;
    const IC_OK = `<img src="/static/icons/okrel.png" alt="一键关系">`;
    const IC_BAR = `<img src="/static/icons/jfqjg.png" alt="积分加钱购">`;
    const IC_PLAY = `<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M6 4l14 8-14 8V4z"/></svg>`;
    const IC_DL = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M7 10l5 5 5-5M12 15V3" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    el.innerHTML = A.tasks.map(t=>{
      const on = t.是否启用 === 1 || t.是否启用 === "1" || t.是否启用 === true;
      const key = esc(t.任务键);
      const isQw = t.任务键 === "qwkh";
      const isOk = t.任务键 === "okrel";
      return `
      <div class="an-task-card ${on?'':'off'} ${isQw?'an-task-qw':''} ${isOk?'an-task-ok':''}">
        <div class="an-task-head">
          <div class="an-task-icon">${isQw?IC_QW:(isOk?IC_OK:IC_BAR)}</div>
          <div>
            <div class="an-task-name">${esc(t.名称)}</div>
            <div class="an-task-sub">${isQw?'企微好友匹配与归属汇总':(isOk?'全量订单一键归属匹配':'按月分析自购与顾客归属')}</div>
          </div>
          <span class="an-task-tag ${on?'on':'off'}">${on?'已启用':'未启用'}</span>
        </div>
        ${isOk
          ? `<button class="btn btn-primary an-task-run" ${on?'':`disabled`} onclick="OK_analyze()">${on?`${IC_PLAY} 开始分析`:'暂未启用'}</button>
             ${A.okStats
               ? `<button class="btn btn-primary an-task-run" onclick="OK_download()">${IC_DL} 下载结果（xlsx）</button>
                  <div class="an-task-last">批次：${esc(A.okStats.batch||'')}</div>`
               : ''}
             ${A.okError ? `<div class="an-ok-error">${esc(A.okError)}</div>` : ''}`
          : `<button class="btn btn-primary an-task-run" ${on?'':`disabled`} onclick="${isQw?'QW_run()':`AN_run('${key}')`}">${on?(isQw?`${IC_PLAY} 开始处理`:`${IC_PLAY} 开始分析`):'暂未启用'}</button>`}
        <div class="an-task-last">${isOk?'读取订单库全量 → 开始分析 → 下载结果（xlsx）':(t.最后运行时间?'上次运行 '+fmtTime(t.最后运行时间):'尚未运行')}</div>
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
    const dims = ["花名册","商品字典","小票","有赞订单","企业微信"];
    const order = {};
    dims.forEach((d,i)=>order[d]=i);
    const items = Object.values(latest).sort((a,b)=>(order[a.维度类型]??99)-(order[b.维度类型]??99));
    el.innerHTML = `<span class="an-sync-title"><svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M21 12a9 9 0 11-2.64-6.36M21 4v5h-5" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg> 数据源同步</span>` +
      items.map(s=>{
        const ok = s.状态 === "成功";
        const pending = s.状态 === "待治理";
        const pending2 = s.状态 === "待处理";
        const lbl = pending ? "文件已变更，待重新治理" : (pending2 ? "文件已变更，待自动处理" : (s.状态 || "—"));
        const dotCls = (pending || pending2) ? "warn" : (ok ? "" : "err");
        const tip = pending
          ? "花名册文件已变更，但人员主档由治理流程维护，不会自动写库；需要重新跑一次花名册治理"
          : (pending2 ? "企业微信客户添加记录已变更，后台将自动跑一批并入库"
                      : "这里是「本次同步的行数」，库里现有多少请到「数据采集」页看");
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
  /* ---------- 自定义月份区间面板（替代系统原生 input[type=month]） ---------- */
  const MP = { open: false, year: new Date().getFullYear(), picking: null, hover: null, activePreset: "this" };
  function fmtYmCn(ym){
    if(!ym || !ym.includes("-")) return "—";
    const [y, m] = ym.split("-");
    return `${y}年${parseInt(m, 10)}月`;
  }
  function setRangeValues(s, e, preset){
    A.curRangeStart = s; A.curRangeEnd = e;
    if($("anRangeStart")) $("anRangeStart").value = s;
    if($("anRangeEnd")) $("anRangeEnd").value = e;
    if($("anRangeStartTxt")) $("anRangeStartTxt").textContent = fmtYmCn(s);
    if($("anRangeEndTxt")) $("anRangeEndTxt").textContent = fmtYmCn(e);
    MP.activePreset = preset || "";
    document.querySelectorAll("#anRangePresets .an-preset-btn, #anMonthPicker .an-mpop-quick").forEach(btn=>{
      btn.classList.toggle("active", !!MP.activePreset && btn.dataset.preset === MP.activePreset);
    });
  }
  function renderMonthGrid(){
    const grid = $("anMonthGrid"), yEl = $("anPickerYear"), hint = $("anPickerHint");
    if(!grid) return;
    if(yEl) yEl.textContent = `${MP.year} 年`;
    const nowYm = currentMonthStr();
    const s = MP.picking || A.curRangeStart;
    const e = MP.picking ? (MP.hover || MP.picking) : A.curRangeEnd;
    const lo = s && e ? (s <= e ? s : e) : s;
    const hi = s && e ? (s <= e ? e : s) : e;
    if(hint) hint.textContent = MP.picking ? `已选起点 ${fmtYmCn(MP.picking)}，请点结束月份` : "点击选择开始与结束月份";
    grid.innerHTML = Array.from({length: 12}, (_, i) => {
      const m = String(i + 1).padStart(2, "0");
      const ym = `${MP.year}-${m}`;
      const cls = ["an-mpop-cell"];
      if(ym === nowYm) cls.push("today");
      if(lo && hi && ym >= lo && ym <= hi) cls.push("in-range");
      if(ym === lo || ym === hi) cls.push("edge");
      return `<button type="button" class="${cls.join(" ")}" data-ym="${ym}">${i + 1}月</button>`;
    }).join("");
  }
  function openMonthPicker(){
    const pop = $("anMonthPicker"), trg = $("anRangeTrigger");
    if(!pop || !trg) return;
    MP.open = true; MP.picking = null; MP.hover = null;
    if(A.curRangeStart) MP.year = parseInt(A.curRangeStart.slice(0, 4), 10) || new Date().getFullYear();
    renderMonthGrid();
    pop.classList.add("open");
    trg.setAttribute("aria-expanded", "true");
  }
  function closeMonthPicker(){
    const pop = $("anMonthPicker"), trg = $("anRangeTrigger");
    if(!pop || !trg) return;
    MP.open = false; MP.picking = null; MP.hover = null;
    pop.classList.remove("open");
    trg.setAttribute("aria-expanded", "false");
  }
  let _mpBound = false;
  function bindMonthPicker(){
    if(_mpBound) return;
    _mpBound = true;
    const trg = $("anRangeTrigger"), grid = $("anMonthGrid"), pop = $("anMonthPicker");
    if(!trg || !grid || !pop) return;
    trg.addEventListener("click", (e)=>{ e.stopPropagation(); MP.open ? closeMonthPicker() : openMonthPicker(); });
    $("anYearPrev")?.addEventListener("click", ()=>{ MP.year -= 1; renderMonthGrid(); });
    $("anYearNext")?.addEventListener("click", ()=>{ MP.year += 1; renderMonthGrid(); });
    $("anPickerOk")?.addEventListener("click", ()=> closeMonthPicker());
    grid.addEventListener("click", (e)=>{
      const btn = e.target.closest(".an-mpop-cell");
      if(!btn) return;
      const ym = btn.dataset.ym;
      if(!MP.picking){
        MP.picking = ym; MP.hover = ym;
        renderMonthGrid();
      } else {
        const s = MP.picking <= ym ? MP.picking : ym;
        const end = MP.picking <= ym ? ym : MP.picking;
        MP.picking = null; MP.hover = null;
        setRangeValues(s, end, "");
        renderMonthGrid();
        closeMonthPicker();
      }
    });
    grid.addEventListener("mouseover", (e)=>{
      if(!MP.picking) return;
      const btn = e.target.closest(".an-mpop-cell");
      if(btn && btn.dataset.ym !== MP.hover){ MP.hover = btn.dataset.ym; renderMonthGrid(); }
    });
    pop.querySelectorAll(".an-mpop-quick").forEach(btn=>{
      btn.addEventListener("click", ()=>{
        const p = btn.dataset.preset;
        if(p === "this") AN_thisMonth();
        else AN_setPreset(p);
        closeMonthPicker();
      });
    });
    document.addEventListener("click", (e)=>{
      if(MP.open && !$("anPickerWrap")?.contains(e.target)) closeMonthPicker();
    });
    document.addEventListener("keydown", (e)=>{
      if(MP.open && e.key === "Escape") closeMonthPicker();
    });
  }

  window.AN_thisMonth = function(){
    const m = currentMonthStr();
    setRangeValues(m, m, "this");
  };
  window.AN_setPreset = function(mode){
    const pad = n=>String(n).padStart(2,"0");
    const fmt = d=>`${d.getFullYear()}-${pad(d.getMonth()+1)}`;
    const now = new Date();
    if(mode === "prev"){
      const p = new Date(now.getFullYear(), now.getMonth() - 1, 1);
      const m = fmt(p);
      setRangeValues(m, m, "prev");
    } else if(mode === "3m"){
      const st = new Date(now.getFullYear(), now.getMonth() - 2, 1);
      setRangeValues(fmt(st), fmt(now), "3m");
    } else if(mode === "6m"){
      const st = new Date(now.getFullYear(), now.getMonth() - 5, 1);
      setRangeValues(fmt(st), fmt(now), "6m");
    } else if(mode === "ytd"){
      setRangeValues(`${now.getFullYear()}-01`, fmt(now), "ytd");
    }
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

  function makeBatchNo(taskKey){
    const d = new Date();
    const pad = n => String(n).padStart(2, "0");
    const ts = `${d.getFullYear()}${pad(d.getMonth()+1)}${pad(d.getDate())}${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
    const rand = Math.random().toString(36).slice(2, 6);
    return `${ts}-${taskKey}-${rand}`;
  }

  async function smoothFinishProgress(finalData){
    if(!finalData || finalData.状态 !== "成功"){
      if(finalData){ A.progress = finalData; renderProgress(); }
      return;
    }
    const steps = ["源数据体检","加载规则","读取订单","匹配完成","清洗入库","写入结果","完成"];
    const pcts = [12, 26, 44, 62, 78, 92, 100];
    const curStep = (A.progress && A.progress.当前步骤) || "";
    let idx = steps.indexOf(curStep);
    if(idx < 0) idx = -1;
    // 若后端极快完成导致中间步骤来不及被轮询捕获，平滑补演各阶段状态
    for(let i = idx + 1; i < steps.length - 1; i++){
      A.progress = {
        ...finalData,
        状态: "运行中",
        当前步骤: steps[i],
        进度: pcts[i],
      };
      renderProgress();
      await new Promise(res => setTimeout(res, 110));
    }
    A.progress = finalData;
    renderProgress();
  }

  window.AN_run = async function(taskKey){
    const s = ($("anRangeStart")||{}).value || "";
    const e = ($("anRangeEnd")||{}).value || "";
    if(!s || !e){ toast("请先选择时间区间", "err"); return; }
    if(e < s){ toast("结束月份不能早于开始月份", "err"); return; }
    const month = (s === e) ? s : `${s}~${e}`;
    const btn = event && event.target;
    if(btn){ btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 分析中…'; }

    // 预先生成批次号并传给后端，确保运行期间轮询能实时读到该批次每一步进度
    const curBatch = makeBatchNo(taskKey);
    A.progress = {批次号: curBatch, 时间区间: month, 当前步骤: "源数据体检", 进度: 5, 状态: "运行中", 耗时秒: 0};
    renderProgress();
    stopPoll();
    pollTimer = setInterval(async ()=>{
      const p = await pollOnce(curBatch);
      if(p && (p.状态 === "成功" || p.状态 === "失败")) stopPoll();
    }, 300);

    try{
      const r = await fetch("/api/analysis/run", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body: JSON.stringify({task_key: taskKey, month, batch_no: curBatch})
      });
      const j = await r.json();
      stopPoll();
      const batchNo = (j.data && j.data.batch_no) || j.batch_no || curBatch;
      if(j.ok){
        A.curTask = taskKey;
        A.curRangeStart = s; A.curRangeEnd = e;
        A.stats = j.data.stats;
        A.lastBatch = batchNo;
        A.snapshot = j.data.snapshot;
        let finalP = null;
        try{
          const pr = await fetch(`/api/analysis/progress?batch=${encodeURIComponent(batchNo)}`);
          const pj = await pr.json();
          if(pj.ok) finalP = pj.data;
        }catch(_e){}
        await smoothFinishProgress(finalP || {
          批次号: batchNo, 时间区间: month, 当前步骤: "完成", 进度: 100,
          状态: "成功", 耗时秒: j.data.elapsed_sec || 0, 规则快照: j.data.snapshot || ""
        });
        toast(`分析完成：共 ${j.data.rows} 单 · 耗时 ${j.data.elapsed_sec}s`, "ok");
        await loadResult();
      } else {
        await pollOnce(batchNo);
        toast(j.msg || "分析失败", "err");
      }
    }catch(e){ toast("网络错误："+e.message, "err"); }
    finally{
      stopPoll();
      if(btn){ btn.disabled = false; btn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.14v14l11-7-11-7z"/></svg>开始分析'; }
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
        <button class="btn btn-primary" onclick="AN_generateDelivery()"><svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M7 10l5 5 5-5M12 15V3" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>生成交差文件</button>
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
    html += `<div class="an-section-title"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" style="color:var(--gold)"><path d="M12 4l9 16H3L12 4zM12 10v4" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/><circle cx="12" cy="17" r=".9" fill="currentColor"/></svg> 异常清单（需人工判断）<span class="badge-count">${abnormal.length}</span></div>`;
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
      html += `<div class="an-empty">无异常订单</div>`;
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
    bindMonthPicker();
    setRangeValues(m, m, "this");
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

  /* =====================================================================
   * 一键关系（okrel）· 读订单库全量 → 补健康顾问/归属市场/健康值 → 下载
   * 2026-12-11 改版：不再上传文件，直接读 ods_youzan_order。
   * ===================================================================== */
  // 开始分析 → 后端读库匹配、写结果表 → 回统计，显示下载按钮
  window.OK_analyze = async function(){
    const wrap = $("anResult");
    if(wrap) wrap.innerHTML = '<div class="an-empty">正在读取订单库全量、匹配关系，请稍候…</div>';
    A.okError = "";
    try{
      const resp = await fetch("/api/onekey-relation/analyze", {
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body: JSON.stringify({})
      });
      const j = await resp.json();
      if(!resp.ok || !j.ok) throw new Error(j.msg || ("HTTP " + resp.status));
      A.okStats = j;
      toast(`完成：共 ${j.rows||0} 行 · 匹配 ${j.matched||0} · 未找到 ${j.not_found||0}`, "ok");
      if(wrap) wrap.innerHTML = `<div class="an-result-card"><div class="an-result-head">
        <h3>一键关系 · 分析完成</h3></div>
        <div class="an-stats">
          <div class="an-stat"><div class="n">${j.orders||0}</div><div class="l">订单数</div></div>
          <div class="an-stat"><div class="n">${j.rows||0}</div><div class="l">明细行数</div></div>
          <div class="an-stat"><div class="n">${j.matched||0}</div><div class="l">已匹配</div></div>
          <div class="an-stat err"><div class="n">${j.not_found||0}</div><div class="l">未找到</div></div>
          <div class="an-stat"><div class="n">${j.elapsed_sec||0}s</div><div class="l">耗时</div></div>
        </div>
        <p style="color:var(--sub);font-size:13px;margin-bottom:14px">数据源：订单库全量（不过滤状态/品类）。下载明细的字段与积分加钱购一致（12 列，健康值/健康值原因 收尾）。批次：${esc(j.batch||'')}</p>
        <button class="btn btn-primary an-ok-download" onclick="OK_download()">⬇ 下载结果（xlsx）</button>
      </div>`;
    }catch(e){
      toast(e.message, "err");
      A.okError = e.message;
      if(wrap) wrap.innerHTML = `<div class="an-result-card"><div class="an-ok-error">${esc(e.message)}</div></div>`;
    }finally{
      if(typeof renderTasks === "function") renderTasks();
    }
  };

  // 下载结果 xlsx（从结果表按批次导出，文件名 = 一键关系_批次.xlsx）
  window.OK_download = function(){
    if(!A.okStats || !A.okStats.batch){ toast("请先分析", "err"); return; }
    const a = document.createElement("a");
    a.href = "/api/onekey-relation/download/" + encodeURIComponent(A.okStats.batch);
    a.download = "";
    document.body.appendChild(a); a.click(); a.remove();
  };

  /* =====================================================================
   * 企微客户添加（qwkh）· 独立分支：不依赖时间区间，走 /api/qwkh/*
   * 结果：6 列明细（分页/搜索/市场筛选）+ 汇总表 + 导出 Excel
   * ===================================================================== */
  const Q = { batch: "", page: 1, size: 50, total: 0, kw: "", market: "", markets: [], rows: [], summary: [], running: false };

  window.QW_run = async function(){
    if(Q.running){ toast("正在处理中，请稍候", "err"); return; }
    Q.running = true;
    const btn = event && event.target;
    if(btn){ btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 处理中…'; }
    const wrap = $("anResult");
    if(wrap) wrap.innerHTML = '<div class="an-empty">正在读取企业微信源文件、匹配花名册与门店列表，请稍候…</div>';
    try{
      const r = await fetch("/api/qwkh/run", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({operator:"管理员"})
      });
      const j = await r.json();
      if(!j.ok){ toast(j.msg || "处理失败", "err"); if(wrap) wrap.innerHTML=""; return; }
      Q.batch = j.data.batch_no;
      Q.page = 1; Q.kw = ""; Q.market = "";
      toast(`处理完成：${j.data.rows} 行 · 匹配 ${j.data.matched} · 未找到 ${j.data.not_found} · ${j.data.elapsed_sec}s`, "ok");
      await QW_load();
    }catch(e){ toast("网络错误："+e.message, "err"); }
    finally{
      Q.running = false;
      if(btn){ btn.disabled = false; btn.innerHTML = '▶ 开始处理'; }
      loadTasks();
    }
  };

  async function QW_load(){
    if(!Q.batch) return;
    const qs = `batch=${encodeURIComponent(Q.batch)}&page=${Q.page}&size=${Q.size}&kw=${encodeURIComponent(Q.kw)}&market=${encodeURIComponent(Q.market)}`;
    try{
      const [rr, sr] = await Promise.all([
        fetch("/api/qwkh/result?" + qs),
        fetch("/api/qwkh/summary?batch=" + encodeURIComponent(Q.batch)),
      ]);
      const jr = await rr.json(), js = await sr.json();
      if(jr.ok){ Q.rows = jr.data.rows || []; Q.total = jr.data.total || 0; Q.markets = jr.data.markets || []; }
      if(js.ok){ Q.summary = js.data || []; }
    }catch(e){ console.error("加载企微结果失败", e); }
    QW_render();
  }

  function QW_render(){
    const wrap = $("anResult");
    if(!wrap || !Q.batch) return;
    const cols = ["添加人","归属市场","门店编码","门店名称","添加时间","来源"];
    const totalPages = Math.max(1, Math.ceil(Q.total / Q.size));
    let html = `
    <div class="an-result-card qw-card">
      <div class="an-result-head">
        <h3>企微客户添加 · 处理结果</h3>
        <span class="qw-batch">批次 ${esc(Q.batch)} · 共 ${Q.total} 条</span>
        <span class="spacer"></span>
        <a class="btn btn-ghost" href="/api/qwkh/download-detail?batch=${encodeURIComponent(Q.batch)}">⬇ 下载明细总表</a>
        <button class="btn btn-primary" onclick="QW_generateDelivery()"><svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M7 10l5 5 5-5M12 15V3" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>生成交差文件</button>
        <button class="btn btn-ghost" onclick="QW_loadLatest()">载入最近批次</button>
        <button class="btn btn-ghost" onclick="QW_close()">关闭</button>
      </div>
      <div class="qw-filters">
        <input type="text" id="qwKw" placeholder="搜索添加人/门店名称" value="${esc(Q.kw)}" oninput="QW_onKw(this.value)">
        <select id="qwMarket" onchange="QW_onMarket(this.value)">
          <option value="">全部市场</option>
          ${Q.markets.map(m=>`<option value="${esc(m)}" ${m===Q.market?'selected':''}>${esc(m)}</option>`).join("")}
        </select>
      </div>
      <div class="table-wrap"><table class="an-table qw-table">
        <thead><tr>${cols.map(c=>`<th>${esc(c)}</th>`).join("")}</tr></thead>
        <tbody>
        ${Q.rows.length ? Q.rows.map(r=>`<tr>${cols.map(c=>`<td>${esc(r[c]||"—")}</td>`).join("")}</tr>`).join("")
          : `<tr><td colspan="${cols.length}" class="an-empty">没有符合条件的记录</td></tr>`}
        </tbody>
      </table></div>
      <div class="qw-pager">
        <button class="btn btn-ghost" ${Q.page<=1?'disabled':''} onclick="QW_goto(${Q.page-1})">上一页</button>
        <span>第 ${Q.page} / ${totalPages} 页</span>
        <button class="btn btn-ghost" ${Q.page>=totalPages?'disabled':''} onclick="QW_goto(${Q.page+1})">下一页</button>
      </div>
      <div class="an-section-title">汇总（按添加人 + 门店名称）</div>
      <div class="table-wrap"><table class="an-table qw-sum">
        <thead><tr><th>添加人</th><th>门店名称</th><th>企微好友数</th></tr></thead>
        <tbody>${Q.summary.length ? Q.summary.map(s=>`<tr><td>${esc(s["添加人"]||"")}</td><td>${esc(s["门店名称"]||"")}</td><td><b>${esc(s["企微好友数"])}</b></td></tr>`).join("")
          : `<tr><td colspan="3" class="an-empty">暂无汇总</td></tr>`}</tbody>
      </table></div>
    </div>`;
    wrap.innerHTML = html;
  }

  /* ---------- 生成交差文件（按归属市场拆分 xlsx，与积分加钱购一致） ---------- */
  window.QW_generateDelivery = async function(){
    if(!Q.batch){ toast("请先运行处理，再生成交差文件", "err"); return; }
    toast("正在打开文件夹选择窗口…");
    let outDir = "";
    try{
      const r = await fetch("/api/delivery/browse_folder", {method:"POST"});
      const j = await r.json();
      if(j.ok && j.path){ outDir = j.path; }
      else if(j.msg && !j.msg.includes("取消")){
        const typed = prompt("无法弹出选择窗口，请粘贴输出文件夹的完整路径：", "");
        if(typed) outDir = typed.trim();
      } else {
        toast("已取消选择"); return;
      }
    }catch(e){ console.error(e); toast("选择文件夹失败", "err"); return; }
    if(!outDir) return;

    toast("正在生成交差文件，请稍候…");
    try{
      const r = await fetch("/api/qwkh/generate-delivery", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({batch:Q.batch, output_dir:outDir})
      });
      const j = await r.json();
      if(!j.ok){ toast(j.msg||"生成失败", "err"); return; }
      const d = j.data||{};
      toast(`已生成 ${d["总文件数"]} 份文件 / ${d["总记录数"]} 条 → ${outDir}`, "ok");
    }catch(e){ console.error(e); toast("生成失败："+e.message, "err"); }
  };

  let kwTimer = null;
  window.QW_onKw = function(v){
    Q.kw = v.trim(); Q.page = 1;
    clearTimeout(kwTimer);
    kwTimer = setTimeout(()=>QW_load(), 350);
  };
  window.QW_onMarket = function(v){ Q.market = v; Q.page = 1; QW_load(); };
  window.QW_goto = function(p){ Q.page = p; QW_load(); };
  window.QW_close = function(){ Q.batch=""; const w=$("anResult"); if(w) w.innerHTML=""; };
  window.QW_loadLatest = async function(){
    try{
      const r = await fetch("/api/qwkh/latest"); const j = await r.json();
      if(j.ok && j.data){ Q.batch = j.data.批次号; Q.page=1; Q.kw=""; Q.market=""; await QW_load(); }
      else toast("还没有处理过任何批次", "err");
    }catch(e){ toast("网络错误："+e.message, "err"); }
  };

  window.AN = A;
  window.AN_init = init;
})();
