// -*- coding: utf-8 -*-
/* 花名册变更记录页：批次列表 + 字段明细 + 个人轨迹 + 导出 */
(function(){
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = s => String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  let curBatch = null;  // 当前选中的批次ID

  async function api(path){
    const r = await fetch("/api/roster-audit/" + path);
    return r.json();
  }

  function renderSummary(d){
    const el = $("auditSummary"); if(!el) return;
    const bysrc = (d.by_source||[]).map(s=>`${esc(s.触发来源)} ${s.n}`).join(" · ");
    el.innerHTML = `
      <div class="au-stat"><b>${d.batches||0}</b><span>操作批次</span></div>
      <div class="au-stat"><b>${d.changes||0}</b><span>字段改动</span></div>
      <div class="au-stat fail"><b>${d.failed||0}</b><span>失败记录</span></div>
      <div class="au-stat wide"><span>${bysrc||"暂无批次"}</span></div>`;
  }

  function renderBatches(rows){
    const el = $("auditBatchList"); if(!el) return;
    if(!rows.length){ el.innerHTML = '<div class="au-empty">暂无批次</div>'; return; }
    el.innerHTML = rows.map(b=>{
      const fail = b.失败数 > 0;
      const cls = b.状态==="失败" ? "fail" : (fail ? "part" : "");
      return `<div class="au-batch ${cls} ${curBatch===b.批次ID?'sel':''}" data-bid="${b.批次ID}">
        <div class="au-batch-top"><span class="au-src">${esc(b.触发来源)}</span>
          <span class="au-status ${cls}">${esc(b.状态)}</span></div>
        <div class="au-batch-meta">${esc(b.开始时间||"")}</div>
        <div class="au-batch-sum">${esc(b.摘要||"")}</div>
        <div class="au-batch-foot"><span>共 ${b.处理总数}</span><span class="ok">成功 ${b.成功数}</span>
          <span class="${fail?'bad':''}">失败 ${b.失败数}</span></div>
      </div>`;
    }).join("");
    el.querySelectorAll("[data-bid]").forEach(node=>{
      node.onclick = ()=>{
        curBatch = +node.dataset.bid;
        renderBatches(rows);
        $("auditDetailHint").textContent = "批次 #" + curBatch;
        loadChanges("batch=" + curBatch);
      };
    });
  }

  function renderChanges(rows){
    const el = $("auditChangeList"); if(!el) return;
    if(!rows.length){ el.innerHTML = '<div class="au-empty">暂无明细</div>'; return; }
    el.innerHTML = `<table class="au-table"><thead><tr>
      <th>时间</th><th>姓名</th><th>字段</th><th>原值 → 新值</th><th>来源</th><th>结果</th>
      </tr></thead><tbody>` + rows.map(c=>{
      const fail = c.结果 === "失败";
      const change = fail
        ? `<span class="au-fail-reason">${esc(c.失败原因||"失败")}</span>`
        : `${esc(c.原值||"")} <span class="au-arrow">→</span> ${esc(c.新值||"")}`;
      return `<tr class="${fail?'fail':''}">
        <td class="au-t">${esc((c.时间||"").slice(5,16))}</td>
        <td>${esc(c.员工姓名||"")}<div class="au-sub">${esc(c.识别手机号||"")}</div></td>
        <td>${esc(c.字段名||"")}</td>
        <td>${change}</td>
        <td>${esc(c.触发来源||"")}<div class="au-sub">${esc(c.操作人||"")}</div></td>
        <td><span class="au-result ${fail?'fail':''}">${esc(c.结果)}</span></td>
      </tr>`;
    }).join("") + "</tbody></table>";
  }

  async function loadSummary(){
    const j = await api("summary");
    if(j.ok) renderSummary(j.data);
  }

  async function loadBatches(){
    const src = $("auditSource").value;
    const qs = src ? "?source=" + encodeURIComponent(src) : "";
    const j = await api("batches" + qs);
    if(j.ok) renderBatches(j.data);
  }

  async function loadChanges(qs){
    const j = await api("changes" + (qs ? "?" + qs : ""));
    if(j.ok) renderChanges(j.data);
  }

  window.AU_load = async function(){
    await loadBatches();
    const result = $("auditResult").value;
    let qs = "";
    if(curBatch) qs = "batch=" + curBatch;
    if(result) qs += (qs?"&":"") + "result=" + encodeURIComponent(result);
    $("auditDetailHint").textContent = curBatch ? ("批次 #"+curBatch) : "全部改动";
    await loadChanges(qs);
  };

  window.AU_personTrack = async function(){
    const kw = $("auditKw").value.trim();
    if(!kw){ alert("请输入姓名或手机号"); return; }
    const j = await api("person?kw=" + encodeURIComponent(kw));
    if(j.ok){
      $("auditDetailHint").textContent = "「" + kw + "」的轨迹（" + j.data.length + " 条）";
      renderChanges(j.data);
    }
  };

  window.AU_reset = function(){
    curBatch = null;
    $("auditSource").value = "";
    $("auditResult").value = "";
    $("auditKw").value = "";
    $("auditDetailHint").textContent = "全部改动";
    AU_load();
  };

  window.AU_export = function(){
    window.location.href = "/api/roster-audit/export";
  };

  window.AU_init = async function(){
    // 填充来源下拉
    const j = await api("summary");
    if(j.ok){
      renderSummary(j.data);
      const sel = $("auditSource");
      if(sel && sel.options.length <= 1){
        (j.data.by_source||[]).forEach(s=>{
          const o = document.createElement("option");
          o.value = s.触发来源; o.textContent = s.触发来源;
          sel.appendChild(o);
        });
      }
    }
    await AU_load();
  };
})();
