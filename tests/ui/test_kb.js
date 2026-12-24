// 诊断知识库页面功能测试（搜索、协议筛选、内置条目查看/另存、新建/编辑/删除自定义条目、导出）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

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
  const totalCount = async () => {
    const t = await page.locator('.main').innerText();
    const m = t.match(/共\s*(\d+)\s*条|(\d+)\s*条知识/);
    if (m) return Number(m[1] || m[2]);
    const m2 = t.match(/(\d+)\s*条/);
    return m2 ? Number(m2[1]) : -1;
  };
  const search = async (kw) => {
    const inp = pg().locator('input[placeholder^="搜现象"]').first();
    await inp.fill(kw);
    await pg().locator('button', { hasText: /^搜索$/ }).click();
    await page.waitForTimeout(600);
  };
  const CUSTOM_TITLE = 'UI测试条目';

  try {
    await nav(page, '诊断知识库');
    await page.waitForTimeout(600);
    const initCount = await totalCount();
    c.check('知识库加载内置条目', initCount >= 13, 'count=' + initCount);
    await shot(page, 'kb-t01-list');

    // 1. 搜索关键词
    await search('超时');
    let main = await page.locator('.main').innerText();
    const foundSearch = main.includes('超时');
    await shot(page, 'kb-t02-search');
    c.check('搜索关键词“超时”有结果', foundSearch, main.slice(0, 220).replace(/\n/g, ' '));
    await search('');
    await page.waitForTimeout(300);
    c.check('清空搜索恢复全部条目', (await totalCount()) === initCount, `count=${await totalCount()} init=${initCount}`);

    // 2. 协议筛选 Modbus
    const filterSel = pg().locator('select').first();
    await filterSel.selectOption({ label: 'Modbus' });
    await page.waitForTimeout(600);
    const listTxt = await page.locator('.main').innerText();
    c.check('按协议筛选 Modbus', listTxt.includes('Modbus') && !listTxt.includes('SSH 认证失败'), listTxt.slice(0, 160).replace(/\n/g, ' '));
    await filterSel.selectOption({ label: '全部协议' });
    await page.waitForTimeout(500);

    // 3. 查看内置条目详情
    await pg().getByText('SSH 认证失败（Authentication failed）', { exact: false }).first().click();
    await page.waitForTimeout(500);
    let body = await pg().innerText();
    c.check('点击内置条目显示详情', body.includes('TCP 能连上') && body.includes('内置'), body.slice(0, 80).replace(/\n/g, ' '));
    c.check('内置条目未编辑时删除按钮禁用', await pg().locator('button', { hasText: /^删除$/ }).isDisabled(), '');

    // 4. 内置条目编辑另存为自定义
    await clearToasts(page);
    await pg().locator('button', { hasText: /^编辑$/ }).click();
    await page.waitForTimeout(500);
    const editorTitle = pg().locator('input[placeholder="一句话说清现象"]').first();
    const preTitle = await editorTitle.inputValue();
    c.check('点击编辑打开预填表单', preTitle.includes('SSH 认证失败'), preTitle);
    const beforeCopyCount = await totalCount();
    await pg().locator('button', { hasText: /^保存$/ }).click();
    await page.waitForTimeout(1000);
    const copyToast = await waitToast('另存', 3000) || (await toasts(page)).join(' | ');
    const afterCopyCount = await totalCount();
    c.check('内置条目保存时另存为新条目', afterCopyCount === beforeCopyCount + 1 && /另存|内置|已保存/.test(copyToast), `count ${beforeCopyCount}->${afterCopyCount}; toast=${copyToast}`);
    await shot(page, 'kb-t03-builtin-copy');
    // 尝试删除刚才生成的副本：列表中找非内置且标题相同的条目，取消编辑后操作
    await pg().locator('button', { hasText: '取消' }).click().catch(() => {});
    await page.waitForTimeout(400);

    // 5. 新建自定义条目
    await pg().locator('button', { hasText: '新建条目' }).click();
    await page.waitForTimeout(500);
    const beforeNew = await totalCount();
    await pg().locator('input[placeholder="一句话说清现象"]').fill(CUSTOM_TITLE);
    await pg().locator('select').filter({ hasText: 'S7' }).last().selectOption({ label: 'HTTP' });
    await pg().locator('input[placeholder^="看到什么"]').fill('接口返回 502 Bad Gateway');
    await pg().locator('textarea').nth(0).fill('后端服务未启动或网关超时');
    await pg().locator('textarea').nth(1).fill('检查上游服务状态与网关配置');
    await pg().locator('input[placeholder^="用逗号分隔"]').fill('uitest,502,网关');
    await clearToasts(page);
    await pg().locator('button', { hasText: /^保存$/ }).click();
    await page.waitForTimeout(1000);
    const saveT = await waitToast('已保存', 3000) || (await toasts(page)).join(' | ');
    const afterNew = await totalCount();
    c.check('新建自定义条目保存成功', afterNew === beforeNew + 1 && (await page.locator('.main').innerText()).includes(CUSTOM_TITLE), `count ${beforeNew}->${afterNew}; toast=${saveT}`);
    await shot(page, 'kb-t04-custom-saved');

    // 6. 搜索新建条目
    await search('502');
    main = await page.locator('.main').innerText();
    c.check('搜索 502 能找到新建条目', main.includes(CUSTOM_TITLE), main.slice(0, 180).replace(/\n/g, ' '));
    await shot(page, 'kb-t05-search-custom');
    await search('');
    await page.waitForTimeout(300);

    // 7. 编辑自定义条目
    await pg().getByText(CUSTOM_TITLE, { exact: true }).first().click();
    await page.waitForTimeout(400);
    await pg().locator('button', { hasText: /^编辑$/ }).click();
    await page.waitForTimeout(400);
    const titleBox = pg().locator('input[placeholder="一句话说清现象"]').first();
    c.check('编辑自定义条目表单预填', (await titleBox.inputValue()) === CUSTOM_TITLE, await titleBox.inputValue());
    await titleBox.fill(CUSTOM_TITLE + '-已修改');
    await pg().locator('input[placeholder^="用逗号分隔"]').fill('uitest,502,网关,edited');
    await clearToasts(page);
    await pg().locator('button', { hasText: /^保存$/ }).click();
    await page.waitForTimeout(900);
    const editT = await waitToast('已保存', 3000) || (await toasts(page)).join(' | ');
    c.check('编辑自定义条目保存成功', (await page.locator('.main').innerText()).includes(CUSTOM_TITLE + '-已修改'), editT);

    // 8. 导出知识库
    const dlP = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await pg().locator('button', { hasText: /^导出$/ }).click();
    const dl = await dlP;
    c.check('导出知识库 JSON', !!dl, dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) {
      const p = path.join(__dirname, 'shots', 'kb-export.json');
      await safeSave(dl, p);
      const raw = fs.readFileSync(p, 'utf8');
      c.check('导出内容包含自定义条目', raw.includes(CUSTOM_TITLE + '-已修改'), raw.slice(0, 80));
    }

    // 9. 删除自定义条目
    await page.waitForTimeout(300);
    const selected = await pg().locator('button', { hasText: /^删除$/ }).isEnabled();
    if (!selected) { await pg().getByText(CUSTOM_TITLE + '-已修改', { exact: true }).first().click(); await page.waitForTimeout(300); }
    const beforeDel = await totalCount();
    await clearToasts(page);
    await pg().locator('button', { hasText: /^删除$/ }).click();
    await page.waitForTimeout(1000);
    const delT = await waitToast('已删除', 3000) || (await toasts(page)).join(' | ');
    const afterDel = await totalCount();
    c.check('删除自定义条目', afterDel === beforeDel - 1 && !(await page.locator('.main').innerText()).includes(CUSTOM_TITLE + '-已修改'), `count ${beforeDel}->${afterDel}; toast=${delT}; dialogs=${JSON.stringify(dialogs.slice(-1))}`);
    await shot(page, 'kb-t06-deleted');
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'kb-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-kb.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
