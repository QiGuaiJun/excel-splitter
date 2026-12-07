/* 快速录入：上传 → 识别 → 逐条核对 → 确认入库 */
(function(){
  let preview = [];

  function el(id){ return document.getElementById(id); }
  function esc(s){ return String(s==null?"":s).replace(/[&<>"']/g,function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]; }); }

  async function loadStatus(){
    try{
      const res = await fetch("/api/quickentry/status").then(r=>r.json());
      const d = res.data||{};
      var modeText = d.image_mode==="vision" ? "视觉模型" :
                     (d.image_mode==="ocr" ? "本地OCR（可用）" : "不可用");
      el("qeStatus").innerHTML =
        "图片识别: " + modeText +
        " ｜ 视觉模型: " + (d.model_ready?"✅":"未装") +
        " ｜ 本地OCR: " + (d.ocr_ready?"✅":"❌") +
        (d.error?(" ｜ "+esc(d.error)):"");
    }catch(e){ el("qeStatus").textContent = "状态检查失败：" + e.message; }
  }

  // 识别返回的完整字段（顺序即展示顺序）；用户要求「展示识别到的所有信息」
  const REC_FIELDS = ["姓名","手机号","部门","市场","岗位","在职状态","入职时间","离职时间"];

  async function doRecognize(){
    const f = el("qeFile").files[0];
    if(!f){ alert("请先选择文件"); return; }
    el("qeResult").textContent = "识别中，请稍候（图片识别可能需要几十秒）...";
    const fd = new FormData(); fd.append("file", f);
    try{
      const res = await fetch("/api/quickentry/recognize",{method:"POST",body:fd}).then(r=>r.json());
      if(!res.ok){ el("qeResult").innerHTML = "❌ " + esc(res.msg||"识别失败"); return; }
      preview = res.data||[];
      el("qeResult").textContent = "识别到 " + preview.length + " 条，请核对后确认（下方表格显示全部识别字段）。";
      renderTable();
    }catch(e){ el("qeResult").textContent = "识别失败：" + e.message; }
  }

  function renderTable(){
    const labels = {UPDATE:"更新",NEED_CHECK:"待核对",NEW:"新增",MISSING:"缺信息"};
    if(!preview.length){
      el("qeTable").innerHTML=""; el("qeConfirm").style.display="none";
      el("qeRawWrap").style.display="none"; return;
    }
    // 全部识别字段列表头
    let h = '<table class="qe-table"><thead><tr>'
          + '<th style="width:78px">状态</th>'
          + REC_FIELDS.map(function(f){return '<th>'+esc(f)+'</th>';}).join("")
          + '<th>匹配/变更说明</th></tr></thead><tbody>';
    preview.forEach(function(p,i){
      const r = p.rec||{};
      const dis = p.action==="MISSING" ? "" : "readonly";
      const changes = Object.keys(p.new||{}).map(function(k){
        const ov=(p.old||{})[k]; return k+"："+(ov==null||ov===""?"空":ov)+" → "+p.new[k];
      }).join("；") || "—";
      const matchInfo = p.person_id ? ("匹配到花名册行 #"+p.person_id) : "未匹配到花名册（将新增）";
      const missInfo = (p.missing&&p.missing.length) ? (" ｜ ⚠ 缺少："+p.missing.join("、")) : "";
      const detail = matchInfo + " ｜ " + changes + missInfo;
      const ro = function(f){ return '<input value="'+esc(r[f]||"")+'" data-i="'+i+'" data-f="'+f+'" '+dis+'>'; };
      h += '<tr>'
        + '<td class="qe-'+String(p.action).toLowerCase()+'">'+labels[p.action]+'</td>'
        + REC_FIELDS.map(function(f){return '<td>'+ro(f)+'</td>';}).join("")
        + '<td class="qe-changes">'+esc(detail)+'</td></tr>';
    });
    h += '</tbody></table>';
    el("qeTable").innerHTML = h;
    // 允许编辑识别结果（缺信息必须补全）
    el("qeTable").querySelectorAll("input[data-i]").forEach(function(inp){
      inp.addEventListener("change",function(){
        const i=+inp.dataset.i, f=inp.dataset.f;
        if(!preview[i].rec) preview[i].rec={};
        preview[i].rec[f]=inp.value;
      });
    });
    // 原始识别信息（逐条全部字段 + OCR 读到的全部原始文字行），供用户核对
    const raws = preview.map(function(p,i){
      const r = Object.assign({}, p.rec||{});
      const lines = r._ocr_lines || [];
      delete r._ocr_lines;
      let s = "第 "+(i+1)+" 条（已识别字段）：\n" + JSON.stringify(r, null, 2);
      if(lines.length){
        s += "\n\n  OCR 读到的全部文字行（含未归类的字段，共 "+lines.length+" 行）：\n    "
           + lines.join("\n    ");
      }
      return s;
    });
    el("qeRaw").textContent = raws.join("\n\n");
    el("qeRawWrap").style.display = "block";
    el("qeConfirm").style.display = "inline-flex";
  }

  async function doConfirm(){
    // 有 MISSING（缺姓名/手机号）的条目阻止入库
    const bad = preview.filter(function(p){ return p.action==="MISSING"; });
    if(bad.length){ alert("还有 "+bad.length+" 条缺姓名或手机号，请补全后再试"); return; }
    const changes = preview.map(function(p){
      const c = {
        action:p.action, person_id:p.person_id,
        new:p.new||{}, "员工姓名":(p.rec&&p.rec.姓名)||"", "手机号":(p.rec&&p.rec.手机号)||""
      };
      return c;
    });
    el("qeResult").textContent = "入库中，完成后会自动跑一次治理...";
    try{
      const res = await fetch("/api/quickentry/confirm",{
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({changes:changes})
      }).then(r=>r.json());
      if(res.ok){
        const d=res.data||{};
        el("qeResult").innerHTML = "✅ 已入库。备份："+esc(d.backup_path)+"<br>治理："+esc(d.governance);
        preview=[]; renderTable();
      }else{
        el("qeResult").innerHTML = "❌ " + esc((res.data&&res.data.error)||res.msg||"入库失败");
      }
    }catch(e){ el("qeResult").textContent = "入库失败：" + e.message; }
  }

  window.QE_init = function(){
    loadStatus();
    el("qeRecognize").addEventListener("click", doRecognize);
    el("qeConfirm").addEventListener("click", doConfirm);
  };
  if(document.readyState==="loading") document.addEventListener("DOMContentLoaded", window.QE_init);
  else window.QE_init();
})();
