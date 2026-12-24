// HTTP 调试页面功能测试（模板、请求头、格式化、发送、响应头/详情、复制、历史、404、重置 request-id）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts } = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']).catch(() => {});
  const c = makeCheck();
  const dialogs = [];
  page.on('dialog', async (d) => { dialogs.push(d.type() + ': ' + d.message()); try { await d.accept(); } catch (e) {} });
  const pg = () => page.locator('section.page:visible').first();
  const mainText = () => page.locator('.main').innerText();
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
    await nav(page, 'HTTP 调试');
    const tpl = pg().locator('select').first();
    const opts = await tpl.locator('option').allInnerTexts();
    c.check('HTTP 模板列表包含 RCS-2000 预设', opts.includes('自定义请求') && opts.some((x) => x.includes('RCS-2000 任务下发')), opts.join(' / '));

    // 1. 选择模板自动填充
    await tpl.selectOption({ label: 'RCS-2000 任务下发' }).catch(async () => {
      await tpl.selectOption({ index: 1 });
    });
    await page.waitForTimeout(600);
    const hostIn = pg().locator('input[placeholder^="10.1.2.3"]').first();
    const baseIn = pg().locator('input[placeholder="/rcs/rtas"]').first();
    const pathIn = pg().locator('input[placeholder^="/api/robot"]').first();
    const pPath = await pathIn.inputValue();
    c.check('选择模板自动填充基础路径/接口路径', pPath.includes('/api/robot/controller/task/submit') && (await baseIn.inputValue()).includes('/rcs/rtas'), `base=${await baseIn.inputValue()} path=${pPath}`);

    // 2. 改为本地回显服务的 POST
    await hostIn.fill('http://127.0.0.1:18080');
    await baseIn.fill('/');
    await pathIn.fill('/echo');
    const methodSel = pg().locator('select').nth(1);
    await methodSel.selectOption({ label: 'POST' });
    const ta = pg().locator('textarea').first();
    // 3. 非法 JSON 格式化 -> 提示
    await ta.fill('{bad json');
    await clearToasts(page);
    await pg().locator('button', { hasText: /^格式化$/ }).click();
    const tBad = await waitToast('JSON 格式有误', 3000);
    c.check('非法 JSON 格式化给出提示且不改动', !!tBad && (await ta.inputValue()) === '{bad json', tBad || JSON.stringify(await toasts(page)));

    // 4. 合法 JSON 格式化
    await ta.fill('{"hello":"world","n":1}');
    await clearToasts(page);
    await pg().locator('button', { hasText: /^格式化$/ }).click();
    const tFmt = await waitToast('已格式化', 3000);
    const pretty = await ta.inputValue();
    c.check('合法 JSON 格式化成功', !!tFmt && pretty.includes('\n') && pretty.includes('"hello"'), JSON.stringify(pretty.slice(0, 40)));

    // 5. 设置请求头弹窗：添加自定义头
    await pg().locator('button', { hasText: '设置请求头' }).click();
    await page.waitForTimeout(400);
    const modal = page.locator('.modal-bg:visible .modal').last();
    const beforeCount = await modal.locator('input[placeholder="Header 名"]').count();
    await modal.locator('button', { hasText: '+ 添加' }).click();
    await page.waitForTimeout(200);
    const names = modal.locator('input[placeholder="Header 名"]');
    const vals = modal.locator('input[placeholder="值"]');
    const afterCount = await names.count();
    await names.last().fill('X-Test-UI');
    await vals.last().fill('yes');
    await shot(page, 'http-t01-headers');
    await modal.locator('button', { hasText: '完成' }).click();
    await page.waitForTimeout(500);
    const mainAfterHdr = await mainText();
    c.check('请求头弹窗添加自定义头并生效', afterCount === beforeCount + 1 && mainAfterHdr.includes(`请求头 ${afterCount} 项`), `rows ${beforeCount}->${afterCount}; ${(mainAfterHdr.match(/请求头[^\n]*/) || [''])[0]}`);
    await clearToasts(page);
    await pg().locator('button', { hasText: '重置 request-id' }).click();
    const tRid = await waitToast('已重置', 3000);
    c.check('重置 request-id 提示', !!tRid, tRid || JSON.stringify(await toasts(page)));

    // 6. 发送 POST 请求
    await pg().locator('button', { hasText: /^发送$/ }).click();
    await page.waitForTimeout(1800);
    await shot(page, 'http-t02-response');
    let main = await mainText();
    c.check('POST 回显服务返回 200 OK', main.includes('200 OK'), (main.match(/响应[^\n]*/) || [''])[0]);
    c.check('响应体包含回显的 JSON 与自定义请求头', main.includes('"ok": true') && main.includes('hello') && main.includes('world') && /X-Test-UI/i.test(main) && /X-Lr-Request-Id/i.test(main), main.slice(main.indexOf('响应'), main.indexOf('响应') + 500).replace(/\n/g, ' '));
    c.check('请求自动携带 X-Lr-Request-Id 与 X-Lr-Version', /X-Lr-Request-Id/i.test(main) && /X-Lr-Version/i.test(main), '');

    // 7. 切换响应头 Tab
    await pg().getByText('响应头', { exact: true }).first().click();
    await page.waitForTimeout(500);
    main = await mainText();
    c.check('响应头 Tab 显示 X-Echo-Server', /X-Echo-Server/i.test(main) && /utw-test/i.test(main), main.slice(main.indexOf('响应头'), main.indexOf('响应头') + 260).replace(/\n/g, ' '));
    await shot(page, 'http-t03-resp-headers');
    await pg().getByText('请求详情', { exact: true }).first().click();
    await page.waitForTimeout(400);
    main = await mainText();
    c.check('请求详情 Tab 显示请求信息', main.includes('/echo') && main.includes('POST'), '');
    await pg().getByText('响应体', { exact: true }).first().click();
    await page.waitForTimeout(300);

    // 8. 复制响应体 / 复制 cURL
    await clearToasts(page);
    await pg().locator('button', { hasText: /^复制$/ }).first().click();
    await page.waitForTimeout(500);
    let ts = await toasts(page);
    c.check('复制响应体给出反馈', ts.some((x) => /已复制|复制失败/.test(x)), JSON.stringify(ts));
    await clearToasts(page);
    await pg().locator('button', { hasText: '复制 cURL' }).click();
    await page.waitForTimeout(500);
    ts = await toasts(page);
    c.check('复制 cURL 给出反馈', ts.some((x) => /已复制|复制失败|先填地址/.test(x)), JSON.stringify(ts));

    // 9. 历史记录弹窗
    await pg().locator('button', { hasText: /^历史$/ }).click();
    await page.waitForTimeout(700);
    const histModal = page.locator('.modal-bg:visible .modal').last();
    const histText = await histModal.innerText();
    c.check('历史记录列出刚发送的请求', histText.includes('200') && histText.includes('POST') && histText.includes('/echo'), histText.replace(/\n/g, ' | ').slice(0, 160));
    await shot(page, 'http-t04-history');
    // 点击历史项回填
    await histModal.getByText('http://127.0.0.1:18080/echo').first().click();
    await page.waitForTimeout(700);
    const histStillOpen = await page.locator('.modal-bg:visible').count();
    c.check('点击历史项关闭弹窗并回填', histStillOpen === 0 && (await pathIn.inputValue()).includes('/echo'), `openModals=${histStillOpen}`);

    // 10. GET 404 请求（历史回填后主机为空，重新填写主机）
    await hostIn.fill('http://127.0.0.1:18080');
    await baseIn.fill('/');
    await methodSel.selectOption({ label: 'GET' });
    await pathIn.fill('/status/404');
    await clearToasts(page);
    await pg().locator('button', { hasText: /^发送$/ }).click();
    await page.waitForTimeout(1500);
    main = await mainText();
    c.check('GET /status/404 显示 404 响应', main.includes('404'), main.slice(main.indexOf('响应'), main.indexOf('响应') + 220).replace(/\n/g, ' '));
    await shot(page, 'http-t05-404');

    // 11. 清空历史
    await pg().locator('button', { hasText: /^历史$/ }).click();
    await page.waitForTimeout(500);
    const hm2 = page.locator('.modal-bg:visible .modal').last();
    await hm2.locator('button', { hasText: '清空' }).click();
    await page.waitForTimeout(800);
    const bodyTxt = await page.locator('body').innerText();
    c.check('清空请求历史', dialogs.length > 0 || /暂无历史|还没有/.test(bodyTxt) || (await page.locator('.modal-bg:visible').count()) === 0, JSON.stringify(dialogs.slice(-1)));
    await page.locator('.modal-bg:visible button', { hasText: /关闭|取消/ }).first().click().catch(() => {});
    await page.waitForTimeout(300);
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'http-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-http.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
