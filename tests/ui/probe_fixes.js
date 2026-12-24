const { open, nav, toasts, clearToasts } = require('./lib');
(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  page.on('dialog', async (d) => { console.log('DIALOG', d.type(), d.message().slice(0, 60)); try { await d.accept(); } catch (e) {} });
  const pg = () => page.locator('section.page:visible').first();
  const res = (k, ok, detail) => console.log((ok ? 'PASS' : 'FAIL') + ' | ' + k + ' | ' + (detail === undefined ? '' : JSON.stringify(detail)));

  // ---- 1. 状态栏 hint ----
  await nav(page, '设置');
  await page.waitForTimeout(800);
  const hint0 = await page.locator('#statusHint').innerText();
  const roRow = pg().locator('.set-row').filter({ has: page.locator('b', { hasText: '断线自动重连' }) }).first();
  await roRow.locator('button').click();
  await page.waitForTimeout(700);
  const hint1 = await page.locator('#statusHint').innerText();
  await roRow.locator('button').click();
  await page.waitForTimeout(700);
  const hint2 = await page.locator('#statusHint').innerText();
  res('状态栏 hint：切换设置后显示「设置已保存」', hint1.includes('设置已保存') || hint2.includes('设置已保存'), [hint0, hint1, hint2]);

  // ---- 2. 串口未选端口提示 ----
  await nav(page, '串口调试');
  await page.waitForTimeout(900);
  const portSel = pg().locator('select').first();
  await portSel.selectOption('');
  await page.waitForTimeout(300);
  const openBtn = pg().locator('button', { hasText: '打开串口' });
  const dis = await openBtn.isDisabled();
  const title = await openBtn.getAttribute('title');
  await clearToasts(page);
  await openBtn.click();
  await page.waitForTimeout(500);
  const ts = await toasts(page);
  res('串口未选端口：按钮可点并提示「请先选择串口」', !dis && ts.some((x) => x.includes('请先选择串口')), { disabled: dis, title, ts });

  // ---- 3. HTTP 历史回填 ----
  await nav(page, 'HTTP 调试');
  await page.waitForTimeout(600);
  const inputs = pg().locator('.http-url-row input');
  await inputs.nth(0).fill('http://127.0.0.1:18080');
  await inputs.nth(1).fill('/');
  await inputs.nth(2).fill('/echo');
  await pg().locator('select').nth(1).selectOption({ label: 'POST' });
  await clearToasts(page);
  await pg().locator('button', { hasText: /^发送$/ }).click();
  await page.waitForTimeout(1500);
  let mainTxt = await pg().innerText();
  res('HTTP 预置 POST /echo 返回 200', mainTxt.includes('200 OK'), (mainTxt.match(/\d{3} [^\n]*/) || [''])[0]);
  await pg().locator('button', { hasText: /^历史$/ }).click();
  await page.waitForTimeout(700);
  await page.locator('.modal-bg:visible .http-hist-url').first().click();
  await page.waitForTimeout(700);
  const vals = []; for (let i = 0; i < 3; i++) vals.push(await inputs.nth(i).inputValue());
  res('HTTP 历史回填拆出 主机 + 路径', vals[0] === 'http://127.0.0.1:18080' && vals[2] === '/echo', vals);
  await inputs.nth(2).fill('/status/404');
  await pg().locator('select').nth(1).selectOption({ label: 'GET' });
  await clearToasts(page);
  await pg().locator('button', { hasText: /^发送$/ }).click();
  await page.waitForTimeout(1500);
  mainTxt = await pg().innerText();
  res('回填后改路径 GET /status/404 可得 404（主机仍在）', mainTxt.includes('404 Not Found') && mainTxt.includes('"error": "not found"'), (mainTxt.match(/404 Not Found/) || [''])[0]);

  // ---- 4. toast 停留时间 ----
  await inputs.nth(2).fill('/echo');
  await pg().locator('select').nth(1).selectOption({ label: 'POST' });
  const ta = pg().locator('textarea').first();
  await ta.fill('{"a":1}');
  await clearToasts(page);
  const t0 = Date.now();
  await pg().locator('button', { hasText: /^格式化$/ }).click();
  let seen = false, gone = 0;
  for (let i = 0; i < 60; i++) {
    await page.waitForTimeout(100);
    const has = (await page.locator('#toasts').innerText()).trim().length > 0;
    if (has) seen = true;
    if (seen && !has) { gone = Date.now() - t0; break; }
  }
  res('toast 停留时间约 3200ms', seen && gone >= 2900 && gone <= 3900, { seen, gone });

  // ---- 5. 场景菜单置灰原因 ----
  await nav(page, '场景编排');
  await page.waitForTimeout(900);
  await pg().locator('button', { hasText: '···' }).first().click();
  await page.waitForTimeout(400);
  const items = await page.locator('.more-menu:visible button.more-item').evaluateAll((els) => els.map((e) => ({ label: e.innerText.replace(/\n/g, ' ').trim(), disabled: e.disabled, title: e.title })));
  const bad = items.filter((x) => x.disabled && x.label !== '导入场景 JSON' && !x.title);
  res('场景菜单置灰项带原因 title', items.length === 4 && bad.length === 0, items);
  await page.keyboard.press('Escape');
  await page.mouse.click(400, 400);

  res('无前端 JS 运行时错误', errors.length === 0, errors.slice(0, 3));
  console.log('done');
  await browser.close();
})();
