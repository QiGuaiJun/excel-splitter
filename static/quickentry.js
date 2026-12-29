/* 快速录入：上传 → 识别 → 逐条核对 → 确认入库 */
(function(){
  let preview = [];
  let lastEngine = "";

  function el(id){ return document.getElementById(id); }
  function esc(s){ return String(s==null?"":s).replace(/[&<>"']/g,function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]; }); }

  async function loadStatus(){
    try{
      const [res, autoRes] = await Promise.all([
        fetch("/api/quickentry/status").then(r=>r.json()),
        fetch("/api/quickentry/auto-status").then(r=>r.json()).catch(function(){ return {ok:false}; })
      ]);
      const d = res.data||{};
      const a = (autoRes && autoRes.data) || {};
      var modeText = d.image_mode==="vision" ? "视觉模型" :
                     (d.image_mode==="ocr" ? "本地OCR（可用）" : "不可用");
      var html = "图片识别: " + modeText +
        " ｜ 视觉模型: " + (d.model_ready?"✅":"未装") +
        " ｜ 本地OCR: " + (d.ocr_ready?"✅":"❌") +
        (d.error?(" ｜ "+esc(d.error)):"");
      if(autoRes && autoRes.ok){
        html += "<br>自动录入（已录入目录）: " + (a.running ? "运行中" : "未运行") +
          " ｜ 待录入 " + (a.pending_count||0) + " 张 ｜ 已完成 " + (a.done_count||0) + " 张";
        const items = (a.pending_files||[]).filter(function(f){ return f.status; });
        if(items.length){
          const label = {conflict:"待人工核对", failed:"失败待重试", written:"已写库待治理重试",
                         planning:"处理中", mapping_missing:"市场映射缺失（待补充映射）"};
          html += "<div class=\"qe-auto-list\">" + items.map(function(f){
            return "· " + esc(f.file) + "：" + esc(label[f.status] || f.status) +
              (f.error ? "（" + esc(f.error) + "）" : "");
          }).join("<br>") + "</div>";
        }
      }
      el("qeStatus").innerHTML = html;
    }catch(e){ el("qeStatus").textContent = "状态检查失败：" + e.message; }
  }

  // 识别返回的完整字段（顺序即展示顺序）；用户要求「展示识别到的所有信息」
  const REC_FIELDS = ["姓名","手机号","部门","市场","岗位","在职状态","入职时间","离职时间",
                      "岗位编码","门店编码"];
  // 识别字段(短名) → 花名册原值字段(长名)，用于取「原始」行
  const OLD_KEY = {"姓名":"员工姓名","手机号":"手机号码","部门":"所在部门","市场":"归属市场",
                   "岗位":"岗位角色","在职状态":"在职状态","入职时间":"入职时间","离职时间":"离职时间",
                   "岗位编码":"岗位编码","门店编码":"门店编码"};
  function oldVal(old, f){
    const v = old[OLD_KEY[f]] !== undefined ? old[OLD_KEY[f]] : old[f];
    return v == null ? "" : String(v);
  }

  async function doRecognize(){
    const f = el("qeFile").files[0];
    if(!f){ alert("请先选择文件"); return; }
    el("qeResult").textContent = "识别中，请稍候（图片识别可能需要几十秒）...";
    const fd = new FormData(); fd.append("file", f);
    try{
      const res = await fetch("/api/quickentry/recognize",{method:"POST",body:fd}).then(r=>r.json());
      if(!res.ok){ el("qeResult").innerHTML = "❌ " + esc(res.msg||"识别失败"); return; }
      preview = res.data||[];
      lastEngine = res.engine||"";
      const mapWarn = preview.filter(function(p){
        return p.rec && p.rec._mapping_missing && p.rec._mapping_missing.length;
      });
      el("qeResult").textContent = "识别到 " + preview.length + " 条（引擎：" + (lastEngine||"—") + "），请核对后确认（下方新识别字段可改，确认时按修改后的值重新匹配）。" +
        (mapWarn.length ? " ⚠ 有市场不在映射表，请核对识别结果或补充市场映射。" : "");
      renderTable();
    }catch(e){ el("qeResult").textContent = "识别失败：" + e.message; }
  }

  function renderTable(){
    const labels = {UPDATE:"更新",NEED_CHECK:"待核对",NEW:"新增",MISSING:"缺信息"};
    if(!preview.length){
      el("qeTable").innerHTML=""; el("qeConfirm").style.display="none";
      el("qeRawWrap").style.display="none"; return;
    }
    // 每条记录两行：原始记录（花名册现值）/ 新识别记录（可编辑），上下对比
    let h = '<div class="qe-table-scroll"><table class="qe-table"><thead><tr>'
          + '<th style="width:72px">状态</th>'
          + '<th style="width:66px">行</th>'
          + REC_FIELDS.map(function(f){return '<th>'+esc(f)+'</th>';}).join("")
          + '<th style="min-width:220px">匹配/变更说明</th></tr></thead><tbody>';
    preview.forEach(function(p,i){
      const r = p.rec||{};
      const old = p.old||{};
      const hasOld = !!p.person_id;
      // 所有识别字段都可改（2026-12-28：原来只有 MISSING 可编辑、其它全部被锁只读，
      // 且 MISSING 又被确认按钮拦截 → 人工根本改不了任何字段）
      const dis = "";
      const changes = Object.keys(p.new||{}).map(function(k){
        const ov=old[k]; return k+"："+(ov==null||ov===""?"空":ov)+" → "+p.new[k];
      }).join("；") || "—";
      const matchInfo = p.person_id ? ("匹配到花名册行 #"+p.person_id) : "未匹配到花名册（将新增）";
      const missInfo = (p.missing&&p.missing.length) ? (" ｜ ⚠ 缺少："+p.missing.join("、")) : "";
      const mapMiss = (r._mapping_missing && r._mapping_missing.length)
        ? (" ｜ ⚠ 市场映射表缺少：" + r._mapping_missing.join("、") + "（请补充映射）") : "";
      const detail = matchInfo + " ｜ " + changes + missInfo + mapMiss;
      // 行1：原始记录（只读）
      const origCells = REC_FIELDS.map(function(f){
        var v = hasOld ? oldVal(old,f) : "";
        return '<td class="qe-orig">'+(v===""? '<span class="qe-empty">空</span>' : esc(v))+'</td>';
      }).join("");
      // 行2：新识别记录（可编辑）
      const ro = function(f){ return '<input value="'+esc(r[f]||"")+'" data-i="'+i+'" data-f="'+f+'" '+dis+'>'; };
      const newCells = REC_FIELDS.map(function(f){return '<td>'+ro(f)+'</td>';}).join("");
      h += '<tr class="qe-row-group">'
        + '<td rowspan="2" class="qe-'+String(p.action).toLowerCase()+'">'+labels[p.action]+'</td>'
        + '<td class="qe-rowtag qe-rowtag-old">原始</td>'
        + origCells
        + '<td class="qe-changes" rowspan="2">'+esc(detail)+'</td></tr>'
        + '<tr class="qe-row-new">'
        + '<td class="qe-rowtag qe-rowtag-new">新识别</td>'
        + newCells + '</tr>';
    });
    h += '</tbody></table></div>';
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

  function missingFields(rec){
    const miss = [];
    if(!String((rec && rec.姓名) || "").trim()) miss.push("姓名");
    var ph = String((rec && rec.手机号) || "").trim()
      .replace(/[\s-]/g, "").replace(/^\+?86/, "");
    if(!/^1\d{10}$/.test(ph)) miss.push("手机号");
    return miss;
  }

  async function postConfirm(force){
    const records = preview.map(function(p){ return Object.assign({}, p.rec || {}); });
    return await fetch("/api/quickentry/confirm",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({records: records, engine: lastEngine, force: !!force})
    }).then(function(r){ return r.json(); });
  }

  async function doConfirm(){
    if(!preview.length) return;
    // 以编辑后的 rec 为准检查必填（不再看匹配阶段冻结的 action）
    const bad = preview.map(function(p,i){ return {i:i, miss:missingFields(p.rec)}; })
                       .filter(function(x){ return x.miss.length; });
    if(bad.length){
      alert("还有 " + bad.length + " 条缺姓名或手机号（第 " +
            bad.map(function(x){ return x.i+1; }).join("、") + " 条），请补全后再试");
      return;
    }
    el("qeResult").textContent = "入库中，完成后会自动跑一次治理...";
    try{
      let res = await postConfirm(false);
      if(!res.ok && res.need_confirm){
        const lines = ((res.data && res.data.conflicts) || []).map(function(c){
          return "第" + (c.index+1) + "条 " + (c.name || c.phone) + "：" +
            (c.conflicts || []).map(function(x){
              return x.字段 + " 截图=" + x.截图值 + " 主档=" + x.主档值;
            }).join("；");
        });
        if(!window.confirm("发现与主档不一致：\n" + lines.join("\n") +
                           "\n\n仍要按识别结果覆盖主档吗？")){
          el("qeResult").textContent = "已取消入库（未写入）";
          return;
        }
        res = await postConfirm(true);
      }
      if(res.ok){
        const d = res.data || {};
        el("qeResult").innerHTML = "✅ 已入库。备份：" + esc(d.backup_path || "—") +
          "<br>治理：" + esc(d.governance || "");
        preview = []; lastEngine = ""; renderTable();
      }else{
        el("qeResult").innerHTML = "❌ " + esc((res.data && res.data.error) || res.msg || "入库失败");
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
