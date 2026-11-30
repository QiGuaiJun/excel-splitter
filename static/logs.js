// -*- coding: utf-8 -*-
/* 运行历史模块 · 展示数仓「分析任务」运行历史（analysis_run_log，3306 memberworkbench） */
(function(){
  "use strict";

  const LOG = { page:1, page_size:50, total:0, total_pages:1, list:[] };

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

  // 加载分析运行历史
  async function loadLogs(){
    const params = new URLSearchParams({ limit: String(LOG.page_size) });
    try{
      const r = await fetch("/api/analysis/run-log?" + params.toString());
      const j = await r.json();
      if(j.ok){
        LOG.list = j.data || [];
        LOG.total = LOG.list.length;
        renderList();
      } else {
        renderLoadError(j.msg || "接口返回异常");
      }
    }catch(e){
      renderLoadError("后端返回异常（通常是数据库未就绪）");
    }
  }

  function renderLoadError(msg){
    const el = $("logList");
    if(!el) return;
    el.innerHTML = `<div class="empty-state"><div class="big">⚠️</div>
      <div>运行记录读取失败</div>
      <div style="font-size:12.5px;margin-top:8px;color:#c0392b">${esc(msg)}</div>
      <button class="btn btn-ghost" type="button" style="margin-top:14px" onclick="LOG_refresh()">重试</button>
    </div>`;
  }

  function renderList(){
    const el = $("logList");
    if(!el) return;
    if(!LOG.list.length){
      el.innerHTML = `<div class="empty-state"><div class="big">🗂️</div>
        <div>暂无运行记录</div>
        <div style="font-size:12.5px;margin-top:6px">在「分析清单」点「开始分析」后，运行结果会记录在这里</div>
      </div>`;
      return;
    }
    el.innerHTML = LOG.list.map(log => {
      const unr = Number(log.商品未识别 || 0);
      const unrHtml = unr > 0
        ? `<div class="log-duration" title="商品名在字典里查不到，已静默跳过">${unr} 未识别</div>`
        : `<div class="log-duration">—</div>`;
      return `
        <div class="log-row">
          <div class="log-time">${fmtTime(log.created_at)}</div>
          <div class="log-source">${esc(log.任务名称 || log.任务ID || "-")}</div>
          <div class="log-channel"><span class="channel-tag">${esc(log.时间区间 || "-")}</span></div>
          <div class="log-status"><span class="status-ok">${esc(log.状态 || "成功")}</span></div>
          <div class="log-rows">${log.订单总数 || 0} 单</div>
          <div class="log-duration">${log.异常 || 0} 异常</div>
          ${unrHtml}
        </div>`;
    }).join("");
  }

  window.LOG_refresh = function(){ loadLogs(); };

  window.LOG_init = function(){
    loadLogs();
  };
})();
