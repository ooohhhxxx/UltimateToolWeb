/* 前端 DOM 补充脚本（原 utw-v116-fix.js，v1.1.19 起改名 utw-ui-fix.js；只操作 DOM / 不改打包产物）：
 * 1) 设置页日志说明与 v1.1.15 起的 2MB 轮转 / 启动清理 实际行为对齐
 * 2) 关闭窗口行为说明与 v1.1.17 起的真实系统托盘实现对齐（保留「最小化到托盘」选项）
 * 3) 场景编排页注入「批量 / 循环」运行面板：变量集 dataset 批量运行、循环轮次/间隔/失败即停、
 *    停止、保存变量集到场景，并自绘运行状态与每次执行汇总（v1.1.21）；未保存提示/「保存并运行」/
 *    运行期禁用原运行按钮（v1.1.22）
 * 4) SSH 终端接管 ZMODEM `sz <文件>`：不依赖 SFTP / ZMODEM，改走 SSH 命令通道（v1.1.26 起为 wc + cat 流式，
 *    不再依赖设备的 base64；会话有 SFTP 时优先走 SFTP）取回文件并按下载保存位置落盘；相对路径按终端提示符里
 *    的当前目录解析（v1.1.23；v1.1.24 接入保存位置；v1.1.26 无参数 sz 给出用法提示、方向键翻历史/Tab 补全/
 *    粘贴后仍能识别）
 * 5) 下载保存位置（v1.1.24）：移除 SFTP 不可用提示条；设置页注入「下载路径」行（留空 = 每次弹「另存为」，
 *    填目录 = 直接保存且同名自动改名）；SFTP 单文件/打包与终端 sz 下载统一按此规则保存
 * 6) Modbus 快速读写地址提示（v1.1.27）：地址是协议地址（从 0 开始），手册上的 4xxxx/3xxxx 编号需换算
 *    （40001→0、30001→0）；在「快速读写」卡片下方注入说明并给地址输入框加悬停提示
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

  /* ---------------------------------------------------------------------------
   * 3) 场景编排：批量 / 循环运行面板（v1.1.21，纯 DOM 注入，不改原版 Vue 模板）
   *    - 按「已保存的场景」运行（编辑器里改了步骤请先点原「保存」）
   *    - 支持变量集 dataset 批量、循环轮次/间隔/失败即停；自行轮询 /api/scenario/status
   *      并在面板内绘制每次执行汇总（不依赖原页面运行状态，原页面状态仍照常显示最后一次普通运行）
   * ------------------------------------------------------------------------- */
  var SC = {
    open: false, boundSel: false, dirty: false,
    mode: "single", times: "1", interval: "0", stopOnFail: true, datasetText: "",
    run: null, running: false, busy: false, poll: null, notifiedId: "", statusText: "", loadedFor: ""
  };

  function scEsc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function scToast(msg, kind) {
    try {
      var box = document.getElementById("toasts");
      if (!box) return;
      var d = document.createElement("div");
      d.className = "toast " + (kind === "err" ? "err" : "ok");
      d.textContent = msg;
      box.appendChild(d);
      setTimeout(function () { try { box.removeChild(d); } catch (e) {} }, 3200);
    } catch (e) {}
  }

  function scPage() { return document.getElementById("page-scenario"); }
  function scSelectedId() {
    var page = scPage();
    if (!page) return "";
    var sel = page.querySelector(".sc-bar-bd select");
    return sel ? String(sel.value || "") : "";
  }
  function scEl(id) { var page = scPage(); return page ? page.querySelector("#" + id) : null; }

  // 解析变量集文本：JSON 数组，或每行一组 "k=v, k=v"
  function scParseDataset(text) {
    var t = String(text == null ? "" : text).trim();
    if (!t) return { list: [], error: "" };
    var NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;
    if (t.charAt(0) === "[") {
      var arr;
      try { arr = JSON.parse(t); } catch (e) { return { list: [], error: "变量集 JSON 解析失败：" + e.message }; }
      if (!Array.isArray(arr)) return { list: [], error: "变量集 JSON 必须是数组，例如 [{\"ms\":\"10\"}]" };
      var out = [];
      for (var i = 0; i < arr.length; i++) {
        var g = arr[i];
        if (!g || typeof g !== "object" || Array.isArray(g)) return { list: [], error: "第 " + (i + 1) + " 组不是对象" };
        var o = {}, ks = Object.keys(g);
        for (var k = 0; k < ks.length; k++) {
          if (!NAME_RE.test(ks[k])) return { list: [], error: "第 " + (i + 1) + " 组变量名不合法：" + ks[k] };
          o[ks[k]] = g[ks[k]];
        }
        out.push(o);
      }
      return { list: out, error: "" };
    }
    var lines = t.split(/\r?\n/), res = [];
    for (var n = 0; n < lines.length; n++) {
      var line = lines[n].trim();
      if (!line) continue;
      var parts = line.split(/[,，]/), obj = {}, got = 0;
      for (var p = 0; p < parts.length; p++) {
        var seg = parts[p].trim();
        if (!seg) continue;
        var eq = seg.indexOf("=");
        if (eq <= 0) return { list: [], error: "变量集第 " + (n + 1) + " 行格式应为 k=v（多个用逗号分隔）：" + line };
        var key = seg.slice(0, eq).trim(), val = seg.slice(eq + 1).trim();
        if (!NAME_RE.test(key)) return { list: [], error: "变量集第 " + (n + 1) + " 行变量名不合法：" + key };
        if ((val.charAt(0) === '"' && val.charAt(val.length - 1) === '"') ||
            (val.charAt(0) === "'" && val.charAt(val.length - 1) === "'")) val = val.slice(1, -1);
        obj[key] = val; got++;
      }
      if (!got) return { list: [], error: "变量集第 " + (n + 1) + " 行没有可识别的变量" };
      res.push(obj);
    }
    return { list: res, error: "" };
  }

  function scDatasetToText(list) {
    if (!Array.isArray(list) || !list.length) return "";
    var simple = true, lines = [];
    for (var i = 0; i < list.length; i++) {
      var g = list[i] || {}, ks = Object.keys(g), ps = [];
      for (var k = 0; k < ks.length; k++) {
        var v = String(g[ks[k]] == null ? "" : g[ks[k]]);
        if (/[,，=\r\n"']/.test(v)) simple = false;
        ps.push(ks[k] + "=" + v);
      }
      lines.push(ps.join(", "));
    }
    return simple ? lines.join("\n") : JSON.stringify(list);
  }

  function scVerdict(v) {
    return { pass: "通过", fail: "有失败", stopped: "已停止", running: "运行中", ok: "通过" }[v] || v || "未知";
  }

  function scRenderStatus() {
    var st = scEl("utw-sc-status"), res = scEl("utw-sc-results");
    if (!st || !res) return;
    var run = SC.run, txt = SC.statusText || "";
    if (run) {
      var items = run.items || [];
      if (SC.running) {
        var cur = run.current || {};
        txt = "运行中：第 " + (cur.round || 1) + " 轮" + (cur.case ? " · 第 " + cur.case + " 组" : "") +
          " · 已执行 " + (run.executions_done || 0) + "/" + (run.executions_planned == null ? "∞" : run.executions_planned) +
          " 次 · 通过 " + (run.passed || 0) + " · 失败 " + (run.failed || 0);
      } else if (!txt) {
        txt = "已结束：" + scVerdict(run.verdict) + " · 执行 " + (run.executions_done || items.length || 0) +
          " 次 · 通过 " + (run.passed || 0) + " · 失败 " + (run.failed || 0) +
          " · 用时 " + (run.duration_ms || 0) + " ms" + (run.note ? " · " + run.note : "");
      }
    }
    st.textContent = txt;
    if (!run || !items.length) { res.innerHTML = ""; return; }
    var show = items.length > 80 ? items.slice(items.length - 80) : items;
    var h = '<table style="width:100%;border-collapse:collapse;font-size:12px">' +
      '<thead><tr style="text-align:left;opacity:.72"><th>#</th><th>轮次</th><th>数据组</th><th>结果</th><th>通过</th><th>失败</th><th>用时(ms)</th><th>首个失败步骤 / 错误</th></tr></thead><tbody>';
    for (var i = 0; i < show.length; i++) {
      var it = show[i] || {};
      var bad = it.failed_step || it.error ? (it.failed_step || "") + (it.error ? "：" + it.error : "") : "-";
      h += '<tr style="border-top:1px solid rgba(128,128,128,.25)"><td>' + scEsc(it.index) + '</td><td>' + scEsc(it.round) +
        '</td><td>' + (it.case ? scEsc(it.case) : "-") + "</td><td>" + scEsc(scVerdict(it.verdict)) + "</td><td>" +
        scEsc(it.passed || 0) + "</td><td>" + scEsc(it.failed || 0) + "</td><td>" + scEsc(it.duration_ms || 0) +
        "</td><td>" + scEsc(bad).slice(0, 160) + "</td></tr>";
    }
    res.innerHTML = h + "</tbody></table>";
  }

  function scRefreshButtons() {
    var bRun = scEl("utw-sc-run"), bStop = scEl("utw-sc-stop"), bSaveRun = scEl("utw-sc-saverun");
    var active = !!(SC.busy || SC.running);
    if (bRun) bRun.disabled = active;
    if (bSaveRun) bSaveRun.disabled = active;
    if (bStop) bStop.disabled = !SC.running;
    // 面板运行期间禁用原页面「运行」按钮（两者共用同一后端运行槽，避免点了才报「已有场景在运行」）
    var page = scPage();
    if (page) {
      var bs = page.querySelectorAll(".sc-bar-bd button");
      for (var i = 0; i < bs.length; i++) {
        var b = bs[i];
        if (b.textContent.trim() !== "运行") continue;
        if (active) {
          if (b.getAttribute("data-utw-prev-disabled") == null) b.setAttribute("data-utw-prev-disabled", b.disabled ? "1" : "0");
          b.disabled = true;
        } else if (b.getAttribute("data-utw-prev-disabled") != null) {
          b.disabled = b.getAttribute("data-utw-prev-disabled") === "1";
          b.removeAttribute("data-utw-prev-disabled");
        }
      }
    }
  }

  function scUpdateDirtyBadge() {
    var d = scEl("utw-sc-dirty");
    if (d) d.style.display = SC.dirty ? "" : "none";
  }

  // 「保存并运行」：程序化点击原页面「保存」按钮，等保存请求落库后按面板参数运行
  function scSaveThenRun() {
    if (SC.busy || SC.running) return;
    var page = scPage(), saveBtn = null;
    if (page) {
      var bs = page.querySelectorAll(".sc-bar-bd button");
      for (var i = 0; i < bs.length; i++) { if (bs[i].textContent.trim() === "保存") { saveBtn = bs[i]; break; } }
    }
    if (!saveBtn || saveBtn.disabled) { scSetStatus("无法保存：请先填写场景名称并确保场景有步骤", "err"); return; }
    SC.busy = true; scSetStatus("正在保存场景…", ""); scRefreshButtons();
    try { saveBtn.click(); } catch (e) {}
    setTimeout(function () {
      SC.dirty = false; scUpdateDirtyBadge();
      SC.busy = false; scRefreshButtons();
      scStart();
    }, 800);
  }

  function scApplyRun(st) {
    SC.running = !!st.running;
    if (st.run) SC.run = st.run;
    if (!SC.running && SC.statusText && SC.statusText.indexOf("正在停止") === 0) SC.statusText = "";
    scRenderStatus();
    scRefreshButtons();
    if (!st.running && SC.poll) { clearTimeout(SC.poll); SC.poll = null; }
    if (!st.running && SC.run && SC.run.id && SC.notifiedId !== SC.run.id) {
      SC.notifiedId = SC.run.id;
      if (SC.run.verdict === "pass") scToast("场景运行通过", "ok");
      else if (SC.run.verdict === "fail") scToast("场景有 " + (SC.run.failed || 0) + " 步失败", "err");
      else if (SC.run.verdict === "stopped") scToast("场景已停止", "ok");
    }
  }

  function scPoll() {
    SC.poll = null;
    fetch("/api/scenario/status").then(function (r) { return r.json(); }).then(function (st) {
      scApplyRun(st || {});
      if (SC.running) SC.poll = setTimeout(scPoll, 400);
    }).catch(function () {
      if (SC.running) SC.poll = setTimeout(scPoll, 800);
    });
  }

  function scEnsurePolling() {
    if (!SC.poll) SC.poll = setTimeout(scPoll, 120);
  }

  function scReadInputs() {
    var mb = scEl("utw-sc-mode-batch"), ms = scEl("utw-sc-mode-single"),
        t = scEl("utw-sc-times"), iv = scEl("utw-sc-interval"),
        sf = scEl("utw-sc-stoponfail"), ds = scEl("utw-sc-dataset");
    if (mb && ms) SC.mode = mb.checked ? "batch" : "single";
    if (t) SC.times = String(t.value);
    if (iv) SC.interval = String(iv.value);
    if (sf) SC.stopOnFail = !!sf.checked;
    if (ds) SC.datasetText = String(ds.value || "");
  }

  function scSetStatus(text, kind) {
    SC.statusText = text || "";
    scRenderStatus();
    if (kind) scToast(text, kind);
  }

  function scLoadScenarioDataset(force) {
    var sid = scSelectedId(), ds = scEl("utw-sc-dataset");
    if (!sid) { if (ds) ds.value = ""; SC.datasetText = ""; SC.loadedFor = ""; return; }
    if (!force && SC.loadedFor === sid) return; // 已为该场景加载过，避免面板重开时覆盖尚未保存的输入
    SC.loadedFor = sid;
    fetch("/api/scenario/" + encodeURIComponent(sid)).then(function (r) { return r.ok ? r.json() : null; }).then(function (sc) {
      if (!sc || scSelectedId() !== sid) return;
      SC.datasetText = scDatasetToText(sc.dataset || []);
      var el = scEl("utw-sc-dataset");
      if (el) el.value = SC.datasetText;
    }).catch(function () {});
  }

  function scStart() {
    if (SC.busy || SC.running) return;
    var sid = scSelectedId();
    if (!sid) { scSetStatus("请先保存并选中一个场景，再使用批量 / 循环运行", "err"); return; }
    scReadInputs();
    var parsed = scParseDataset(SC.datasetText);
    if (parsed.error) { scSetStatus("变量集有误：" + parsed.error, "err"); return; }
    if (SC.mode === "batch" && !parsed.list.length) { scSetStatus("批量模式需要至少一行变量集（例如 ms=10）", "err"); return; }
    var times = parseInt(SC.times, 10), interval = parseInt(SC.interval, 10);
    if (isNaN(times) || times < 0 || times > 500) { scSetStatus("循环次数需为 0~500 的整数（0 表示持续运行直到停止或失败）", "err"); return; }
    if (isNaN(interval) || interval < 0 || interval > 3600000) { scSetStatus("轮间隔需为 0~3600000 的整数（毫秒）", "err"); return; }
    SC.busy = true; SC.statusText = "正在读取已保存的场景…"; scRenderStatus(); scRefreshButtons();
    fetch("/api/scenario/" + encodeURIComponent(sid)).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status)); return j;
      });
    }).then(function (sc) {
      var body = { scenario: sc, mode: SC.mode };
      if (SC.mode === "batch") body.dataset = parsed.list;
      // times=1 且间隔 0 且失败即停时，不带 loop，与普通运行等价
      if (times !== 1 || interval > 0 || !SC.stopOnFail) body.loop = { times: times, interval_ms: interval, stop_on_fail: SC.stopOnFail };
      return fetch("/api/scenario/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
        .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.error || ("HTTP " + r.status)); return j; }); });
    }).then(function (j) {
      SC.busy = false; SC.running = true; SC.notifiedId = "";
      SC.run = { id: j.run_id, verdict: "running", steps: [], items: [], total: 0, passed: 0, failed: 0, executions_done: 0, current: null };
      SC.statusText = "";
      scRenderStatus(); scRefreshButtons();
      SC.poll = setTimeout(scPoll, 250);
    }).catch(function (e) {
      SC.busy = false; scSetStatus("启动失败：" + e.message, "err"); scRefreshButtons();
    });
  }

  function scStop() {
    fetch("/api/scenario/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
      .then(function () { SC.statusText = "正在停止…"; scRenderStatus(); scEnsurePolling(); })
      .catch(function (e) { scSetStatus("停止失败：" + e.message, "err"); });
  }

  function scSaveDataset() {
    var sid = scSelectedId();
    if (!sid) { scSetStatus("请先保存并选中一个场景", "err"); return; }
    scReadInputs();
    var parsed = scParseDataset(SC.datasetText);
    if (parsed.error) { scSetStatus("变量集有误：" + parsed.error, "err"); return; }
    fetch("/api/scenario/" + encodeURIComponent(sid)).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.error || ("HTTP " + r.status)); return j; });
    }).then(function (sc) {
      return fetch("/api/scenario/save", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: sc.id, name: sc.name, description: sc.description || "", steps: sc.steps || [], dataset: parsed.list }) });
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.error || ("HTTP " + r.status)); return j; });
    }).then(function () {
      SC.datasetText = scDatasetToText(parsed.list);
      var el = scEl("utw-sc-dataset"); if (el) el.value = SC.datasetText;
      scSetStatus("变量集已保存到场景（" + parsed.list.length + " 组）", "ok");
    }).catch(function (e) { scSetStatus("保存变量集失败：" + e.message, "err"); });
  }

  function scRunOnce(fn) { try { fn(); } catch (e) { scSetStatus("操作失败：" + e.message, "err"); } }

  function injectScenarioPanel() {
    var page = scPage();
    if (!page) return;
    var barBd = page.querySelector(".sc-bar-bd");
    if (!barBd) return;

    // 3.1 工具条按钮：「停止」右侧插入「批量 / 循环」
    if (!page.querySelector("#utw-sc-batch-btn")) {
      var btn = document.createElement("button");
      btn.type = "button"; btn.id = "utw-sc-batch-btn"; btn.className = "btn sm";
      btn.textContent = "批量 / 循环";
      btn.title = "使用变量集批量运行，或按轮次循环执行已保存的场景";
      btn.addEventListener("click", function () {
        SC.open = !SC.open;
        var p = scEl("utw-sc-panel"); if (p) p.style.display = SC.open ? "" : "none";
        if (SC.open) {
          scLoadScenarioDataset();
          scRenderStatus(); scRefreshButtons(); scEnsurePolling();
        }
      });
      var stopBtn = null, bs = barBd.querySelectorAll("button");
      for (var i = 0; i < bs.length; i++) { if (bs[i].textContent.trim() === "停止") { stopBtn = bs[i]; break; } }
      if (stopBtn) stopBtn.parentNode.insertBefore(btn, stopBtn.nextSibling);
      else barBd.appendChild(btn);
    }

    // 3.2 面板：插在场景工具条卡片之后
    if (!page.querySelector("#utw-sc-panel")) {
      var wrap = document.createElement("div");
      wrap.id = "utw-sc-panel"; wrap.className = "card";
      wrap.style.cssText = "margin-top:10px;display:none";
      wrap.innerHTML =
        '<div class="card-bd" style="display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end">' +
        // 运行模式用单选按钮而不是 select：避免打乱页面内既有的 select 序号（原版步骤类型 select 是第 2 个）
        '<div class="fld" style="min-width:160px">运行模式<div style="display:flex;gap:12px;align-items:center;height:30px;font-size:13px">' +
        '<label style="display:flex;gap:4px;align-items:center"><input type="radio" name="utw-sc-mode" id="utw-sc-mode-single" value="single">单次</label>' +
        '<label style="display:flex;gap:4px;align-items:center"><input type="radio" name="utw-sc-mode" id="utw-sc-mode-batch" value="batch">批量（变量集）</label>' +
        "</div></div>" +
        '<label class="fld" style="width:110px">循环次数(0=持续)<input id="utw-sc-times" class="inp" type="number" min="0" max="500" step="1"></label>' +
        '<label class="fld" style="width:110px">轮间隔(ms)<input id="utw-sc-interval" class="inp" type="number" min="0" step="50"></label>' +
        '<label style="display:flex;gap:6px;align-items:center;height:32px;font-size:13px"><input id="utw-sc-stoponfail" type="checkbox">失败即停</label>' +
        '<div style="flex:1 1 100%">' +
        '<div style="font-size:12px;opacity:.72;margin-bottom:4px">变量集（批量模式使用；每行一组：k=v, k=v；也可粘贴 JSON 数组）。按已保存的场景运行，修改步骤后请先点「保存」。</div>' +
        '<textarea id="utw-sc-dataset" class="inp" rows="3" style="width:100%;resize:vertical;font-family:Consolas,monospace" placeholder="ms=10&#10;ms=20&#10;或 [{&quot;ms&quot;:&quot;10&quot;},{&quot;ms&quot;:&quot;20&quot;}]"></textarea>' +
        "</div>" +
        '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
        '<button type="button" id="utw-sc-run" class="btn primary sm">按此参数运行</button>' +
        '<button type="button" id="utw-sc-saverun" class="btn sm">保存并运行</button>' +
        '<button type="button" id="utw-sc-stop" class="btn sm" disabled>停止</button>' +
        '<button type="button" id="utw-sc-savedataset" class="btn sm">保存变量集到场景</button>' +
        '<button type="button" id="utw-sc-cleardataset" class="btn sm">清空变量集</button>' +
        '<span id="utw-sc-dirty" style="display:none;color:#b45309;font-size:12px;align-self:center">⚠ 编辑器有未保存修改：直接运行的是已保存版本，可点「保存并运行」</span>' +
        "</div>" +
        '<div id="utw-sc-status" style="flex:1 1 100%;font-size:13px;min-height:20px"></div>' +
        '<div id="utw-sc-results" style="flex:1 1 100%;max-height:240px;overflow:auto"></div>' +
        "</div>";
      var bar = page.querySelector(".sc-bar");
      if (bar && bar.parentNode) bar.parentNode.insertBefore(wrap, bar.nextSibling);
      else page.insertBefore(wrap, page.firstChild);

      // 恢复上次输入状态
      var mb = wrap.querySelector("#utw-sc-mode-batch"), ms = wrap.querySelector("#utw-sc-mode-single"),
          t = wrap.querySelector("#utw-sc-times"),
          iv = wrap.querySelector("#utw-sc-interval"), sf = wrap.querySelector("#utw-sc-stoponfail"),
          ds = wrap.querySelector("#utw-sc-dataset");
      mb.checked = SC.mode === "batch"; ms.checked = SC.mode !== "batch";
      t.value = SC.times; iv.value = SC.interval; sf.checked = !!SC.stopOnFail;
      ds.value = SC.datasetText;
      wrap.querySelector("#utw-sc-run").addEventListener("click", function () { scRunOnce(scStart); });
      wrap.querySelector("#utw-sc-saverun").addEventListener("click", function () { scRunOnce(scSaveThenRun); });
      wrap.querySelector("#utw-sc-stop").addEventListener("click", function () { scRunOnce(scStop); });
      wrap.querySelector("#utw-sc-savedataset").addEventListener("click", function () { scRunOnce(scSaveDataset); });
      wrap.querySelector("#utw-sc-cleardataset").addEventListener("click", function () {
        ds.value = ""; SC.datasetText = ""; scSetStatus("已清空变量集（点「保存变量集到场景」后才会写入场景）", "");
      });
      ds.addEventListener("input", function () { SC.datasetText = ds.value; });
      wrap.style.display = SC.open ? "" : "none";
    }

    // 3.3 编辑器「未保存修改」跟踪（v1.1.22，捕获阶段监听，避免干扰 Vue 自身事件）
    if (!page.getAttribute("data-utw-dirty-bound")) {
      page.setAttribute("data-utw-dirty-bound", "1");
      var onEdit = function (ev) {
        var t = ev.target;
        if (!t || !t.closest) return;
        if (t.closest("#utw-sc-panel")) return;              // 面板自己的输入不算
        if (t.matches && t.matches(".sc-bar-bd select")) return; // 切换已存场景不算编辑
        if (!SC.dirty) { SC.dirty = true; scUpdateDirtyBadge(); }
      };
      page.addEventListener("input", onEdit, true);
      page.addEventListener("change", onEdit, true);
      page.addEventListener("click", function (ev) {
        var t = ev.target && ev.target.closest ? ev.target.closest("button") : null;
        if (!t || t.closest("#utw-sc-panel")) return;
        if (t.closest(".sc-bar-bd")) {
          var label = (t.textContent || "").trim();
          if (label === "保存" || label === "新建") { SC.dirty = false; scUpdateDirtyBadge(); }
          return;
        }
        // 步骤区的改动按钮（添加步骤 / 上移 / 下移 / 删除）；展开折叠按钮 .sc-no 不算
        if (t.closest(".sc-grid") && !t.classList.contains("sc-no") && !SC.dirty) {
          SC.dirty = true; scUpdateDirtyBadge();
        }
      }, true);
    }

    // 3.4 切换已存场景时自动回填其变量集；首次注入时把正在运行的状态同步回来
    var sel = barBd.querySelector("select");
    if (sel && sel.getAttribute("data-utw-sc-bound") !== "1") {
      sel.setAttribute("data-utw-sc-bound", "1");
      sel.addEventListener("change", function () {
        SC.loadedFor = ""; SC.statusText = ""; SC.dirty = false; scUpdateDirtyBadge();
        scLoadScenarioDataset(true);
      });
    }
    scUpdateDirtyBadge();
    if (SC.open || SC.running) { scRenderStatus(); scRefreshButtons(); }
  }

  /* ---------------------------------------------------------------------------
   * 4) SSH 终端 `sz` 接管（v1.1.23；v1.1.26 增强）
   *    背景：设备 sshd 没有 SFTP 子系统时（sftp_error: EOF during negotiation）SFTP 面板不可用；
   *    很多嵌入式设备/Linux 习惯用 `sz 文件`（ZMODEM）下载，但 xterm 终端不实现 ZMODEM，表现为没反应。
   *    做法：包装 WebSocket，在终端输入行按回车时识别 `sz [选项] <文件...>`，拦下这次回车并发送 Ctrl+U
   *    清掉 shell 行缓冲，改调后端下载接口按保存位置落盘。
   *    v1.1.26：① 行缓冲追踪丢失（↑ 翻历史、Tab 补全）时改从终端回显尾部识别；② 支持括号粘贴；
   *    ③ 不带文件的 `sz` 直接给用法提示，不再发给设备（设备通常没有 ZMODEM 的 sz，只会报错或卡住）。
   * ------------------------------------------------------------------------- */
  function utwStripAnsi(s) {
    return String(s || "")
      .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
      .replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")
      .replace(/\x1b[()][A-Za-z0-9]/g, "");
  }

  function utwCwdFromText(tail) {
    // 从终端输出尾部识别常见提示符里的绝对路径："/devinfo #"、"[root@host /devinfo]#"、"user@host:/devinfo$"
    var clean = utwStripAnsi(tail).replace(/\r/g, "\n");
    var lines = clean.split("\n");
    for (var i = lines.length - 1, n = 0; i >= 0 && n < 10; i--, n++) {
      var t = lines[i].replace(/\x08/g, "").trim();
      if (!t) continue;
      var m = t.match(/^(\/[^\s#$]*)\s+[#$](?:\s|$)/);
      if (m) return m[1].replace(/\/+$/, "") || "/";
      m = t.match(/^\[[^\]]*?\s+(\/[^\]]*?)\]\s*[#$](?:\s|$)/);
      if (m) return m[1].replace(/\/+$/, "") || "/";
      m = t.match(/^[^\s@]+@[^\s:%]+:(\/[^\s#$]*)\s*[#$](?:\s|$)/);
      if (m) return m[1].replace(/\/+$/, "") || "/";
    }
    return "";
  }

  function utwSplitArgs(s) {
    var out = [], cur = "", quote = "", has = false;
    for (var i = 0; i < s.length; i++) {
      var c = s.charAt(i);
      if (quote) {
        if (c === quote) { quote = ""; continue; }
        if (c === "\\" && quote === '"' && i + 1 < s.length) { cur += s.charAt(++i); continue; }
        cur += c;
      } else if (c === "'" || c === '"') {
        quote = c; has = true;
      } else if (/\s/.test(c)) {
        if (has || cur) { out.push(cur); cur = ""; has = false; }
      } else if (c === "\\" && i + 1 < s.length) {
        cur += s.charAt(++i); has = true;
      } else {
        cur += c;
      }
    }
    if (quote) return null; // 引号未闭合：交给远端 shell 报错
    if (has || cur) out.push(cur);
    return out;
  }

  function utwMatchSz(line) {
    var m = String(line || "").match(/^\s*sz(?:\s+(.*))?$/);
    if (!m) return null;
    var args = utwSplitArgs(m[1] || "");
    if (!args) return null;
    var files = [];
    for (var i = 0; i < args.length; i++) {
      var a = args[i];
      if (!a || a.charAt(0) === "-") continue; // 跳过 -b / -e 等 ZMODEM 选项
      files.push(a);
    }
    return files; // v1.1.26：返回数组（空数组 = 不带文件的 sz）；null = 不是 sz
  }

  // v1.1.26：行缓冲追踪丢失（方向键翻历史 / Tab 补全 / 粘贴）时，从终端回显尾部识别当前输入行。
  // 只看最后一行，且要求 sz 位于提示符（# $ > %）之后，避免把命令输出里出现的 "sz" 误判。
  function utwSzFromTail(tail) {
    var lines = utwStripAnsi(tail).replace(/\r/g, "\n").replace(/\x08/g, "").split("\n");
    for (var i = lines.length - 1; i >= 0; i--) {
      var t = lines[i];
      if (!t.trim()) continue;
      var m = t.match(/(?:^|[#$>%])\s*sz(\s[^]*)?$/);
      if (!m) return null;
      return utwMatchSz("sz" + (m[1] || ""));
    }
    return null;
  }

  function utwSzUsage() {
    utwToast("sz 用法：sz <文件路径>（本工具已接管 sz，经 SSH 通道直接下载，可一次写多个文件）", "info");
  }

  function utwNormalizePath(p) {
    var parts = String(p || "").split("/"), out = [];
    for (var i = 0; i < parts.length; i++) {
      var seg = parts[i];
      if (!seg || seg === ".") continue;
      if (seg === "..") { if (out.length) out.pop(); continue; }
      out.push(seg);
    }
    return "/" + out.join("/");
  }

  function utwSaveBlob(blob, name) {
    var url = null;
    try { url = URL.createObjectURL(blob); } catch (e) { return; }
    var a = document.createElement("a");
    a.href = url;
    a.download = name || "download.bin";
    a.style.display = "none";
    document.body.appendChild(a);
    try { a.click(); } catch (e) {}
    setTimeout(function () {
      try { document.body.removeChild(a); } catch (e) {}
      try { URL.revokeObjectURL(url); } catch (e) {}
    }, 2000);
  }

  function utwSzFallback(abs, sid) {
    // 无系统对话框环境（非 Windows 等）：回退到原来的浏览器 blob 下载
    fetch("/api/ssh/exec-download", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sid, path: abs })
    }).then(function (r) {
      if (!r.ok) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          throw new Error(j.error || ("HTTP " + r.status));
        });
      }
      var fn = r.headers.get("X-Filename") || "";
      try { fn = decodeURIComponent(fn); } catch (e) {}
      return r.blob().then(function (b) {
        var nm = fn || abs.split("/").pop() || "download.bin";
        utwSaveBlob(b, nm);
        utwToast("已交给浏览器下载 " + nm, "ok");
      });
    }).catch(function (e) { utwToast("sz 下载失败：" + (e && e.message || e), "err"); });
  }

  function utwHandleSz(ws, files) {
    var st = (ws && ws.__utwTerm) || {};
    var cwd = utwCwdFromText(st.tail || "");
    var sid = st.sessionId || "";
    var queue = files.slice();
    function next() {
      if (!queue.length) return;
      var p = queue.shift();
      if (p === "~" || p.indexOf("~/") === 0) {
        utwToast("请使用绝对路径（如 sz /devinfo/xxx.json）", "err");
        setTimeout(next, 200);
        return;
      }
      var abs = p;
      if (p.charAt(0) !== "/") {
        if (!cwd) {
          utwToast("无法识别当前目录，请使用绝对路径（如 sz /devinfo/xxx.json）", "err");
          setTimeout(next, 200);
          return;
        }
        abs = utwNormalizePath(cwd.replace(/\/+$/, "") + "/" + p);
      }
      utwToast("已接管 sz → 命令通道下载：" + abs, "ok");
      fetch("/api/ssh/download", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid, path: abs })
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
          return j;
        });
      }).then(function (j) {
        if (j.fallback) { utwSzFallback(abs, sid); setTimeout(next, 400); return; }
        if (j.canceled) {
          // 用户在「另存为」对话框点了取消：停止本次 sz 的后续文件
          utwToast("已取消下载 " + (j.name || abs.split("/").pop() || ""), "info");
          return;
        }
        utwToast("已保存 " + (j.name || "文件") + "（" + (j.size || 0) + " 字节）→ " + j.path, "ok");
        setTimeout(next, 300);
      }).catch(function (e) {
        utwToast("sz 下载失败：" + (e && e.message || e), "err");
        setTimeout(next, 300);
      });
    }
    next();
  }

  function utwInstallSz() {
    var Native = window.WebSocket;
    if (!Native || (Native.prototype && Native.prototype.__utwSzSend)) return;
    var origSend = Native.prototype.send;
    var wrapped = function (data) {
      var st = this && this.__utwTerm;
      if (!st || typeof data !== "string" || !data) return origSend.call(this, data);
      if (data.charAt(0) === "{") return origSend.call(this, data); // resize 等控制消息不参与行缓冲
      var out = "";
      var PASTE_ON = "\x1b[200~", PASTE_OFF = "\x1b[201~";
      for (var i = 0; i < data.length; i++) {
        var ch = data.charAt(i);
        // v1.1.26：括号粘贴模式（bracketed paste）——粘贴内容仍按普通字符追踪，结束后恢复
        if (data.substr(i, PASTE_ON.length) === PASTE_ON) {
          st.line = ""; st.paste = true; out += PASTE_ON; i += PASTE_ON.length - 1; continue;
        }
        if (data.substr(i, PASTE_OFF.length) === PASTE_OFF) {
          st.paste = false; out += PASTE_OFF; i += PASTE_OFF.length - 1; continue;
        }
        if (ch === "\r" || ch === "\n") {
          var line = st.line;
          if (ch === "\r" && st.line !== null) {
            var files = utwMatchSz(line);
            if (files) {
              st.line = "";
              if (!files.length) {
                // v1.1.26：不带文件的 sz —— 设备上多半没有 ZMODEM 的 sz（或会卡住终端），不再发给远端
                utwSzUsage();
                if (line.trim()) out += "\x15";
              } else {
                out += "\x15"; // Ctrl+U：清掉远端 shell 行缓冲里已回显的 "sz ..."
                try { utwHandleSz(this, files); } catch (e) {}
              }
              continue;
            }
            st.line = "";
            out += ch;
          } else if (ch === "\r" && st.line === null) {
            // 追踪已丢失：从回显尾部识别（方向键翻历史 / Tab 补全后仍能接管 sz）
            var tailFiles = utwSzFromTail(st.tail);
            st.line = "";
            if (tailFiles) {
              if (!tailFiles.length) utwSzUsage();
              else { out += "\x15"; try { utwHandleSz(this, tailFiles); } catch (e) {} }
              continue;
            }
            out += ch;
          } else {
            st.line = "";
            out += ch;
          }
        } else if (ch === "\x7f" || ch === "\b") {
          if (st.line !== null && st.line.length) st.line = st.line.slice(0, -1);
          out += ch;
        } else if (ch === "\x15" || ch === "\x03") {
          st.line = "";
          out += ch;
        } else if (ch === "\x1b" || ch < " ") {
          if (!st.paste) st.line = null; // 方向键/历史/Tab 等：撤销追踪，放行远端处理
          out += ch;
        } else {
          if (st.line !== null) st.line += ch;
          out += ch;
        }
      }
      if (out) origSend.call(this, out);
    };
    wrapped.__utwSzSend = true;
    Native.prototype.send = wrapped;

    function PatchedWS(url, protocols) {
      var ws = protocols === undefined ? new Native(url) : new Native(url, protocols);
      try {
        if (String(url).indexOf("/api/ssh/terminal") >= 0) {
          var m = String(url).match(/[?&]session_id=([^&]*)/);
          var st = { line: "", tail: "", sessionId: m ? decodeURIComponent(m[1]) : "" };
          ws.__utwTerm = st;
          ws.addEventListener("message", function (ev) {
            var d = ev.data;
            if (typeof d === "string") st.tail = (st.tail + d).slice(-5000);
            else if (typeof Blob !== "undefined" && d instanceof Blob) {
              d.text().then(function (t) { st.tail = (st.tail + t).slice(-5000); }).catch(function () {});
            } else if (typeof ArrayBuffer !== "undefined" && d instanceof ArrayBuffer) {
              try { st.tail = (st.tail + new TextDecoder("utf-8").decode(new Uint8Array(d))).slice(-5000); } catch (e) {}
            }
          });
        }
      } catch (e) {}
      return ws;
    }
    PatchedWS.prototype = Native.prototype;
    var statics = ["CONNECTING", "OPEN", "CLOSING", "CLOSED"];
    for (var i = 0; i < statics.length; i++) { try { PatchedWS[statics[i]] = Native[statics[i]]; } catch (e) {} }
    window.WebSocket = PatchedWS;
  }

  function utwToast(msg, kind) {
    if (typeof scToast === "function") scToast(msg, kind);
  }

  /* ---------------------------------------------------------------------------
   * 5) 下载保存位置（v1.1.24）：设置页「日志与数据」卡片注入「下载路径」行；
   *    __utwSaveBlob 供打包下载等 Blob 走 /api/download/save（按 downloadDir / 另存为对话框保存）
   * ------------------------------------------------------------------------- */
  window.__utwSaveBlob = function (blob, name) {
    var fname = name || "download.bin";
    return fetch("/api/download/save", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(fname) },
      body: blob
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      });
    }).then(function (j) {
      if (j.fallback) {
        utwSaveBlob(blob, j.name || fname);
        utwToast("已交给浏览器下载 " + (j.name || fname), "ok");
        return true;
      }
      if (j.canceled) {
        utwToast("已取消下载 " + (j.name || fname), "info");
        return false;
      }
      utwToast("已保存 " + (j.name || fname) + "（" + (j.size || 0) + " 字节）→ " + j.path, "ok");
      return true;
    }).catch(function (e) {
      utwToast("下载保存失败：" + (e && e.message || e), "err");
      return false;
    });
  };

  var DL = { loaded: false, loading: false, value: "" };

  function dlApply() {
    var el = document.getElementById("utw-dl-dir");
    if (el && document.activeElement !== el) el.value = DL.value;
  }

  function dlLoad(force) {
    if (!force && DL.loaded) { dlApply(); return; }
    if (DL.loading) return;
    DL.loading = true;
    fetch("/api/settings").then(function (r) { return r.json(); }).then(function (s) {
      DL.value = (s && typeof s.downloadDir === "string") ? s.downloadDir : "";
      DL.loaded = true;
      dlApply();
    }).catch(function () {}).then(function () { DL.loading = false; });
  }

  function dlSave(value) {
    return fetch("/api/settings", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ downloadDir: String(value == null ? "" : value) })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      });
    }).then(function () {
      return fetch("/api/settings").then(function (r) { return r.json(); });
    }).then(function (s) {
      DL.value = (s && typeof s.downloadDir === "string") ? s.downloadDir : "";
      DL.loaded = true;
      dlApply();
      utwToast(DL.value ? ("下载路径已保存：" + DL.value) : "已切换为每次下载弹出保存对话框", "ok");
    }).catch(function (e) {
      utwToast("保存下载路径失败：" + (e && e.message || e), "err");
    });
  }

  function injectDownloadSettings() {
    var page = document.getElementById("page-settings");
    if (!page || page.querySelector("#utw-dl-row")) return;
    var cards = page.querySelectorAll(".card");
    var card = null;
    for (var i = 0; i < cards.length; i++) {
      var hd = cards[i].querySelector(".card-hd");
      if (hd && hd.textContent.trim() === "日志与数据") { card = cards[i]; break; }
    }
    if (!card) return;
    var firstRow = card.querySelector(".set-row");
    var bd = (firstRow && firstRow.parentNode) ? firstRow.parentNode : card;
    var row = document.createElement("div");
    row.className = "set-row";
    row.id = "utw-dl-row";
    row.style.alignItems = "flex-start";
    row.innerHTML =
      '<div class="k"><b>下载路径</b><span>终端 sz 与 SFTP 文件下载的保存位置；留空 = 每次下载弹出「另存为」自选位置，填写目录 = 直接保存到该目录（同名自动改名）</span></div>' +
      '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;justify-content:flex-end;max-width:58%">' +
      '<input id="utw-dl-dir" class="inp" style="width:220px" placeholder="留空：每次询问保存位置" autocomplete="off">' +
      '<button type="button" id="utw-dl-pick" class="btn sm">选择…</button>' +
      '<button type="button" id="utw-dl-save" class="btn sm">保存</button>' +
      '<button type="button" id="utw-dl-clear" class="btn sm">每次询问</button>' +
      '</div>';
    bd.appendChild(row);
    var input = row.querySelector("#utw-dl-dir");
    input.value = DL.value;
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); dlSave(input.value); }
    });
    row.querySelector("#utw-dl-save").addEventListener("click", function () { dlSave(input.value); });
    row.querySelector("#utw-dl-clear").addEventListener("click", function () { input.value = ""; dlSave(""); });
    row.querySelector("#utw-dl-pick").addEventListener("click", function () {
      var btn = this;
      btn.disabled = true;
      fetch("/api/dialog/pick-folder", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current: input.value || "" })
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
          return j;
        });
      }).then(function (j) {
        if (j && j.path) { input.value = j.path; return dlSave(j.path); }
      }).catch(function (e) {
        utwToast("选择下载目录失败：" + (e && e.message || e), "err");
      }).then(function () { btn.disabled = false; });
    });
    dlLoad(true);
  }

  /* ---------------------------------------------------------------------------
   * 6) Modbus 快速读写地址提示（v1.1.27）：输入框填的是协议地址（从 0 开始），
   *    设备手册上的 4xxxx / 3xxxx 编号需要换算（40001→0、30001→0），避免把 40000 直接当地址
   * ------------------------------------------------------------------------- */
  function injectModbusHint() {
    var page = document.getElementById("page-modbus");
    if (!page) return;
    var cards = page.querySelectorAll(".card");
    for (var i = 0; i < cards.length; i++) {
      var hd = cards[i].querySelector(".card-hd");
      if (!hd || hd.textContent.trim() !== "快速读写") continue;
      var row = cards[i].querySelector(".card-bd.row");
      if (!row) return;
      if (!row.querySelector("#utw-mb-addr-hint")) {
        var hint = document.createElement("div");
        hint.id = "utw-mb-addr-hint";
        hint.style.cssText = "flex-basis:100%;font-size:12px;color:var(--muted);line-height:1.5";
        hint.textContent = "地址填协议地址，从 0 开始：手册上的 4xxxx / 3xxxx 编号需换算（40001 → 0，30001 → 0）";
        row.appendChild(hint);
      }
      var labels = row.querySelectorAll("label.fld");
      for (var j = 0; j < labels.length; j++) {
        if (labels[j].textContent.replace(/\s+/g, "").indexOf("地址") !== 0) continue;
        var inp = labels[j].querySelector("input");
        if (inp) {
          inp.title = "协议地址，从 0 开始；4xxxx / 3xxxx 编号请换算（40001→0，30001→0）";
          if (!inp.placeholder) inp.placeholder = "0 起";
        }
        break;
      }
      return;
    }
  }

  window.addEventListener("utweb:config-imported", function () {
    DL.loaded = false; DL.loading = false; dlLoad(true);
  });

  utwInstallSz();

  var pending = false;
  function schedule() {
    if (pending) return;
    pending = true;
    (window.requestAnimationFrame || window.setTimeout)(function () {
      pending = false;
      fixRows();
      injectScenarioPanel();
      injectDownloadSettings();
      injectModbusHint();
    }, 0);
  }

  try {
    new MutationObserver(schedule).observe(document.documentElement, {
      childList: true,
      subtree: true
    });
  } catch (e) {}
  window.addEventListener("hashchange", function () { schedule(); scEnsurePolling(); });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", schedule);
  else schedule();
})();
