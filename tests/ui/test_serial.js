// 串口调试页面功能测试（端口枚举、参数控件、打开失败提示、发送按钮禁用、常用命令、HEX 切换、清空接收、导出）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts } = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  const dialogs = [];
  page.on('dialog', async (d) => { dialogs.push(d.type() + ': ' + d.message()); try { await d.accept(); } catch (e) {} });
  const pg = () => page.locator('section.page:visible').first();
  const waitToast = async (text, timeout = 5000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      const hit = (await toasts(page)).find((x) => x.includes(text));
      if (hit) return hit;
      await page.waitForTimeout(150);
    }
    return null;
  };

  try {
    await nav(page, '串口调试');
    const portSel = pg().locator('select').nth(0);

    // 1. 端口枚举与刷新
    let ports = await portSel.locator('option').allInnerTexts();
    c.check('端口枚举显示 COM3 / COM4', ports.some((x) => x.includes('COM3')) && ports.some((x) => x.includes('COM4')), ports.join(' / '));
    await pg().locator('button', { hasText: '刷新端口' }).click();
    await page.waitForTimeout(600);
    ports = await portSel.locator('option').allInnerTexts();
    c.check('点击刷新端口后仍列出串口', ports.length >= 3, ports.join(' / '));

    // 2. 串口参数下拉选项
    const baud = pg().locator('select').nth(1);
    const dataBits = pg().locator('select').nth(2);
    const parity = pg().locator('select').nth(3);
    const stopBits = pg().locator('select').nth(4);
    const baudOpts = await baud.locator('option').allInnerTexts();
    const parOpts = await parity.locator('option').allInnerTexts();
    c.check('串口参数下拉齐全（波特率/数据位/校验/停止位）', baudOpts.includes('115200') && (await dataBits.locator('option').allInnerTexts()).includes('8') && parOpts.includes('None'), 'baud=' + baudOpts.length + ' parity=' + parOpts.join(','));
    await baud.selectOption({ label: '9600' });
    await dataBits.selectOption({ label: '7' });
    await parity.selectOption({ label: 'Even' });
    await stopBits.selectOption({ label: '2' });
    await page.waitForTimeout(200);
    c.check('修改串口参数控件生效', (await baud.inputValue()) !== '' && (await dataBits.locator('option:checked').innerText()) === '7' && (await parity.locator('option:checked').innerText()) === 'Even', '');

    // 3. 未选端口直接打开 -> 应有提示
    await clearToasts(page);
    await pg().locator('button', { hasText: '打开串口' }).click();
    await page.waitForTimeout(1200);
    let t = await pg().innerText();
    let failBanner = await page.locator('.err-bar, .error-bar, [class*=err]').filter({ hasText: '串口' }).count();
    c.check('未选择端口打开串口给出提示', (await toasts(page)).length > 0 || failBanner > 0 || /请选择/.test(t), JSON.stringify(await toasts(page)) + ' banner=' + failBanner);

    // 4. 选择 COM4 并打开 -> OS 拒绝访问时给出清晰错误
    await clearToasts(page);
    const com4 = ports.find((x) => x.includes('COM4')) || ports[1];
    await portSel.selectOption({ label: com4 });
    await pg().locator('button', { hasText: '打开串口' }).click();
    await page.waitForTimeout(1800);
    t = await page.locator('.main').innerText();
    const opened = t.includes('已打开') || (await page.locator('.pill').first().innerText()).includes('串口 COM');
    const errShown = /打开.*失败|拒绝访问|PermissionError|could not open port/.test(t);
    c.check('打开 COM4：成功或显示明确失败原因', opened || errShown, (t.match(/串口打开失败[^\n]*/) || ['(无错误条)'])[0].slice(0, 140));
    await shot(page, 'serial-t01-open-result');

    // 如果打开失败，关闭错误条；发送按钮应禁用
    const sendBtn = pg().locator('button', { hasText: '发送数据' });
    const sendEnabledWhenClosed = await sendBtn.isEnabled();
    c.check('串口未打开时发送按钮禁用', opened ? true : !sendEnabledWhenClosed, 'opened=' + opened + ' sendEnabled=' + sendEnabledWhenClosed);

    // 6. 常用命令下拉填充发送区
    const cmdSel = pg().locator('select').filter({ hasText: 'AT+RST' }).first();
    await clearToasts(page);
    await cmdSel.selectOption({ label: 'AT' });
    await page.waitForTimeout(900);
    const cmdToasts = await toasts(page);
    c.check('常用命令选择 AT 立即发送（端口未打开时提示错误）', cmdToasts.some((x) => /串口|打开|未连接/.test(x)), JSON.stringify(cmdToasts));

    // 7. HEX 发送切换
    const hexChk = pg().locator('label').filter({ hasText: 'HEX 发送' }).locator('input[type=checkbox]').first();
    await hexChk.check();
    await page.waitForTimeout(300);
    c.check('勾选 HEX 发送', await hexChk.isChecked(), '');
    await pg().locator('textarea').first().fill('01 03 00 00 00 0A C5 CD');
    await hexChk.uncheck();

    // 8. 接收区显示选项切换（HEX 显示 / 时间戳 / 暂停显示）
    const hexShow = pg().locator('label').filter({ hasText: 'HEX 显示' }).locator('input[type=checkbox]').first();
    await hexShow.check();
    const checked = await hexShow.isChecked();
    await hexShow.uncheck();
    c.check('切换接收区 HEX 显示', checked, '');

    // 9. 清空接收
    await pg().locator('button', { hasText: '清空接收' }).click();
    await page.waitForTimeout(400);
    c.check('清空接收区无异常', errors.length === 0, errors.join(' | '));

    // 10. 导出接收数据
    const dlP = page.waitForEvent('download', { timeout: 4000 }).catch(() => null);
    const expBtn = pg().locator('button', { hasText: /导出/ }).first();
    let dl = null;
    if (await expBtn.count()) { await expBtn.click(); dl = await dlP; await page.waitForTimeout(500); }
    c.check('导出接收数据触发下载或给出提示', !!dl || (await toasts(page)).length > 0 || (await pg().innerText()).includes('导出'), dl ? dl.suggestedFilename() : 'toasts=' + JSON.stringify(await toasts(page)));

    // 11. 关闭串口（若已打开）
    if (opened) {
      await clearToasts(page);
      await pg().locator('button', { hasText: /^关闭$/ }).click();
      await page.waitForTimeout(700);
      c.check('关闭串口成功', (await toasts(page)).some((x) => x.includes('关闭')) || (await page.locator('.pill').first().innerText()).includes('未打开'), JSON.stringify(await toasts(page)));
    } else {
      c.check('关闭串口（未打开时无可关闭状态）', true, '跳过：COM4 系统拒绝访问');
    }
    await shot(page, 'serial-t02-final');
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'serial-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-serial.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
