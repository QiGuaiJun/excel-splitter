// -*- coding: utf-8 -*-
/* 顶栏「刷新」按钮 · 整页重载（2026-12-28）
 *
 * 用户偏好的刷新方式：跟 F5 一样整页重载，拿到全部最新数据与最新前端代码，
 * 但重载后自动回到刷新前所在的模块（不强制跳回「数据分发」）。
 * 用法：顶栏右上角 #btnRefresh → refreshCurrentModule()。
 *   - 点击时把 currentModule 记进 sessionStorage，然后 location.reload()；
 *   - 页面重载完成后读取并清除该键，调 goModule(mod) 回到原模块；
 *   - 分发向导的文件/拆分状态在整页重载后会丢失（与 F5 一致），其余模块的
 *     列表数据由各自 init 重新拉取。
 */
(function () {
  "use strict";
  const RETURN_KEY = "wb_reload_module";
  const MODULES = ["sources", "quickentry", "audit", "distribute",
                   "logs", "analysis", "exceptions", "desensitize"];

  window.refreshCurrentModule = function () {
    try {
      const mod = (typeof currentModule !== "undefined") ? currentModule : "distribute";
      if (MODULES.indexOf(mod) >= 0) sessionStorage.setItem(RETURN_KEY, mod);
    } catch (e) {
      /* 隐私模式等禁用 storage 时：直接重载即可 */
    }
    location.reload();
  };

  function restoreModule() {
    let mod = "";
    try {
      mod = sessionStorage.getItem(RETURN_KEY) || "";
      sessionStorage.removeItem(RETURN_KEY);
    } catch (e) {
      return;
    }
    if (!mod || MODULES.indexOf(mod) < 0) return;
    if (typeof window.goModule !== "function") return;
    try {
      window.goModule(mod);
    } catch (e) {
      console.error("恢复刷新前模块失败", e);
    }
  }

  if (document.readyState === "loading") {
    // 本文件在底部同步加载，之后还有一段内联启动脚本（goStep(1)）；
    // DOMContentLoaded 晚于它触发，此时 goModule 已就绪，恢复不会被 goStep 覆盖。
    document.addEventListener("DOMContentLoaded", restoreModule);
  } else {
    setTimeout(restoreModule, 0);
  }
})();
