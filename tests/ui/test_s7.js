// S7 PLC 页面功能测试（连接、快速读写、地址表监控、块读取、导出、日志、断开）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  const dialogs = [];
  page.on('dialog', async (d) => {
    dialogs.push(d.type() + ': ' + d.message());
    try { if (d.type() === 'prompt') await d.accept(d.defaultValue()); else await d.accept(); } catch (e) {}
  });
  const pg = () => page.locator('section.page:visible').first();
  const card = (title) => pg().locator('.card').filter({ hasText: title }).first();

  try {
    await nav(page, 'S7 PLC');
    await card('地址表监控').locator('select').first().selectOption({ label: '十进制' }).catch(() => {});
    await page.waitForTimeout(300);
    const conn = card('S7 连接');
    const disc = conn.locator('button', { hasText: /^断开$/ });
    if (await disc.isEnabled().catch(() => false)) { await disc.click(); await page.waitForTimeout(800); }
    const ins = conn.locator('input');
    await ins.nth(0).fill('127.0.0.1');
    await ins.nth(1).fill('1102');
    await conn.locator('button', { hasText: /^连接$/ }).click();
    await page.waitForTimeout(2000);
    let txt = await pg().innerText();
    c.check('S7 连接成功（日志记录连接成功）', txt.includes('连接成功 127.0.0.1:1102'), txt.slice(-160));
    await shot(page, 's7-t01-connected');

    const quick = card('快速读写');
    const qInputs = quick.locator('input');
    const typeSel = quick.locator('select').first();

    // 快速读取 DB1.DBW0
    await qInputs.nth(0).fill('DB1.DBW0');
    await typeSel.selectOption({ label: '自动' });
    await qInputs.nth(1).fill('1');
    await quick.locator('button', { hasText: /^读取$/ }).click();
    await page.waitForTimeout(1200);
    txt = await pg().innerText();
    c.check('快速读取 DB1.DBW0 = 1234', txt.includes('上次读取：1234'), (txt.match(/上次读取：[^\n]*/) || [''])[0]);
    await shot(page, 's7-t02-read');

    // 快速写入 DB1.DBW4 = 4321
    await qInputs.nth(0).fill('DB1.DBW4');
    await qInputs.nth(2).fill('4321');
    await quick.locator('button', { hasText: /^写入$/ }).click();
    await page.waitForTimeout(1200);
    txt = await pg().innerText();
    c.check('快速写入 DB1.DBW4 = 4321', txt.includes('写 DB1.DBW4') || txt.includes('4321'), (txt.match(/\[[^\]]+\][^\n]*4321[^\n]*/) || [''])[0] + ' ' + JSON.stringify(dialogs.slice(-1)));

    // 回读 DB1.DBW4
    await qInputs.nth(0).fill('DB1.DBW4');
    await quick.locator('button', { hasText: /^读取$/ }).click();
    await page.waitForTimeout(1200);
    txt = await pg().innerText();
    c.check('回读 DB1.DBW4 = 4321', txt.includes('上次读取：4321'), (txt.match(/上次读取：[^\n]*/) || [''])[0]);

    // 读 BYTE DB1.DBB2
    await qInputs.nth(0).fill('DB1.DBB2');
    await typeSel.selectOption({ label: 'BYTE' });
    await qInputs.nth(1).fill('1');
    await quick.locator('button', { hasText: /^读取$/ }).click();
    await page.waitForTimeout(1200);
    txt = await pg().innerText();
    c.check('读取 DB1.DBB2 (BYTE) = 7', txt.includes('上次读取：7'), (txt.match(/上次读取：[^\n]*/) || [''])[0]);

    // 地址表监控：刷新一次 / 读一轮
    const mon = card('地址表监控');
    await mon.locator('button', { hasText: '···' }).click();
    await page.waitForTimeout(300);
    await page.locator('.more-menu:visible').last().locator('button.more-item').filter({ hasText: '读一轮' }).click();
    await page.waitForTimeout(1500);
    const monTxt = await mon.innerText();
    c.check('地址表读一轮显示 DB1.DBW0 = 1234', monTxt.includes('1234'), monTxt.slice(0, 260).replace(/\n/g, ' | '));
    await shot(page, 's7-t03-monitor');

    // 十六进制显示
    await mon.locator('select').first().selectOption({ label: '十六进制' });
    await page.waitForTimeout(500);
    const monHex = await mon.innerText();
    c.check('地址表切换十六进制（1234 → 0x4D2）', /0x4D2/i.test(monHex), monHex.match(/DB1\.DBW0[^\n]*/)?.[0] || monHex.slice(0, 150));

    // 轮询开关
    const pollBtn = mon.locator('button').filter({ hasText: /开始轮询|停止轮询/ }).first();
    await pollBtn.click();
    await page.waitForTimeout(1200);
    const pollStarted = (await pollBtn.innerText()).includes('停止');
    if (pollStarted) { await pollBtn.click(); await page.waitForTimeout(500); }
    c.check('地址表轮询开始/停止', pollStarted, 'btn=' + (await pollBtn.innerText()));

    // 导出地址表
    const dlPromise = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await mon.locator('button', { hasText: /^导出$/ }).click();
    const dl = await dlPromise;
    c.check('导出地址表文件', !!dl, dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) await safeSave(dl, path.join(__dirname, 'shots', dl.suggestedFilename()));

    // 块读取
    const blk = card('块读取');
    await blk.locator('button', { hasText: '读取块' }).click();
    await page.waitForTimeout(1500);
    const blkTxt = await blk.innerText();
    c.check('块读取 DB1.DBB0 长度 8 解析出 1234 与原始字节', blkTxt.includes('1234') && /04d2/i.test(blkTxt), blkTxt.slice(0, 300).replace(/\n/g, ' | '));
    await shot(page, 's7-t04-block');

    // 添加字段
    const before = await blk.locator('select').count();
    await blk.locator('button', { hasText: '添加字段' }).click();
    await page.waitForTimeout(400);
    const after = await blk.locator('select').count();
    c.check('块读取添加字段', after > before, `select ${before} -> ${after}`);
    await blk.locator('button', { hasText: /^读取块$/ }).click();
    await page.waitForTimeout(900);

    // 清空日志
    await pg().locator('button', { hasText: /^清空$/ }).last().click();
    await page.waitForTimeout(400);
    txt = await pg().innerText();
    c.check('清空读写日志', !txt.includes('连接成功 127.0.0.1:1102'), '');

    // 断开
    await conn.locator('button', { hasText: /^断开$/ }).click();
    await page.waitForTimeout(1000);
    txt = await pg().innerText();
    c.check('断开 S7 连接', txt.includes('已断开'), txt.slice(-120).replace(/\n/g, ' | '));
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 's7-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-s7.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
