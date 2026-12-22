/* 设置 → 快捷键：「选中即复制」补充可切换开关（修复原版只有说明、没有开关的问题）
 * 状态存 localStorage["utweb.term.autoCopy"]：未设置或 "1" = 开启（与原版默认行为一致），"0" = 关闭。
 * 终端侧由 index-DXWJOkhb.js 中的补丁读取同一键：关闭后选中文字不再自动写入剪贴板（Ctrl+C / 右键菜单复制仍可用）。
 */
(function () {
  var KEY = "utweb.term.autoCopy";

  function isOn() {
    try { return localStorage.getItem(KEY) !== "0"; } catch (e) { return true; }
  }
  function setOn(on) {
    try { localStorage.setItem(KEY, on ? "1" : "0"); } catch (e) {}
  }

  function sync() {
    var cards = document.querySelectorAll(".card");
    for (var i = 0; i < cards.length; i++) {
      var card = cards[i];
      var hd = card.querySelector(".card-hd");
      if (!hd || hd.textContent.trim() !== "快捷键") continue;
      var rows = card.querySelectorAll(".set-row");
      for (var j = 0; j < rows.length; j++) {
        var row = rows[j];
        var b = row.querySelector("b");
        if (!b || b.textContent.trim() !== "选中即复制") continue;
        var btn = row.querySelector("button.sw[data-utw-autocopy]");
        if (!btn) {
          btn = document.createElement("button");
          btn.type = "button";
          btn.className = "sw";
          btn.setAttribute("data-utw-autocopy", "1");
          btn.setAttribute("role", "switch");
          btn.setAttribute("aria-label", "选中即复制");
          btn.addEventListener("click", function () {
            setOn(!isOn());
            sync();
          });
          row.appendChild(btn);
        }
        var on = isOn();
        if (btn.classList.contains("on") !== on) btn.classList.toggle("on", on);
        btn.setAttribute("aria-checked", on ? "true" : "false");
        btn.title = on
          ? "已开启：终端里选中文字后自动复制到剪贴板"
          : "已关闭：可用 Ctrl+C 或右键菜单「复制」";
      }
    }
  }

  var pending = false;
  function schedule() {
    if (pending) return;
    // 开关已注入时无需再扫描整页（Vue 切走设置页会销毁 DOM，开关消失后会自动恢复扫描）
    if (document.querySelector("button.sw[data-utw-autocopy]")) return;
    pending = true;
    (window.requestAnimationFrame || window.setTimeout)(function () {
      pending = false;
      sync();
    }, 0);
  }

  try {
    // 只观察元素增删（不观察文本/属性变化），避免无关重绘触发扫描
    new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) {}
  window.addEventListener("storage", schedule);
  window.addEventListener("hashchange", schedule);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", schedule);
  else schedule();
})();
