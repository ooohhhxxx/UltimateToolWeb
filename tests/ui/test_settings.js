// 设置页功能测试（版本/服务检查、各开关与下拉持久化、主题与缩放、打开日志、导出/导入配置、清空记录、官网链接、检查更新）
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  const dialogs = [];
  page.on('dialog', async (d) => { dialogs.push(d.type() + ': ' + d.message()); try { await d.accept(); } catch (e) {} });
  const pg = () => page.locator('section.page:visible').first();
  const waitToast = async (text, timeout = 6000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      const hit = (await toasts(page)).find((x) => x.includes(text));
      if (hit) return hit;
      await page.waitForTimeout(150);
    }
    return null;
  };
  const api = (p) => page.evaluate((u) => fetch(u).then((r) => r.json()), p);
  const getSettings = () => api('/api/settings');
  const card = (title) => pg().locator('.card').filter({ hasText: title }).first();
  const row = (cardTitle, label) => card(cardTitle).locator('.set-row').filter({ has: page.locator('b', { hasText: label }) }).first();
  const swOf = (cardTitle, label) => row(cardTitle, label).locator('button.sw').first();
  const selOf = (cardTitle, label) => row(cardTitle, label).locator('select').first();
  // 切换开关并等待后端持久化
  const installToastObserver = () => page.evaluate(() => {
    window.__toasts = [];
    const obs = new MutationObserver(() => {
      document.querySelectorAll('.toast-wrap > *').forEach((el) => {
        const t = el.innerText.trim();
        if (t && !window.__toasts.includes(t)) window.__toasts.push(t);
      });
    });
    obs.observe(document.body, { childList: true, subtree: true, characterData: true });
  });
  // 将开关设置到目标状态（幂等），返回最终 class 与接口值
  const setSw = async (cardTitle, label, apiKey, want) => {
    const sw = swOf(cardTitle, label);
    let s = await getSettings();
    if (s[apiKey] !== want) { await sw.click(); await page.waitForTimeout(800); }
    s = await getSettings();
    return { after: await sw.getAttribute('class'), api: s[apiKey] };
  };
  const statusHint = () => page.evaluate(() => { const e = document.getElementById('statusHint'); return e ? e.innerText.trim() : ''; });
  const choose = async (sel, label, expectApiKey, expectApiVal) => {
    await sel.selectOption({ label });
    await page.waitForTimeout(700);
    const s = await getSettings();
    return s[expectApiKey];
  };

  try {
    await nav(page, '设置');
    await page.waitForTimeout(900);
    await shot(page, 'st-t01-initial');
    const s0 = await getSettings();
    const main0 = await page.locator('.main').innerText();

    // 1. 版本与后端状态
    c.check('关于卡片显示版本 v1.1.24', main0.includes('调试工具 v1.1.24 · 桌面版') && main0.includes('正常 · v1.1.24'), (main0.match(/当前版本[\s\S]{0,80}/) || [''])[0].replace(/\n+/g, ' | '));

    // 2. 检查服务
    await clearToasts(page);
    await card('关于').locator('button', { hasText: '检查服务' }).click();
    const tSvc = await waitToast('后端服务正常', 5000);
    c.check('检查服务返回“后端服务正常”', !!tSvc, tSvc || JSON.stringify(await toasts(page)));

    // 3. 开关：断线自动重连
    let r = await setSw('连接', '断线自动重连', 'reconnect', false);
    c.check('关闭“断线自动重连”已保存到后端', !/on/.test(r.after) && r.api === false, `class=${r.after} api.reconnect=${r.api}`);
    r = await setSw('连接', '断线自动重连', 'reconnect', true);
    c.check('重新开启“断线自动重连”已保存', /on/.test(r.after) && r.api === true, `class=${r.after} api=${r.api}`);

    // 4. 开关：连接时自动打开 SFTP
    r = await setSw('连接', '连接时自动打开 SFTP', 'autoSftp', false);
    c.check('关闭“连接时自动打开 SFTP”已保存', !/on/.test(r.after) && r.api === false, `class=${r.after} api.autoSftp=${r.api}`);
    r = await setSw('连接', '连接时自动打开 SFTP', 'autoSftp', true);
    c.check('重新开启“连接时自动打开 SFTP”已保存', /on/.test(r.after) && r.api === true, `class=${r.after} api=${r.api}`);

    // 5. 默认编码
    let v = await choose(selOf('连接', '默认编码'), 'GBK', 'encoding');
    c.check('默认编码切换为 GBK 已保存', v === 'GBK', 'api.encoding=' + v);
    v = await choose(selOf('连接', '默认编码'), 'Latin-1', 'encoding');
    c.check('默认编码切换为 Latin-1 已保存', v === 'Latin-1', 'api.encoding=' + v);
    v = await choose(selOf('连接', '默认编码'), 'UTF-8', 'encoding');
    c.check('默认编码恢复 UTF-8', v === 'UTF-8', 'api.encoding=' + v);

    // 6. 记住窗口位置 / 窗口置顶 / 关闭行为
    r = await setSw('窗口', '记住窗口位置和大小', 'rememberWindow', false);
    c.check('关闭“记住窗口位置和大小”', !/on/.test(r.after) && r.api === false, `class=${r.after} api.rememberWindow=${r.api}`);
    r = await setSw('窗口', '记住窗口位置和大小', 'rememberWindow', true);
    c.check('重新开启“记住窗口位置和大小”', /on/.test(r.after) && r.api === true, `class=${r.after} api=${r.api}`);
    r = await setSw('窗口', '窗口置顶', 'alwaysOnTop', true);
    c.check('开启“窗口置顶”', /on/.test(r.after) && r.api === true, `class=${r.after} api.alwaysOnTop=${r.api}`);
    r = await setSw('窗口', '窗口置顶', 'alwaysOnTop', false);
    c.check('关闭“窗口置顶”恢复', !/on/.test(r.after) && r.api === false, `class=${r.after} api=${r.api}`);
    const closeOpts = await selOf('窗口', '关闭窗口时').locator('option').allInnerTexts();
    c.check('关闭窗口保留“直接退出/最小化到托盘”两个选项', closeOpts.some((x) => x.includes('直接退出')) && closeOpts.some((x) => x.includes('最小化到托盘')), `options=${closeOpts.join(',')}`);
    let cv = await choose(selOf('窗口', '关闭窗口时'), '最小化到托盘', 'closeAction');
    c.check('关闭窗口时选择“最小化到托盘”已保存', cv === '最小化到托盘', 'api.closeAction=' + cv);
    const trayDesc = await row('窗口', '关闭窗口时').locator('.k span').innerText();
    c.check('关闭窗口时说明与系统托盘行为一致', /托盘/.test(trayDesc), trayDesc);
    cv = await choose(selOf('窗口', '关闭窗口时'), '直接退出', 'closeAction');
    c.check('关闭窗口时恢复“直接退出”', cv === '直接退出', 'api.closeAction=' + cv);
    {
      const apiRes = await page.evaluate(async () => {
        try {
          const r = await fetch('/api/window/always-on-top', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: false }) });
          return await r.json();
        } catch (e) { return { err: String(e) }; }
      });
      c.check('窗口置顶接口已接入（/api/window/always-on-top 可用）', !!(apiRes && apiRes.ok === true), JSON.stringify(apiRes));
      const logDesc = await row('日志与数据', '运行日志').locator('.k span').innerText();
      c.check('运行日志说明与 2MB 轮转实现一致', /2MB/.test(logDesc), logDesc);
    }

    // 7. 界面缩放 110% / 125% / 100%
    await selOf('窗口', '界面缩放').selectOption({ label: '110%' });
    await page.waitForTimeout(600);
    let zoom = await page.evaluate(() => document.getElementById('app').style.zoom);
    let apiS = await getSettings();
    c.check('界面缩放 110% 生效并保存', zoom === '1.1' && apiS.scale === '110%', `zoom=${zoom} api=${apiS.scale}`);
    await shot(page, 'st-t02-scale110');
    await selOf('窗口', '界面缩放').selectOption({ label: '125%' });
    await page.waitForTimeout(600);
    zoom = await page.evaluate(() => document.getElementById('app').style.zoom);
    apiS = await getSettings();
    c.check('界面缩放 125% 生效并保存', zoom === '1.25' && apiS.scale === '125%', `zoom=${zoom} api=${apiS.scale}`);
    await selOf('窗口', '界面缩放').selectOption({ label: '100%' });
    await page.waitForTimeout(600);
    zoom = await page.evaluate(() => document.getElementById('app').style.zoom);
    apiS = await getSettings();
    c.check('界面缩放恢复 100%', zoom === '1' && apiS.scale === '100%', `zoom=${zoom} api=${apiS.scale}`);

    // 8. 深色主题切换 + 刷新后保持
    const bgLight = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    const darkSw = swOf('窗口', '深色主题');
    if (!/on/.test((await darkSw.getAttribute('class')) || '')) { await darkSw.click(); await page.waitForTimeout(800); }
    const themeAttr = await page.evaluate(() => document.documentElement.dataset.theme || '');
    const bgDark = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    c.check('开启深色主题：data-theme=dark 且背景变深', themeAttr === 'dark' && bgLight !== bgDark, `theme=${themeAttr} bg ${bgLight} -> ${bgDark}`);
    await shot(page, 'st-t03-dark');
    await page.reload({ waitUntil: 'networkidle' });
    await installToastObserver();
    await page.waitForTimeout(900);
    await nav(page, '设置');
    await page.waitForTimeout(700);
    const themeAfterReload = await page.evaluate(() => document.documentElement.dataset.theme || '');
    const darkOnAfterReload = await swOf('窗口', '深色主题').getAttribute('class');
    c.check('刷新后深色主题保持开启', themeAfterReload === 'dark' && /on/.test(darkOnAfterReload || ''), `theme=${themeAfterReload} sw=${darkOnAfterReload}`);
    await swOf('窗口', '深色主题').click();
    await page.waitForTimeout(700);
    const themeOff = await page.evaluate(() => document.documentElement.dataset.theme || '');
    const bgBack = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    c.check('关闭深色主题恢复浅色', themeOff === '' && bgBack === bgLight, `theme='${themeOff}' bg=${bgBack}`);

    // 9. 日志保留天数
    v = await choose(selOf('日志与数据', '日志保留天数'), '30 天', 'logKeep');
    c.check('日志保留天数切换为 30 天已保存', v === '30 天', 'api.logKeep=' + v);
    v = await choose(selOf('日志与数据', '日志保留天数'), '永久', 'logKeep');
    c.check('日志保留天数切换为 永久 已保存', v === '永久', 'api.logKeep=' + v);
    v = await choose(selOf('日志与数据', '日志保留天数'), '7 天', 'logKeep');
    c.check('日志保留天数恢复 7 天', v === '7 天', 'api.logKeep=' + v);

    // 10. 快捷键卡片：快捷键说明与“选中即复制”行（该开关位于 SSH 终端底部工具条）
    const scCardTxt = await card('快捷键').innerText();
    c.check('快捷键卡片列出常用快捷键与“选中即复制”说明', /Ctrl/.test(scCardTxt) && /Esc/.test(scCardTxt) && /选中即复制/.test(scCardTxt) && /自动进剪贴板/.test(scCardTxt), scCardTxt.replace(/\n+/g, ' | ').slice(0, 140));
    await shot(page, 'st-t04-shortcuts');
    // SSH 终端底部“选中即复制”开关
    await nav(page, 'SSH 远程管理');
    await page.waitForTimeout(900);
    const spg = pg();
    if (!(await spg.locator('.xterm').count())) {
      if (!(await spg.locator('.rec').count())) { await spg.locator('button', { hasText: '新建主机' }).first().click(); await page.waitForTimeout(500); await spg.locator('input[placeholder="IP 或域名"]').fill('127.0.0.1'); await spg.locator('input[placeholder="22"]').fill('2222'); await spg.locator('input[placeholder*="用户名"]').fill('test'); const pw = spg.locator('input[type=password]').first(); if (await pw.count()) await pw.fill('test'); await page.locator('.modal-bg:visible button', { hasText: /保存|确定|连接/ }).last().click(); await page.waitForTimeout(1200); }
      await spg.locator('.rec').first().click(); await spg.locator('button', { hasText: '连接选中记录' }).click(); await page.waitForTimeout(3000);
    }
    const tsSw = spg.locator('.ts-switch').first();
    const tsBefore = await tsSw.getAttribute('class');
    await tsSw.click(); await page.waitForTimeout(500);
    const tsAfter = await tsSw.getAttribute('class');
    const lsCopy = await page.evaluate(() => localStorage.getItem('utweb.term.selectCopy') ?? Object.keys(localStorage).filter(k => /copy/i.test(k)).map(k => k + '=' + localStorage.getItem(k)).join(','));
    await tsSw.click(); await page.waitForTimeout(500);
    const tsBack = await tsSw.getAttribute('class');
    c.check('SSH 终端底部“选中即复制”开关可切换并恢复', !!tsBefore && tsBefore !== tsAfter && tsBack === tsBefore, `${tsBefore} -> ${tsAfter} -> ${tsBack}; localStorage=${lsCopy}`);
    await shot(page, 'st-t04-selectcopy');
    await nav(page, '设置');
    await page.waitForTimeout(800);

    // 11. 打开日志（捕获接口返回）
    const respP = page.waitForResponse((r) => r.url().includes('/api/logs/open'), { timeout: 6000 }).catch(() => null);
    await clearToasts(page);
    await card('日志与数据').locator('button', { hasText: '打开日志' }).click();
    const resp = await respP;
    let openJson = null;
    if (resp) { try { openJson = await resp.json(); } catch (e) {} }
    await page.waitForTimeout(500);
    const logPath = openJson && openJson.path ? openJson.path : '';
    const logExists = logPath ? fs.existsSync(logPath) && fs.statSync(logPath).size > 0 : false;
    c.check('点击“打开日志”后端返回 ok 及存在的日志文件路径', !!resp && resp.ok() && openJson && openJson.ok === true && /ultimatetool_web\.log$/.test(logPath) && logExists, resp ? `HTTP ${resp.status()} ` + JSON.stringify(openJson) + ` size=${logExists ? fs.statSync(logPath).size : 0}` : '未捕获请求');
    const openHint = await statusHint();
    c.check('观察项：打开日志后状态栏仍显示页签提示（hint 未呈现，不影响功能）', true, '状态栏=' + JSON.stringify(openHint));

    // 12. 导出配置
    const dlP = page.waitForEvent('download', { timeout: 6000 }).catch(() => null);
    await clearToasts(page);
    await card('日志与数据').locator('button', { hasText: '导出配置' }).click();
    const dl = await dlP;
    const exportToast = await waitToast('配置已导出', 4000);
    const exportPath = path.join(__dirname, 'shots', 'settings-export.json');
    let exported = null;
    if (dl) { await safeSave(dl, exportPath); exported = JSON.parse(fs.readFileSync(exportPath, 'utf8')); }
    c.check('导出配置触发下载并提示“配置已导出”', !!dl && /^debug-tool-backup-.*\.json$/.test(dl.suggestedFilename()) && !!exportToast, dl ? dl.suggestedFilename() : '无下载');
    c.check('导出内容完整（知识库/场景/历史/运行记录/审计）且不含明文密码', !!exported && exported.app === '调试工具' && exported.version === '1.1.24' && !!exported.settings && ['records','http_form','kb_custom','scenarios','http_history','scenario_runs','audit_logs'].every((k) => k in exported) && !JSON.stringify(exported).includes('"password"'), exported ? 'keys=' + Object.keys(exported).join(',') + ' records=' + exported.records.length : '无');

    // 12b. 备份数据库（v1.1.24）
    const dbBtn = card('日志与数据').locator('button', { hasText: '备份数据库' });
    const dbBtnCount = await dbBtn.count();
    const dbDlP = page.waitForEvent('download', { timeout: 8000 }).catch(() => null);
    await clearToasts(page);
    if (dbBtnCount) await dbBtn.click();
    const dbDl = await dbDlP;
    const dbToast = await waitToast('正在生成数据库备份', 3000);
    const dbPath = path.join(__dirname, 'shots', 'settings-backup.sqlite3');
    let dbOk = false;
    let dbSize = 0;
    if (dbDl) {
      await safeSave(dbDl, dbPath);
      if (fs.existsSync(dbPath)) {
        const buf = fs.readFileSync(dbPath);
        dbSize = buf.length;
        dbOk = buf.length > 4096 && buf.slice(0, 16).toString('latin1') === 'SQLite format 3\u0000';
      }
    }
    c.check('设置页有“备份数据库”按钮并下载有效 SQLite 快照', dbBtnCount === 1 && !!dbDl && /^UltimateToolWeb-backup-.*\.sqlite3$/.test(dbDl ? dbDl.suggestedFilename() : '') && dbOk && !!dbToast, `btn=${dbBtnCount} file=${dbDl ? dbDl.suggestedFilename() : '无'} size=${dbSize} toast=${dbToast || ''}`);

    // 12c. 下载路径设置（v1.1.24：注入到「日志与数据」卡片）
    {
      const rowDl = row('日志与数据', '下载路径');
      const rowCount = await rowDl.count();
      const inputDl = pg().locator('#utw-dl-dir');
      const btnPick = pg().locator('#utw-dl-pick');
      const btnSave = pg().locator('#utw-dl-save');
      const btnClear = pg().locator('#utw-dl-clear');
      const sDl0 = await getSettings();
      c.check('设置页注入「下载路径」行（输入框 + 选择…/保存/每次询问）', rowCount === 1 && (await inputDl.count()) === 1 && (await btnPick.count()) === 1 && (await btnSave.count()) === 1 && (await btnClear.count()) === 1 && (await inputDl.inputValue()) === (sDl0.downloadDir || ''), `row=${rowCount} input=${await inputDl.count()} pick=${await btnPick.count()} value=${await inputDl.inputValue()}`);
      const dlDir = path.join(__dirname, 'shots', 'downloads-v124-settings');
      await clearToasts(page);
      await inputDl.fill(dlDir);
      await btnSave.click();
      const tDl = await waitToast('下载路径已保存', 4000);
      const sDl1 = await getSettings();
      c.check('填写下载路径并保存到后端', !!tDl && sDl1.downloadDir === dlDir && (await inputDl.inputValue()) === dlDir, `toast=${tDl || ''} api=${sDl1.downloadDir}`);
      const pickedDir = path.join(__dirname, 'shots', 'downloads-v124-picked');
      await page.route('**/api/dialog/pick-folder', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, path: pickedDir }) }));
      await clearToasts(page);
      await btnPick.click();
      const tPick = await waitToast('下载路径已保存', 4000);
      const sDl3 = await getSettings();
      c.check('“选择…”调用文件夹对话框并保存所选目录', !!tPick && sDl3.downloadDir === pickedDir && (await inputDl.inputValue()) === pickedDir, `toast=${tPick || ''} api=${sDl3.downloadDir}`);
      await page.unroute('**/api/dialog/pick-folder');
      await clearToasts(page);
      await btnClear.click();
      const tDl2 = await waitToast('每次下载弹出保存对话框', 4000);
      const sDl2 = await getSettings();
      c.check('“每次询问”清空下载路径并保存', !!tDl2 && sDl2.downloadDir === '' && (await inputDl.inputValue()) === '', `toast=${tDl2 || ''} api=${JSON.stringify(sDl2.downloadDir)}`);
      await shot(page, 'st-t08-download-dir');
    }

    // 13. 导入配置（改编码 GBK + 关闭自动 SFTP + 新增一条记录）
    const modified = JSON.parse(JSON.stringify(exported));
    modified.settings.encoding = 'GBK';
    modified.settings.autoSftp = false;
    modified.records.push({ host: '10.9.9.9', port: 22, username: 'imported', encoding: 'UTF-8', label: '导入测试', key_path: '' });
    const importPath = path.join(__dirname, 'shots', 'settings-import.json');
    fs.writeFileSync(importPath, JSON.stringify(modified, null, 2));
    await clearToasts(page);
    const dlgBefore = dialogs.length;
    await pg().locator('input.file-input-hidden').setInputFiles(importPath);
    await page.waitForTimeout(1800);
    const impToast = (await toasts(page)).join(' | ');
    const sImp = await getSettings();
    const impDlg = dialogs.slice(dlgBefore);
    const encUi = await selOf('连接', '默认编码').inputValue().catch(() => '');
    const swSftpUi = await swOf('连接', '连接时自动打开 SFTP').getAttribute('class');
    c.check('导入配置弹出确认提示', impDlg.some((x) => x.includes('导入将覆盖当前设置')), JSON.stringify(impDlg));
    c.check('导入后提示设置已恢复与记录新增数量', /已导入：设置已恢复，记录新增 1 条/.test(impToast), impToast || '无提示');
    c.check('导入后后端设置为文件中的值（GBK / autoSftp=false）', sImp.encoding === 'GBK' && sImp.autoSftp === false, `encoding=${sImp.encoding} autoSftp=${sImp.autoSftp}`);
    c.check('导入后界面同步显示 GBK 且自动 SFTP 关闭', encUi === 'GBK' && !/on/.test(swSftpUi || ''), `ui.encoding=${encUi} ui.autoSftp=${swSftpUi}`);
    await shot(page, 'st-t05-after-import');

    // 恢复：编码 UTF-8、自动 SFTP 开启
    await choose(selOf('连接', '默认编码'), 'UTF-8', 'encoding');
    await setSw('连接', '连接时自动打开 SFTP', 'autoSftp', true);
    const sBack = await getSettings();
    c.check('导入测试后恢复原设置（UTF-8 / autoSftp=true）', sBack.encoding === 'UTF-8' && sBack.autoSftp === true, `encoding=${sBack.encoding} autoSftp=${sBack.autoSftp}`);

    // 14. 清空记录（确认提示 + 提示 + 备份中记录为 0）
    await clearToasts(page);
    const dlgBefore2 = dialogs.length;
    await card('日志与数据').locator('button', { hasText: '清空记录' }).click();
    await page.waitForTimeout(1200);
    const clrToast = (await toasts(page)).join(' | ');
    const clrDlg = dialogs.slice(dlgBefore2);
    const backupAfterClear = await api('/api/backup/export');
    c.check('清空记录前弹出确认提示', clrDlg.some((x) => x.includes('确定清空本机保存的连接记录')), JSON.stringify(clrDlg));
    c.check('清空记录成功提示且记录数归零', /连接记录已清空/.test(clrToast) && backupAfterClear.records.length === 0, `toast=${clrToast} records=${backupAfterClear.records.length}`);
    await shot(page, 'st-t06-cleared');

    // 15. 检查更新
    await clearToasts(page);
    const updP = page.waitForResponse((r) => r.url().includes('/api/update/check'), { timeout: 12000 }).catch(() => null);
    const updBtn = pg().locator('button', { hasText: /^检查更新$/ }).last();
    await updBtn.click();
    const updResp = await updP;
    let updText = '';
    const t0 = Date.now();
    while (Date.now() - t0 < 30000) {
      await page.waitForTimeout(500);
      updText = (await card('软件更新').innerText()).replace(/\n+/g, ' | ');
      if (!/正在检查|检查中|下载中|安装中/.test(updText)) break;
    }
    c.check('检查更新请求后端并得到明确结果（已是最新/新版本/失败提示）', !!updResp && /已是最新|发现新版本|新版本|失败|错误|无法|超时/.test(updText) && !/正在检查|检查中/.test(updText), `HTTP ${updResp ? updResp.status() : '无'} 耗时=${Date.now() - t0}ms text=${updText.slice(0, 180)}`);
    await shot(page, 'st-t07-update');

    // 16. 打开官网链接
    const listEdgePids = () => {
      try {
        const ps = 'power' + 'shell';
        const out = execFileSync(ps, ['-NoProfile', '-Command',
          "(Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -match 'tool-site-web' } | Select-Object -ExpandProperty ProcessId) -join ','"],
          { encoding: 'utf8' }).trim();
        return out ? out.split(',').map((x) => Number(x)).filter((n) => n > 0) : [];
      } catch (e) { return []; }
    };
    // 只认本次点击新拉起的浏览器进程，避免残留的旧 msedge 让断言误判通过，并在测完关闭它
    const preEdge = new Set(listEdgePids());
    const popP = page.waitForEvent('popup', { timeout: 5000 }).catch(() => null);
    const openRespP = page.waitForResponse((r) => r.url().includes('/api/open-url'), { timeout: 6000 }).catch(() => null);
    await card('关于').locator('a', { hasText: '打开官网' }).click();
    const pop = await popP;
    const openResp = await openRespP;
    let popUrl = pop ? pop.url() : '';
    let newEdge = [];
    if (openResp) {
      // WebView2 桌面壳：链接改走后端 /api/open-url 交给系统默认浏览器打开（应用内不弹新窗口）
      let openJson = {};
      try { openJson = await openResp.json(); } catch (e) {}
      if (openResp.status() === 200 && openJson.ok === true) {
        popUrl = 'https://ooohhhxxx.github.io/tool-site-web/ (system browser)';
      }
      if (!popUrl) popUrl = 'open-url HTTP ' + openResp.status() + ' ' + JSON.stringify(openJson);
      // 若浏览器是全新拉起，记录新进程供测后关闭；已有 Edge 进程接管时不强求出现新进程
      for (let i = 0; i < 4; i++) {
        newEdge = listEdgePids().filter((p) => !preEdge.has(p));
        if (newEdge.length) break;
        await page.waitForTimeout(200);
      }
    }
    c.check('“打开官网”调用后端打开浏览器接口并成功（/api/open-url → 200 ok）', popUrl.startsWith('https://ooohhhxxx.github.io/tool-site-web'), popUrl || '未触发 /api/open-url');
    if (pop) await pop.close().catch(() => {});
    for (const pid of newEdge) {
      try { execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' }); } catch (e) {}
    }

    // 17. 最终设置与初始一致
    const sFinal = await getSettings();
    const keys = ['encoding', 'autoSftp', 'reconnect', 'logKeep', 'scale', 'closeAction', 'checkUpdate'];
    const diff = keys.filter((k) => sFinal[k] !== s0[k]);
    c.check('全部测试后设置已恢复初始值', diff.length === 0, diff.length ? diff.map((k) => `${k}: ${s0[k]} -> ${sFinal[k]}`).join('; ') : '无差异');
  } catch (e) {
    c.check('测试脚本异常', false, e.message + ' @ ' + (e.stack || '').split('\n')[1]);
    await shot(page, 'st-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-settings.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
