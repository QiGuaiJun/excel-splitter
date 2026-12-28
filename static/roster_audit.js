// -*- coding: utf-8 -*-
/* 花名册变更记录页：一人+一批次=一张卡片，时间倒序，实时筛选 + 后端分页 */
(function(){
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = s => String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  const state = { page:1, size:50, pages:1, kw:"", source:"", result:"", timer:null };

  async function api(path){
    const r = await fetch("/api/roster-audit/" + path);
    return r.json();
  }

  function qs(includePage){
    const p = new URLSearchParams();
    if(includePage){ p.set("page", state.page); p.set("size", state.size); }
    if(state.kw) p.set("kw", state.kw);
    if(state.source) p.set("source", state.source);
    if(state.result) p.set("result", state.result);
    return p.toString();
  }

  function renderSummary(d){
    const el = $("auditSummary"); if(!el) return;
    const bysrc = (d.by_source||[]).map(s=>`${esc(s.触发来源)} ${s.n}`).join(" · ");
    const byeng = (d.by_engine||[]).filter(e=>e.图像引擎).map(e=>`${esc(e.图像引擎)} ${e.n}`).join(" · ");
    el.innerHTML = `
      <div class="au-stat"><b>${d.batches||0}</b><span>操作批次</span></div>
      <div class="au-stat"><b>${d.changes||0}</b><span>字段改动</span></div>
      <div class="au-stat fail"><b>${d.failed||0}</b><span>失败记录</span></div>
      <div class="au-stat wide"><span>图像引擎：${byeng||"暂无图片录入"}</span></div>
      <div class="au-stat wide"><span>${bysrc||"暂无批次"}</span></div>`;
  }

  function renderField(f){
    const oldv = f.原值||"", newv = f.新值||"", typ = f.变更类型||"";
    let body;
    if(typ === "新增"){
      body = `<span class="au-sign plus">+</span> <span class="au-new">${esc(newv)}</span>`;
    }else if(typ === "删除"){
      body = `<span class="au-sign minus">−</span> <span class="au-new">${esc(oldv)}</span>`;
    }else{
      body = `<span class="au-old">${esc(oldv)}</span> <span class="au-arrow">→</span> <span class="au-new">${esc(newv)}</span>`;
    }
    return `<div class="au-field"><span class="au-fname">${esc(f.字段名)}</span><span class="au-fval">${body}</span></div>`;
  }

  function renderCards(cards){
    const el = $("auditCardList"); if(!el) return;
    if(!cards.length){ el.innerHTML = '<div class="au-empty">没有符合条件的变更记录</div>'; return; }
    el.innerHTML = cards.map(c=>{
      const fail = c.结果 === "失败";
      const meta = [
        esc((c.时间||"").slice(0,16)),
        esc(c.触发来源||""),
        "批次 #" + c.批次ID,
        c.操作人 ? esc(c.操作人) : "",
        c.图像引擎 ? `<span class="au-engine ${c.图像引擎==='Qwen3-VL'?'vision':''}">${esc(c.图像引擎)}</span>` : ""
      ].filter(Boolean).map((x,i)=> i===0 ? x : `<span class="au-dot">·</span>${x}`).join("");
      const identity = [c.所在部门, c.岗位角色, c.在职状态].filter(Boolean);
      return `<div class="au-card ${fail?'fail':''}">
        <div class="au-card-head">
          <div class="au-card-id"><span class="au-name">${esc(c.员工姓名||"（无姓名）")}</span>
            <span class="au-phone">${esc(c.识别手机号||"")}</span></div>
          <span class="au-result ${fail?'fail':''}">${esc(c.结果||"")}</span>
        </div>
        ${identity.length ? `<div class="au-identity">
          ${c.所在部门?`<span class="au-id-dept">${esc(c.所在部门)}</span>`:""}
          ${c.岗位角色?`<span class="au-id-role">${esc(c.岗位角色)}</span>`:""}
          ${c.在职状态?`<span class="au-id-status ${c.在职状态==='离职'?'off':''}">${esc(c.在职状态)}</span>`:""}
        </div>` : ""}
        <div class="au-card-meta">${meta}</div>
        ${fail
          ? (()=>{ const fr = c.失败原因||"失败";
              const isConflict = /^(姓名不一致|编码不一致|姓名\/编码不一致)/.test(fr);
              return `<div class="au-fail-reason${isConflict?' code-conflict':''}">${isConflict?'⚠ ':''}${esc(fr)}${c.来源凭证?`（${esc(c.来源凭证)}）`:""}</div>`; })()
          : `<div class="au-card-fields">${(c.fields||[]).map(renderField).join("")}</div>`}
      </div>`;
    }).join("");
  }

  function renderPager(d){
    const el = $("auditPager"); if(!el) return;
    if(d.pages <= 1){ el.innerHTML = `<div class="au-pager-info">共 ${d.total} 条变更 · ${d.pages} 页</div>`; return; }
    el.innerHTML = `
      <button class="btn btn-ghost" type="button" onclick="AU_page(${d.page-1})" ${d.page<=1?'disabled':''}>上一页</button>
      <span class="au-pager-info">第 ${d.page} / ${d.pages} 页 · 共 ${d.total} 条变更</span>
      <button class="btn btn-ghost" type="button" onclick="AU_page(${d.page+1})" ${d.page>=d.pages?'disabled':''}>下一页</button>`;
  }

  async function AU_load(){
    const j = await api("cards?" + qs(true));
    if(j.ok){
      state.pages = j.data.pages; state.page = j.data.page;
      renderCards(j.data.cards);
      renderPager(j.data);
    }
  }

  window.AU_onSearch = function(){
    clearTimeout(state.timer);
    state.timer = setTimeout(()=>{
      state.kw = $("auditKw").value.trim();
      state.page = 1; AU_load();
    }, 300);
  };
  window.AU_onFilter = function(){
    state.source = $("auditSource").value;
    state.result = $("auditResult").value;
    state.page = 1; AU_load();
  };
  window.AU_page = function(n){
    if(n < 1 || n > state.pages) return;
    state.page = n; AU_load();
    $("auditCardList").scrollIntoView({behavior:"smooth", block:"start"});
  };
  window.AU_reset = function(){
    clearTimeout(state.timer);
    state.kw = ""; state.source = ""; state.result = ""; state.page = 1;
    $("auditKw").value = ""; $("auditSource").value = ""; $("auditResult").value = "";
    AU_load();
  };
  window.AU_export = function(){
    window.location.href = "/api/roster-audit/export?" + qs(false);
  };

  window.AU_init = async function(){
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
  // 顶栏全局刷新：重拉汇总 + 当前筛选条件下的卡片（保留筛选与分页）
  window.AU_refresh = async function(){
    const j = await api("summary");
    if(j.ok) renderSummary(j.data);
    await AU_load();
  };
})();
