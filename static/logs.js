// -*- coding: utf-8 -*-
/* 运行历史模块 · 展示「分析批次」（analysis_batch，3306 memberworkbench）
 *
 * 相对于旧版的关键改动：
 * 1. 改读 analysis_batch —— 每次「开始分析」= 一个批次，有开始/结束/耗时/步骤/进度；
 * 2. 失败也会留痕（旧版只在成功路径写日志，失败从历史里彻底消失）；
 * 3. 每条可点开看详情（区间、订单数、异常数、规则快照、失败原因）。
 */
(function(){
  "use strict";

  const LOG = { list: [], cur: null, expanded: {} };

  function $(id){ return document.getElementById(id); }
  function esc(s){ if(s==null) return ""; const d=document.createElement("div"); d.textContent=s; return d.innerHTML; }
  function toast(msg, type){ const t=document.createElement("div"); t.className="toast "+(type||"ok"); t.textContent=msg; document.body.appendChild(t); setTimeout(()=>t.remove(),2500); }

  function fmtTime(s){
    if(!s) return "—";
    const d = new Date(s);
    if(isNaN(d.getTime())) return String(s);
    const pad = n=>String(n).padStart(2,"0");
    return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  async function loadLogs(){
    try{
      const r = await fetch("/api/analysis/batches?limit=80");
      const j = await r.json();
      if(j.ok){ LOG.list = j.data || []; renderList(); }
      else { renderLoadError(j.msg || "接口返回异常"); }
    }catch(e){
      renderLoadError("后端返回异常（通常是数据库未就绪）");
    }
  }

  function renderLoadError(msg){
    const el = $("logList");
    if(!el) return;
    el.innerHTML = `<div class="empty-state"><div class="big"><svg width="36" height="36" viewBox="0 0 24 24" fill="none"><path d="M12 4l9 16H3L12 4zM12 10v4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/><circle cx="12" cy="17" r="1" fill="currentColor"/></svg></div>
      <div>运行记录读取失败</div>
      <div style="font-size:12.5px;margin-top:8px;color:#c0392b">${esc(msg)}</div>
      <button class="btn btn-ghost" type="button" style="margin-top:14px" onclick="LOG_refresh()">重试</button>
    </div>`;
  }

  function statusTag(st){
    if(st === "成功") return `<span class="status-ok">成功</span>`;
    if(st === "失败") return `<span class="status-err">失败</span>`;
    return `<span class="status-run">${esc(st || "运行中")}</span>`;
  }

  function renderList(){
    const el = $("logList");
    if(!el) return;
    if(!LOG.list.length){
      el.innerHTML = `<div class="empty-state"><div class="big"><svg width="36" height="36" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.5"/><path d="M12 7v5l3.5 2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg></div>
        <div>暂无运行记录</div>
        <div style="font-size:12.5px;margin-top:6px">在「分析清单」点「开始分析」后，每次运行都会记成一个批次</div>
      </div>`;
      return;
    }
    el.innerHTML = LOG.list.map(b=>{
      const open = !!LOG.expanded[b.批次号];
      const detail = open ? `
        <div class="log-detail">
          <div class="ld-row"><span class="ld-k">批次号</span><span class="ld-v">${esc(b.批次号)}</span></div>
          <div class="ld-row"><span class="ld-k">时间区间</span><span class="ld-v">${esc(b.时间区间||"—")}</span></div>
          <div class="ld-row"><span class="ld-k">开始 / 结束</span><span class="ld-v">${fmtTime(b.开始时间)} → ${fmtTime(b.结束时间)}</span></div>
          <div class="ld-row"><span class="ld-k">耗时</span><span class="ld-v">${b.耗时秒||0} 秒</span></div>
          <div class="ld-row"><span class="ld-k">结果</span><span class="ld-v">${b.订单总数||0} 单 · 异常 ${b.异常数||0}</span></div>
          <div class="ld-row"><span class="ld-k">规则快照</span><span class="ld-v">${esc(b.规则快照||"—")}</span></div>
          <div class="ld-row"><span class="ld-k">触发人</span><span class="ld-v">${esc(b.触发人||"—")}</span></div>
          ${b.错误信息 ? `<div class="ld-row"><span class="ld-k">失败原因</span><span class="ld-v err">${esc(b.错误信息)}</span></div>` : ""}
          <div class="ld-actions">
            ${b.状态 === "成功" ? `<a class="ld-btn" href="/api/analysis/download?task_key=${encodeURIComponent(b.任务ID)}&batch=${encodeURIComponent(b.批次号)}">⬇ 下载这批明细</a>` : ""}
            <button class="ld-btn" onclick="LOG_viewResult('${esc(b.任务ID)}','${esc(b.批次号)}')">在分析清单中查看</button>
          </div>
        </div>` : "";
      return `
        <div class="log-item">
          <div class="log-row" onclick="LOG_toggle('${esc(b.批次号)}')">
            <div class="log-time">${fmtTime(b.开始时间 || b.created_at)}</div>
            <div class="log-source">${esc(b.任务ID || "-")}</div>
            <div class="log-channel"><span class="channel-tag">${esc(b.时间区间 || "-")}</span></div>
            <div class="log-status">${statusTag(b.状态)}</div>
            <div class="log-rows">${b.订单总数 || 0} 单</div>
            <div class="log-duration">${b.异常数 || 0} 异常</div>
            <div class="log-duration">${b.耗时秒 || 0}s</div>
            <div class="log-arrow">${open ? "▴" : "▾"}</div>
          </div>
          ${detail}
        </div>`;
    }).join("");
  }

  window.LOG_toggle = function(batchNo){
    LOG.expanded[batchNo] = !LOG.expanded[batchNo];
    renderList();
  };

  window.LOG_viewResult = function(taskKey, batchNo){
    // 跳到分析清单并把参数带过去（分析清单支持 batch 查询）
    if(typeof goModule === "function") goModule("analysis");
    if(window.AN && window.AN.showBatch) window.AN.showBatch(taskKey, batchNo);
    else toast("这批结果可在「分析清单」按区间查看");
  };

  window.LOG_refresh = function(){ return loadLogs(); };

  window.LOG_init = function(){
    loadLogs();
    // 有运行中的批次时，每 3 秒自动刷一次（进度可见）
    if(LOG.timer) clearInterval(LOG.timer);
    LOG.timer = setInterval(()=>{
      if(!document.querySelector('[data-module="logs"]')?.classList.contains("show")) return;
      if(LOG.list.some(b=>b.状态 === "运行中")) loadLogs();
    }, 3000);
  };
})();
