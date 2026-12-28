// -*- coding: utf-8 -*-
/* 顶栏「刷新」按钮 · 全局刷新当前模块（2026-12-28）
 *
 * 背景：此前刷新页面数据必须按 F5，会整页重载、丢失当前模块的筛选/展开/滚动位置。
 * 用法：顶栏右上角 #btnRefresh → refreshCurrentModule()。
 *   - 按 currentModule 调对应模块的 *_refresh()（各模块自己负责重新 fetch 服务端数据）；
 *   - 不整页 reload；完成后顺带刷新左下角健康状态；
 *   - 各模块未提供 refresh 时退回重新执行其初始化入口（见 sources.js MODULES）。
 */
(function () {
  "use strict";
  const $ = id => document.getElementById(id);

  function toast(msg, type) {
    if (typeof window.toast === "function") { window.toast(msg, type); return; }
    const t = document.createElement("div");
    t.className = "toast " + (type || "");
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 2600);
  }

  const REFRESH = {
    sources:     () => window.SRC_refresh && window.SRC_refresh(),
    quickentry:  () => window.QE_refresh && window.QE_refresh(),
    audit:       () => window.AU_refresh && window.AU_refresh(),
    distribute:  () => window.DIST_refresh && window.DIST_refresh(),
    logs:        () => window.LOG_refresh && window.LOG_refresh(),
    analysis:    () => window.AN_refresh && window.AN_refresh(),
    exceptions:  () => window.EX_refresh && window.EX_refresh(),
    desensitize: () => window.DES_refresh && window.DES_refresh(),
  };

  window.refreshCurrentModule = async function () {
    const mod = (typeof currentModule !== "undefined") ? currentModule : "distribute";
    const fn = REFRESH[mod];
    const btn = $("btnRefresh");
    if (!fn) { toast("当前页面暂无可刷新的数据"); return; }
    if (btn && btn.dataset.busy === "1") return;
    if (btn) {
      btn.dataset.busy = "1";
      btn.classList.add("loading");
      btn.disabled = true;
    }
    try {
      const ret = await fn();
      if (typeof window.refreshHealth === "function") {
        try { await window.refreshHealth(); } catch (e) { /* 健康检测失败不影响刷新结果 */ }
      }
      if (ret === false) toast("全表脱敏为本地文件处理，无服务端数据可刷新", "ok");
      else toast("已刷新当前模块", "ok");
    } catch (e) {
      console.error("刷新当前模块失败", e);
      toast("刷新失败：" + ((e && e.message) || e), "err");
    } finally {
      if (btn) {
        btn.dataset.busy = "";
        btn.classList.remove("loading");
        btn.disabled = false;
      }
    }
  };
})();
