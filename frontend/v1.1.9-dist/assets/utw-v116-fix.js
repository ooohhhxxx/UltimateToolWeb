/* v1.1.16 前端补充（只操作 DOM / 不改打包产物）：
 * 1) 设置页日志说明与 v1.1.15 起的 2MB 轮转 / 启动清理 实际行为对齐
 * 2) 关闭窗口行为移除未实现的「最小化到托盘」选项（当前桌面壳关闭即退出并完成数据清理）
 */
(function () {
  function fixRows() {
    var rows = document.querySelectorAll(".set-row");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var b = row.querySelector(".k b");
      if (!b) continue;
      var label = b.textContent.trim();
      var desc = row.querySelector(".k span");
      if (label === "运行日志") {
        if (desc && desc.getAttribute("data-utw-v116") !== "1") {
          desc.textContent = "用户目录 ultimatetool_web.log，单个 2MB 自动轮转（保留 3 份历史）";
          desc.setAttribute("data-utw-v116", "1");
        }
      } else if (label === "日志保留天数") {
        if (desc && desc.getAttribute("data-utw-v116") !== "1") {
          desc.textContent = "超期轮转历史在下次启动时清理，选「永久」则不清理";
          desc.setAttribute("data-utw-v116", "1");
        }
      } else if (label === "关闭窗口时") {
        var sel = row.querySelector("select");
        if (!sel) continue;
        var opts = sel.querySelectorAll("option");
        for (var j = opts.length - 1; j >= 0; j--) {
          if (opts[j].textContent.trim() === "最小化到托盘") {
            opts[j].parentNode.removeChild(opts[j]);
          }
        }
        if (sel.getAttribute("data-utw-v116") !== "1") {
          sel.setAttribute("data-utw-v116", "1");
          if (!sel.value || sel.value === "最小化到托盘") {
            sel.value = "直接退出";
            try {
              sel.dispatchEvent(new Event("change", { bubbles: true }));
            } catch (e) {}
          }
        }
        if (desc && desc.getAttribute("data-utw-v116") !== "1") {
          desc.textContent = "点 ✕ 后直接退出并完成数据清理";
          desc.setAttribute("data-utw-v116", "1");
        }
      }
    }
  }

  var pending = false;
  function schedule() {
    if (pending) return;
    pending = true;
    (window.requestAnimationFrame || window.setTimeout)(function () {
      pending = false;
      fixRows();
    }, 0);
  }

  try {
    new MutationObserver(schedule).observe(document.documentElement, {
      childList: true,
      subtree: true
    });
  } catch (e) {}
  window.addEventListener("hashchange", schedule);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", schedule);
  else schedule();
})();
