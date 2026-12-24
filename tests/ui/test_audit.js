// 审计日志页面功能测试（统计、协议/主机/时间筛选、仅失败、搜索、CSV 导出、刷新、只读模式联动拦截）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  const dialogs = [];
  const promptQueue = [];
  page.on('dialog', async (d) => {
    let v;
    if (d.type() === 'prompt') v = promptQueue.length ? promptQueue.shift() : d.defaultValue();
    dialogs.push(d.type() + ': ' + d.message() + (v !== undefined ? ' => ' + v : ''));
    try { if (d.type() === 'prompt') await d.accept(v); else await d.accept(); } catch (e) {}
  });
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
  const rows = async () => pg().locator('tbody tr');
  const rowData = async () => pg().locator('tbody tr').evaluateAll((trs) => trs.map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.trim())));
  const statNums = async () => {
    const t = await pg().innerText();
    const m = t.match(/(\d+)\s*今日写入[\s\S]*?(\d+)\s*累计记录[\s\S]*?(\d+)\s*失败/);
    return m ? { today: +m[1], total: +m[2], failed: +m[3] } : null;
  };

  try {
    await nav(page, '审计日志');
    await page.waitForTimeout(900);
    await shot(page, 'au-t01-initial');

    // 1. 初始统计与行数一致
    const s0 = await statNums();
    const r0 = await rowData();
    c.check('统计数字解析成功', !!s0 && s0.total > 0, JSON.stringify(s0));
    c.check('统计累计记录数与表格行数一致', !!s0 && s0.total === r0.length, `stat=${s0 && s0.total} rows=${r0.length}`);
    c.check('表格包含协议/主机/动作/结果列', r0.length > 0 && r0[0].length === 8, r0[0] ? r0[0].join(' | ') : '无数据');

    // 2. 协议筛选 Modbus
    const protoSel = pg().locator('select').nth(0);
    await protoSel.selectOption({ label: 'Modbus' });
    await page.waitForTimeout(700);
    let rd = await rowData();
    c.check('按协议筛选 Modbus 只显示 Modbus 记录', rd.length > 0 && rd.length < r0.length && rd.every((r) => r[1] === 'MODBUS'), `rows=${rd.length} sample=${rd[0] ? rd[0].slice(1, 5).join(' | ') : ''}`);
    await shot(page, 'au-t02-filter-modbus');

    // 3. 恢复协议筛选后按主机筛选
    await protoSel.selectOption({ label: '全部协议' });
    await page.waitForTimeout(600);
    const hostSel = pg().locator('select').nth(1);
    const hostOpts = await hostSel.locator('option').allInnerTexts();
    await hostSel.selectOption({ index: 1 });
    await page.waitForTimeout(700);
    rd = await rowData();
    const pickedHost = hostOpts[1];
    c.check(`按主机筛选（${pickedHost}）只显示该主机记录`, rd.length > 0 && rd.every((r) => r[2] === pickedHost), `rows=${rd.length} hosts=${[...new Set(rd.map((r) => r[2]))].join(',')}`);
    await hostSel.selectOption({ index: 0 });
    await page.waitForTimeout(500);

    // 4. 仅失败
    const failChk = pg().locator('input[type=checkbox]').first();
    await failChk.check();
    await page.waitForTimeout(700);
    rd = await rowData();
    c.check('仅失败筛选只显示失败记录且数量与统计一致', rd.length > 0 && rd.every((r) => r[7].includes('失败')) && rd.length === (await statNums()).failed, `rows=${rd.length} statFailed=${(await statNums()).failed} sample=${rd[0] ? rd[0].slice(1, 5).join(' | ') : ''}`);
    await shot(page, 'au-t03-only-failed');
    await failChk.uncheck();
    await page.waitForTimeout(600);

    // 5. 搜索
    const searchIn = pg().locator('input[placeholder="搜索地址/内容"]');
    await searchIn.fill('echo');
    await searchIn.press('Enter');
    await page.waitForTimeout(800);
    rd = await rowData();
    c.check('搜索 echo 只返回匹配记录', rd.length > 0 && rd.every((r) => r.join(' ').toLowerCase().includes('echo')), `rows=${rd.length} sample=${rd[0] ? rd[0][3] + ' ' + rd[0][4] : ''}`);
    await searchIn.fill('不存在的关键字zzz');
    await searchIn.press('Enter');
    await page.waitForTimeout(800);
    const emptyTxt = await pg().innerText();
    const emptyRows = (await rowData()).filter((r) => r.length === 8).length;
    c.check('搜索无结果时显示空状态（共 0 条 + 空记录提示）', emptyRows === 0 && emptyTxt.includes('共 0 条') && emptyTxt.includes('还没有写入记录'), `dataRows=${emptyRows} text=` + emptyTxt.slice(emptyTxt.indexOf('写入记录'), emptyTxt.indexOf('写入记录') + 120).replace(/\n/g, ' '));
    await shot(page, 'au-t04-search-empty');
    await searchIn.fill('');
    await searchIn.press('Enter');
    await page.waitForTimeout(700);

    // 6. 时间筛选（数据为今天早些时候，最近 1 小时应为空）
    const timeSel = pg().locator('select').nth(2);
    await timeSel.selectOption({ label: '最近 1 小时' });
    await page.waitForTimeout(800);
    const rdHour = await rowData();
    const parseTs = (v) => {
      const m = String(v || '').match(/^(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})/);
      if (!m) return null;
      const now = new Date();
      return new Date(now.getFullYear(), +m[1] - 1, +m[2], +m[3], +m[4], +m[5]).getTime();
    };
    const cutoff = Date.now() - 3600 * 1000;
    const expectedHour = r0.filter((r) => { const t = parseTs(r[0]); return t === null || t >= cutoff; }).length;
    c.check('时间筛选“最近 1 小时”生效', rdHour.length === expectedHour && rdHour.length <= r0.length, `rows=${rdHour.length} expected=${expectedHour} (all=${r0.length})`);
    await timeSel.selectOption({ label: '全部时间' });
    await page.waitForTimeout(700);

    // 7. 刷新
    await clearToasts(page);
    await pg().locator('button', { hasText: /^刷新$/ }).click();
    await page.waitForTimeout(900);
    const rRefresh = (await rowData()).length;
    const refreshToast = (await toasts(page)).join(' | ');
    c.check('刷新按钮重新加载列表', rRefresh === r0.length, `rows=${rRefresh} toast=${refreshToast}`);

    // 8. 带筛选导出 CSV
    await protoSel.selectOption({ label: 'S7' });
    await page.waitForTimeout(700);
    const s7rows = await rowData();
    const dlP = page.waitForEvent('download', { timeout: 6000 }).catch(() => null);
    await pg().locator('button', { hasText: '导出 CSV' }).click();
    const dl = await dlP;
    c.check('导出 CSV 触发下载', !!dl, dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) {
      const p = path.join(__dirname, 'shots', 'audit-export.csv');
      await safeSave(dl, p);
      const raw = fs.readFileSync(p, 'utf8').replace(/^\uFEFF/, '');
      const lines = raw.split(/\r?\n/).filter((x) => x.trim());
      c.check('导出 CSV 表头与数据行数匹配当前筛选', lines.length === s7rows.length + 1 && /时间/.test(lines[0]) && lines.slice(1).every((l) => /S7/.test(l)), `lines=${lines.length} s7rows=${s7rows.length} head=${lines[0]}`);
      c.check('导出 CSV 为 UTF-8 BOM（Excel 中文不乱码）', fs.readFileSync(p)[0] === 0xEF, '首字节=' + fs.readFileSync(p)[0]);
    }
    await protoSel.selectOption({ label: '全部协议' });
    await page.waitForTimeout(600);

    // 9. 只读模式联动：开启 → Modbus 写入被拦截并记入审计 → 关闭
    const before = await rowData();
    const roSw = pg().locator('button.ro-switch').first();
    await clearToasts(page);
    await roSw.click();
    await page.waitForTimeout(700);
    const roOn = await roSw.getAttribute('class');
    c.check('开启只读模式（确认后开关点亮并提示）', /on/.test(roOn || '') && (await toasts(page)).some((x) => x.includes('只读')), `cls=${roOn} toasts=${JSON.stringify(await toasts(page))} dialog=${dialogs.slice(-1)}`);
    await shot(page, 'au-t05-readonly-on');

    // v1.1.18 只读模式新语义：HTTP POST 被拦截（400），HTTP GET 仍放行
    const roApi = await page.evaluate(async () => {
      const out = {};
      let r = await fetch('/api/http/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ method: 'POST', url: 'http://127.0.0.1:18080/echo', body: 'x' }) });
      out.postStatus = r.status; out.postBody = await r.json().catch(() => ({}));
      r = await fetch('/api/http/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ method: 'GET', url: 'http://127.0.0.1:18080/echo' }) });
      out.getStatus = r.status; const gj = await r.json().catch(() => ({})); out.getOk = gj.ok;
      return out;
    });
    c.check('只读模式下 HTTP POST 被拦截（400 含只读提示）', roApi.postStatus === 400 && /只读模式已开启/.test(String(roApi.postBody && roApi.postBody.error)), JSON.stringify(roApi));
    c.check('只读模式下 HTTP GET 仍放行', roApi.getStatus === 200 && roApi.getOk === true, `status=${roApi.getStatus} ok=${roApi.getOk}`);

    // 去 Modbus 页连接并尝试写寄存器
    await nav(page, 'Modbus TCP');
    await page.waitForTimeout(800);
    const card = (t) => pg().locator('.card').filter({ hasText: t }).first();
    const connCard = card('Modbus 连接');
    const discBtn = connCard.locator('button', { hasText: /^断开$/ });
    if (await discBtn.isEnabled().catch(() => false)) { await discBtn.click(); await page.waitForTimeout(700); }
    const modeSel = connCard.locator('select').first();
    if ((await modeSel.inputValue().catch(() => '')) !== 'tcp') await modeSel.selectOption({ label: 'TCP' }).catch(() => {});
    await connCard.locator('input').nth(0).fill('127.0.0.1');
    await connCard.locator('input').nth(1).fill('1502');
    await clearToasts(page);
    await connCard.locator('button', { hasText: /^连接$/ }).click();
    const tConn = await waitToast('Modbus 已连接', 8000);
    c.check('只读模式下仍可连接 Modbus', !!tConn, tConn || JSON.stringify(await toasts(page)));
    await page.waitForTimeout(500);
    const quick = card('快速读写');
    await quick.locator('select').first().selectOption({ label: '06:写寄存器' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('5');
    await quick.locator('input').nth(1).fill('777');
    await clearToasts(page);
    const dlgBefore = dialogs.length;
    await quick.locator('button', { hasText: '执行' }).click();
    await page.waitForTimeout(1800);
    const wToasts = await toasts(page);
    const wDialogs = dialogs.slice(dlgBefore);
    const wPage = await page.locator('.main').innerText();
    await shot(page, 'au-t06-write-blocked');
    c.check('只读模式下 Modbus 写入被拦截（无“写入成功”）', !wToasts.some((x) => x.includes('写入成功')) && !/写入成功/.test(wPage), `toasts=${JSON.stringify(wToasts)} dialogs=${JSON.stringify(wDialogs)}`);
    c.check('拦截时给出只读提示', wToasts.some((x) => /只读|拦截|禁止/.test(x)) || wDialogs.some((x) => /只读|拦截|禁止/.test(x)) || /只读|拦截|禁止/.test(wPage), `toasts=${JSON.stringify(wToasts)} dialogs=${JSON.stringify(wDialogs)}`);

    // 回审计页确认新增一条失败记录且含只读拦截信息
    await nav(page, '审计日志');
    await page.waitForTimeout(1000);
    const after = await rowData();
    const newest = after.slice(0, Math.max(0, after.length - before.length));
    const blockedRow = after.find((r) => /holding:5|hold:5/.test(r[4]) && r[7].includes('失败'));
    c.check('只读拦截写入被记入审计日志（失败）', after.length > before.length && !!blockedRow, `rows ${before.length}->${after.length}; newest=${newest[0] ? newest[0].join(' | ') : '无'}; blocked=${blockedRow ? blockedRow.join(' | ') : '未找到'}`);
    await shot(page, 'au-t07-audit-blocked');

    // 关闭只读
    const roSw2 = pg().locator('button.ro-switch').first();
    await clearToasts(page);
    await roSw2.click();
    await page.waitForTimeout(700);
    const roOff = await roSw2.getAttribute('class');
    c.check('关闭只读模式恢复可写', !/on/.test(roOff || '') && (await toasts(page)).some((x) => x.includes('已关闭只读')), `cls=${roOff} toasts=${JSON.stringify(await toasts(page))}`);

    // 再回 Modbus 验证写入恢复成功
    await nav(page, 'Modbus TCP');
    await page.waitForTimeout(800);
    const quick2 = card('快速读写');
    await quick2.locator('select').first().selectOption({ label: '06:写寄存器' });
    await page.waitForTimeout(300);
    await quick2.locator('input').nth(0).fill('5');
    await quick2.locator('input').nth(1).fill('777');
    await clearToasts(page);
    await quick2.locator('button', { hasText: '执行' }).click();
    const tOk = await waitToast('写入成功', 6000);
    c.check('关闭只读后 Modbus 写入恢复正常', !!tOk, tOk || JSON.stringify(await toasts(page)));
    await page.waitForTimeout(400);
    // 恢复写入原值 1234
    await clearToasts(page);
    await quick2.locator('input').nth(1).fill('1234');
    await quick2.locator('button', { hasText: '执行' }).click();
    await waitToast('写入成功', 5000);

    // 断开 Modbus
    const disc2 = card('Modbus 连接').locator('button', { hasText: /^断开$/ });
    if (await disc2.isEnabled().catch(() => false)) { await disc2.click(); await page.waitForTimeout(600); }
  } catch (e) {
    c.check('测试脚本异常', false, e.message + '\n' + (e.stack || '').split('\n').slice(1, 3).join('\n'));
    await shot(page, 'au-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-audit.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
