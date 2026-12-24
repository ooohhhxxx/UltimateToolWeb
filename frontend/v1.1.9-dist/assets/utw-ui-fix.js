/* 前端 DOM 补充脚本（原 utw-v116-fix.js，v1.1.19 起改名 utw-ui-fix.js；只操作 DOM / 不改打包产物）：
 * 1) 设置页日志说明与 v1.1.15 起的 2MB 轮转 / 启动清理 实际行为对齐
 * 2) 关闭窗口行为说明与 v1.1.17 起的真实系统托盘实现对齐（保留「最小化到托盘」选项）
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
        // 保留「直接退出 / 最小化到托盘」两个选项（v1.1.17 已实现真实系统托盘）
        var hasTray = false;
        var opts = sel.querySelectorAll("option");
        for (var j = 0; j < opts.length; j++) {
          if (opts[j].textContent.trim() === "最小化到托盘") hasTray = true;
        }
        if (!hasTray) {
          var opt = document.createElement("option");
          opt.textContent = "最小化到托盘";
          sel.appendChild(opt);
        }
        if (desc && desc.getAttribute("data-utw-v117") !== "1") {
          desc.textContent = "点 ✕ 后隐藏到系统托盘，单击托盘图标恢复，右键可退出";
          desc.setAttribute("data-utw-v117", "1");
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
