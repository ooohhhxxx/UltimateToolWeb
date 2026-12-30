// Modbus TCP 页面功能测试（TCP 连接、读/写寄存器与线圈、点位监控、轮询、显示格式、导出、断开）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  const dialogQueue = [];
  const dialogs = [];
  page.on('dialog', async (d) => {
    let v;
    if (d.type() === 'prompt') { v = dialogQueue.length ? dialogQueue.shift() : d.defaultValue(); }
    dialogs.push(d.type() + ': ' + d.message() + ' => ' + v);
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
  const card = (title) => pg().locator('.card').filter({ hasText: title }).first();

  try {
    await nav(page, 'Modbus TCP');
    // 0. 清理旧连接状态
    const connCard = card('Modbus 连接');
    const discBtn = connCard.locator('button', { hasText: /^断开$/ });
    if (await discBtn.isEnabled().catch(() => false)) { await discBtn.click(); await page.waitForTimeout(800); }
    await clearToasts(page);

    // 1. 切换到 RTU 查看串口参数后切回 TCP
    const modeSel = connCard.locator('select').first();
    await modeSel.selectOption({ label: 'RTU（串口）' });
    await page.waitForTimeout(400);
    const rtuText = await connCard.innerText();
    c.check('切换 RTU 模式显示串口参数', /串口|波特率|校验/.test(rtuText), rtuText.replace(/\n/g, ' ').slice(0, 80));
    await modeSel.selectOption({ label: 'TCP' });
    await page.waitForTimeout(300);

    // 2. TCP 连接
    const ipInput = connCard.locator('input').nth(0);
    await ipInput.fill('127.0.0.1');
    await connCard.locator('input').nth(1).fill('1502');
    await connCard.locator('button', { hasText: /^连接$/ }).click();
    const tConn = await waitToast('Modbus 已连接', 8000);
    c.check('Modbus TCP 连接成功', !!tConn, tConn || JSON.stringify(await toasts(page)));
    await page.waitForTimeout(600);
    await shot(page, 'mb-t01-connected');

    // 3. 读保持寄存器 03
    const quick = card('快速读写');
    const fnSel = quick.locator('select').first();
    await fnSel.selectOption({ label: '03:读保持寄存器' });
    await page.waitForTimeout(300);
    let qInputs = quick.locator('input');
    await qInputs.nth(0).fill('0');
    await qInputs.nth(1).fill('4');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    const tRead = await waitToast('读取成功', 6000);
    await page.waitForTimeout(500);
    let pageTxt = await pg().innerText();
    c.check('03 读保持寄存器 @0×4 返回 11 22 33 44', !!tRead && pageTxt.includes('11 22 33 44'), tRead || pageTxt.slice(-300));
    await shot(page, 'mb-t02-read-holding');

    // 4. 读输入寄存器 04
    await fnSel.selectOption({ label: '04:读输入寄存器' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('0');
    await quick.locator('input').nth(1).fill('4');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    await waitToast('读取成功', 6000);
    await page.waitForTimeout(400);
    pageTxt = await pg().innerText();
    c.check('04 读输入寄存器 @0×4 返回 7 8 9 10', pageTxt.includes('7 8 9 10'), pageTxt.slice(-200));

    // 5. 读线圈 01
    await fnSel.selectOption({ label: '01:读线圈' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('0');
    await quick.locator('input').nth(1).fill('4');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    await waitToast('读取成功', 6000);
    await page.waitForTimeout(400);
    pageTxt = await pg().innerText();
    c.check('01 读线圈 @0×4 返回 0 1 0 1', pageTxt.includes('0 1 0 1'), pageTxt.slice(-200));

    // 6. 读离散输入 02
    await fnSel.selectOption({ label: '02:读离散输入' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('0');
    await quick.locator('input').nth(1).fill('4');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    await waitToast('读取成功', 6000);
    await page.waitForTimeout(400);
    pageTxt = await pg().innerText();
    c.check('02 读离散输入 @0×4 返回 1 0 1 0', pageTxt.includes('1 0 1 0'), pageTxt.slice(-200));

    // 6.1 v1.1.27：地址换算提示 + 越界地址返回中文异常说明（不再直接抛 pymodbus 英文原文）
    await fnSel.selectOption({ label: '04:读输入寄存器' });
    await page.waitForTimeout(300);
    const quickTxt = await quick.innerText();
    const addrInp = quick.locator('input').nth(0);
    c.check('快速读写显示地址换算提示（40001→0）', quickTxt.includes('40001') && quickTxt.includes('协议地址'), quickTxt.replace(/\n/g, ' ').slice(0, 140));
    c.check('地址输入框带换算悬停提示', /40001→0/.test((await addrInp.getAttribute('title')) || ''), await addrInp.getAttribute('title'));
    await addrInp.fill('40000');
    await quick.locator('input').nth(1).fill('10');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    const tBadAddr = await waitToast('非法数据地址', 6000);
    await page.waitForTimeout(400);
    pageTxt = await pg().innerText();
    c.check('越界地址提示设备异常码 02（中文说明）', !!tBadAddr && pageTxt.includes('异常码 02') && pageTxt.includes('03:读保持寄存器') && !pageTxt.includes('ExceptionResponse'), tBadAddr || pageTxt.slice(-300));
    await shot(page, 'mb-t02b-error-friendly');

    // 7. 写保持寄存器 06（带确认）
    await fnSel.selectOption({ label: '06:写寄存器' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('5');
    await quick.locator('input').nth(1).fill('1234');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    const tWrite = await waitToast('写入成功', 6000);
    c.check('06 写保持寄存器 @5=1234', !!tWrite, tWrite || JSON.stringify(await toasts(page)) + ' ' + JSON.stringify(dialogs.slice(-2)));
    await page.waitForTimeout(400);

    // 8. 回读寄存器 5
    await fnSel.selectOption({ label: '03:读保持寄存器' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('5');
    await quick.locator('input').nth(1).fill('1');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    await waitToast('读取成功', 6000);
    await page.waitForTimeout(400);
    pageTxt = await pg().innerText();
    c.check('回读寄存器 @5 为 1234', pageTxt.includes('← 1234'), pageTxt.slice(-200));

    // 9. 写线圈 05
    await fnSel.selectOption({ label: '05:写线圈' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('4');
    await quick.locator('input').nth(1).fill('1');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    const tWriteCoil = await waitToast('写入成功', 6000);
    c.check('05 写线圈 @4=1', !!tWriteCoil, tWriteCoil || JSON.stringify(await toasts(page)));
    await page.waitForTimeout(400);
    // 回读线圈 4
    await fnSel.selectOption({ label: '01:读线圈' });
    await page.waitForTimeout(300);
    await quick.locator('input').nth(0).fill('4');
    await quick.locator('input').nth(1).fill('1');
    await clearToasts(page);
    await quick.locator('button', { hasText: '执行' }).click();
    await waitToast('读取成功', 6000);
    await page.waitForTimeout(400);
    pageTxt = await pg().innerText();
    c.check('回读线圈 @4 为 1', pageTxt.includes('← 1'), pageTxt.slice(-120));

    // 10. 添加监控点位（三次 prompt）
    const mon = card('寄存器实时监控');
    dialogQueue.push('20', '2', 'holding');
    await mon.locator('button', { hasText: '添加' }).click();
    await page.waitForTimeout(1200);
    await shot(page, 'mb-t03-points-added');
    const monText = await mon.innerText();
    c.check('添加监控点位（起始 20 数量 2 holding）', monText.includes('20') && monText.includes('21') && dialogs.length >= 3, dialogs.slice(-3).join(' ; '));

    // 11. 开始轮询
    await clearToasts(page);
    const pollBtn = mon.locator('button').filter({ hasText: /开始轮询|停止轮询/ }).first();
    await pollBtn.click();
    await page.waitForTimeout(2600);
    let pollT = await waitToast('开始轮询', 2000);
    let monTxt = await mon.innerText();
    c.check('开始轮询并刷新点位值', !!pollT || /本轮\s+\d+\s*ms/.test(monTxt), pollT || monTxt.slice(-120));
    await shot(page, 'mb-t04-polling');
    // 停止轮询
    if ((await pollBtn.innerText()).includes('停止')) { await pollBtn.click(); await page.waitForTimeout(600); }
    c.check('停止轮询恢复按钮', (await mon.locator('button').filter({ hasText: /开始轮询/ }).count()) > 0, await pollBtn.innerText());

    // 12. 切换十六进制显示
    const fmtSel = mon.locator('select').first();
    await fmtSel.selectOption({ label: '十六进制' });
    await page.waitForTimeout(500);
    monTxt = await mon.innerText();
    c.check('切换十六进制显示（11→000B）', /000B/i.test(monTxt) || /000b/i.test(monTxt) || monTxt.includes('000B'), monTxt.slice(0, 200));

    // 13. 更多操作：读一轮 / 导出 CSV
    await mon.locator('button', { hasText: '···' }).click();
    await page.waitForTimeout(400);
    const menuItems = await page.locator('.more-menu:visible').last().innerText();
    c.check('打开更多操作菜单', menuItems.includes('导出 CSV'), menuItems.replace(/\n/g, ' | '));
    const dlPromise = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await page.locator('.more-menu:visible').last().locator('button.more-item').filter({ hasText: '导出 CSV' }).click();
    const dl = await dlPromise;
    c.check('导出点位 CSV', !!dl, dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) await safeSave(dl, path.join(__dirname, 'shots', 'modbus-points.csv'));

    // 14. 清空报文日志
    const logPanel = pg().locator('.card, .panel').filter({ hasText: '报文日志' }).last();
    const clearBtn = pg().locator('button', { hasText: '清空' }).last();
    await clearBtn.click();
    await page.waitForTimeout(500);
    const afterClear = await pg().innerText();
    c.check('清空报文日志', !afterClear.includes('← 11 22 33 44'), afterClear.slice(-150));

    // 15. 断开连接
    await clearToasts(page);
    await connCard.locator('button', { hasText: /^断开$/ }).click();
    const tDisc = await waitToast('Modbus 已断开', 5000);
    c.check('断开 Modbus 连接', !!tDisc, tDisc || JSON.stringify(await toasts(page)));
    await shot(page, 'mb-t05-disconnected');
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'mb-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-modbus.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
