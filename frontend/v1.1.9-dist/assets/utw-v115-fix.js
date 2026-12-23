/* v1.1.15 前端补充（不改打包产物，仅操作 DOM / 调后端接口）：
 * 1) 设置 → 配置备份：更新说明文案并补「备份数据库」按钮（下载整库 SQLite 快照）
 * 2) 「打开官网」改走 POST /api/open-url，失败时弹出提示（原为 <a target=_blank>，打不开时没有任何反馈）
 */
(function () {
  function toast(msg, kind) {
    try {
      var wrap = document.querySelector(".toast-wrap");
      if (!wrap) {
        wrap = document.createElement("div");
        wrap.className = "toast-wrap";
        document.body.appendChild(wrap);
      }
      var el = document.createElement("div");
      el.className = "toast" + (kind ? " " + kind : "");
      el.textContent = msg;
      wrap.appendChild(el);
      setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
      }, 3200);
    } catch (e) {}
  }

  function enhanceBackupRow() {
    var rows = document.querySelectorAll(".set-row");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var b = row.querySelector(".k b");
      if (!b || b.textContent.trim() !== "配置备份") continue;
      var desc = row.querySelector(".k span");
      if (desc && desc.getAttribute("data-utw-v115") !== "1") {
        desc.textContent =
          "导出/导入设置、连接记录、知识库、场景、历史与审计（不含明文密码）；也可下载整库快照";
        desc.setAttribute("data-utw-v115", "1");
      }
      if (row.querySelector("button[data-utw-backupdb]")) continue;
      var btns = row.querySelectorAll("button");
      if (!btns.length) continue;
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn sm";
      btn.setAttribute("data-utw-backupdb", "1");
      btn.textContent = "备份数据库";
      btn.title =
        "下载完整数据库快照（含知识库、场景、历史、运行记录、审计与加密后的密码；换机或换 Windows 用户后密码需重新录入）";
      btn.addEventListener("click", function () {
        try {
          var a = document.createElement("a");
          a.href = "/api/backup/database";
          a.download = "";
          document.body.appendChild(a);
          a.click();
          a.remove();
          toast("正在生成数据库备份…", "ok");
        } catch (e) {
          toast("备份失败：" + (e && e.message ? e.message : e), "err");
        }
      });
      var last = btns[btns.length - 1];
      last.parentNode.insertBefore(btn, last.nextSibling);
    }
  }

  function openOfficial(ev) {
    var a = ev.currentTarget || ev.target;
    if (!a || !a.getAttribute) return;
    var href = a.getAttribute("href") || "";
    if (href.indexOf("ooohhhxxx.github.io/tool-site-web") < 0) return;
    ev.preventDefault();
    ev.stopPropagation();
    fetch("/api/open-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: href })
    })
      .then(function (r) {
        return r
          .json()
          .catch(function () {
            return {};
          })
          .then(function (d) {
            return { ok: r.ok, data: d };
          });
      })
      .then(function (res) {
        if (!res.ok || (res.data && res.data.ok === false)) {
          toast(
            "无法打开默认浏览器：" + ((res.data && res.data.error) || "请手动访问 " + href),
            "err"
          );
        }
      })
      .catch(function (e) {
        toast("无法打开默认浏览器：" + (e && e.message ? e.message : e), "err");
      });
  }

  function scan() {
    enhanceBackupRow();
    var links = document.querySelectorAll('a[href*="ooohhhxxx.github.io/tool-site-web"]');
    for (var i = 0; i < links.length; i++) {
      var a = links[i];
      if (a.getAttribute("data-utw-openurl") === "1") continue;
      a.setAttribute("data-utw-openurl", "1");
      a.addEventListener("click", openOfficial, true);
    }
  }

  var pending = false;
  function schedule() {
    if (pending) return;
    pending = true;
    (window.requestAnimationFrame || window.setTimeout)(function () {
      pending = false;
      scan();
    }, 0);
  }

  try {
    new MutationObserver(schedule).observe(document.documentElement, {
      childList: true,
      subtree: true
    });
  } catch (e) {}
  window.addEventListener("hashchange", schedule);
  window.addEventListener("storage", schedule);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", schedule);
  else schedule();
})();
