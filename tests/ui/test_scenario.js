// 场景编排页面功能测试（新建、HTTP GET + 等待步骤、断言、保存、运行、失败判定、步骤排序/禁用、历史、导出报告/场景、导入、删除）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  const dialogs = [];
  page.on('dialog', async (d) => { dialogs.push(d.type() + ': ' + d.message()); try { await d.accept(); } catch (e) {} });
  const pg = () => page.locator('section.page:visible').first();
  const card = (title) => pg().locator('.card').filter({ hasText: title }).first();
  const waitToast = async (text, timeout = 5000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      const hit = (await toasts(page)).find((x) => x.includes(text));
      if (hit) return hit;
      await page.waitForTimeout(150);
    }
    return null;
  };
  const waitText = async (text, timeout = 10000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      if ((await pg().innerText()).includes(text)) return true;
      await page.waitForTimeout(200);
    }
    return false;
  };
  const NAME = 'UI自检场景-' + (Date.now() % 100000);

  try {
    await nav(page, '场景编排');
    // 1. 新建场景
    await pg().locator('button', { hasText: /^新建$/ }).click();
    await page.waitForTimeout(500);
    await pg().locator('input[placeholder="例如 网关健康检查"]').fill(NAME);
    await pg().locator('input[placeholder="这条场景是查什么的"]').fill('自动化测试：HTTP 回显 + 等待');

    // 2. 添加 HTTP GET 步骤
    const stepSel = pg().locator('select').nth(1);
    await stepSel.selectOption({ label: 'HTTP GET' });
    await pg().locator('button', { hasText: '添加步骤' }).click();
    await page.waitForTimeout(500);
    let step1 = pg().locator('.sc-step').nth(0);
    await step1.locator('input.sc-name').fill('回声接口');
    await step1.locator('input[placeholder^="http://10.0.0.5"]').fill('http://127.0.0.1:18080/echo?from=scenario');
    await step1.locator('select').filter({ hasText: '不判断' }).selectOption({ label: '包含' });
    await page.waitForTimeout(200);
    await step1.locator('input[placeholder="选填"]').fill('"ok": true');
    // 3. 添加 等待 步骤
    await stepSel.selectOption({ label: '等待' });
    await pg().locator('button', { hasText: '添加步骤' }).click();
    await page.waitForTimeout(500);
    let step2 = pg().locator('.sc-step').nth(1);
    const waitInput = step2.locator('input').filter({ hasNot: page.locator('.sc-name') });
    // 等待步骤的毫秒输入框（值为 500）
    await step2.locator('input.inp:not(.sc-name)').first().fill('300');
    c.check('添加 HTTP GET 与等待步骤', (await pg().locator('.sc-step').count()) === 2 && (await step1.innerText()).includes('HTTP GET'), `steps=${await pg().locator('.sc-step').count()}`);

    // 4. 保存场景
    await clearToasts(page);
    await pg().locator('button', { hasText: /^保存$/ }).click();
    await page.waitForTimeout(1200);
    const savedOpts = await pg().locator('select').first().locator('option').allInnerTexts();
    c.check('保存场景并出现在已存场景下拉', savedOpts.some((x) => x.includes(NAME)), JSON.stringify(savedOpts) + ' toasts=' + JSON.stringify(await toasts(page)));
    await shot(page, 'sc-t01-saved');

    // 5. 正常运行（通过）
    await pg().locator('button', { hasText: /^运行$/ }).click();
    const okRun = await waitText('通过 2', 12000);
    let txt = await pg().innerText();
    c.check('运行场景：2 步全部通过', okRun && txt.includes('失败 0') && txt.includes('通过'), (txt.match(/共 2 步[^\n]*/) || [''])[0]);
    c.check('结果包含步骤输出（回声 JSON 与等待耗时）', txt.includes('from=scenario') && txt.includes('等待 300ms'), (txt.match(/\{"ok": true[^\n]{0,60}/) || [''])[0]);
    await shot(page, 'sc-t02-run-pass');

    // 6. 断言失败路径（若第 1 步折叠则先展开，避免视口不同导致重复点击把步骤收起）
    if (!(await step1.locator('select').first().isVisible().catch(() => false))) {
      await step1.locator('.sc-no').click();
      await page.waitForTimeout(500);
    }
    await step1.locator('select').filter({ hasText: '包含' }).selectOption({ label: '等于' });
    await page.waitForTimeout(200);
    await step1.locator('input[placeholder="选填"]').fill('NOT_MATCH_EXPECTED');
    await clearToasts(page);
    await pg().locator('button', { hasText: /^运行$/ }).click();
    const failRun = await waitText('失败 1', 12000);
    txt = await pg().innerText();
    c.check('断言不满足时判定失败', failRun && (txt.includes('断言失败') || txt.includes('失败 1')), (txt.match(/共 2 步[^\n]*/) || [''])[0]);
    await shot(page, 'sc-t03-run-fail');
    // 恢复断言
    if (!(await step1.locator('select').first().isVisible())) { await step1.locator('.sc-no').click(); await page.waitForTimeout(400); }
    await step1.locator('select').filter({ hasText: '等于' }).selectOption({ label: '包含' });
    await page.waitForTimeout(200);
    await step1.locator('input[placeholder="选填"]').fill('"ok": true');

    // 7. 步骤排序（上移/下移）
    step2 = pg().locator('.sc-step').nth(1);
    await step2.locator('button').filter({ hasText: '↑' }).click();
    await page.waitForTimeout(400);
    let firstType = await pg().locator('.sc-step').nth(0).locator('input.sc-name').inputValue();
    await pg().locator('.sc-step').nth(0).locator('button').filter({ hasText: '↓' }).click();
    await page.waitForTimeout(400);
    let firstAfter = await pg().locator('.sc-step').nth(0).locator('input.sc-name').inputValue();
    c.check('步骤上移/下移重排', firstType !== firstAfter, `上移后首步=${firstType}, 下移后首步=${firstAfter}`);

    // 8. 禁用第二步后运行
    step2 = pg().locator('.sc-step').nth(1);
    await step2.locator('input[type=checkbox]').uncheck();
    await page.waitForTimeout(200);
    await pg().locator('button', { hasText: /^运行$/ }).click();
    const oneStep = await waitText('通过 1', 10000);
    txt = await pg().innerText();
    c.check('禁用步骤后只运行启用步骤', oneStep && txt.includes('失败 0'), (txt.match(/共 \d+ 步[^\n]*/) || [''])[0]);
    step2 = pg().locator('.sc-step').nth(1);
    await step2.locator('input[type=checkbox]').check();
    await page.waitForTimeout(200);

    // 9. 历史记录
    await pg().locator('button', { hasText: '历史记录' }).click();
    await page.waitForTimeout(800);
    const histModal = page.locator('.modal-bg:visible .modal').last();
    const histTxt = await histModal.innerText();
    c.check('历史记录弹窗列出运行记录', /通过|失败/.test(histTxt) && histTxt.includes(NAME), histTxt.replace(/\n/g, ' | ').slice(0, 140));
    await shot(page, 'sc-t04-history');
    await histModal.locator('button', { hasText: /关闭|取消/ }).first().click().catch(() => {});
    await page.waitForTimeout(300);

    // 10. 导出报告 Markdown / 导出场景 JSON
    const menuBtn = pg().locator('button', { hasText: '···' }).first();
    await menuBtn.click();
    await page.waitForTimeout(400);
    let dlP = page.waitForEvent('download', { timeout: 6000 }).catch(() => null);
    await page.locator('.more-menu:visible button.more-item').filter({ hasText: '导出报告' }).click();
    let dl = await dlP;
    c.check('导出场景报告 Markdown', !!dl && /\.md$/i.test(dl.suggestedFilename()), dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) {
      const rp = path.join(__dirname, 'shots', 'scenario-report.md');
      await safeSave(dl, rp);
      let rc = fs.existsSync(rp) ? fs.readFileSync(rp, 'utf8') : '';
      // WebView2 桌面窗口：下载直接落到系统「下载」目录（Playwright saveAs 读不到流），改从 Downloads 取对应报告
      if (!rc.includes(NAME) && process.env.UTW_CDP) {
        try {
          const dlDir = path.join(process.env.USERPROFILE || '', 'Downloads');
          const cands = fs.readdirSync(dlDir).filter((f) => /^scenario-.*\.md$/i.test(f))
            .map((f) => path.join(dlDir, f)).sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs);
          for (const f of cands.slice(0, 5)) {
            const c2 = fs.readFileSync(f, 'utf8');
            if (c2.includes(NAME)) { rc = c2; break; }
          }
        } catch (e) {}
      }
      c.check('报告内容包含场景名称与步骤', rc.includes(NAME) && rc.includes('回声接口'), rc.slice(0, 100).replace(/\n/g, ' '));
    }
    await menuBtn.click();
    await page.waitForTimeout(400);
    dlP = page.waitForEvent('download', { timeout: 6000 }).catch(() => null);
    await page.locator('.more-menu:visible button.more-item').filter({ hasText: '导出场景' }).click();
    dl = await dlP;
    let exportedPath = '';
    c.check('导出场景 JSON', !!dl && /\.json$/i.test(dl.suggestedFilename()), dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) {
      exportedPath = path.join(__dirname, 'shots', 'scenario-export.json');
      await safeSave(dl, exportedPath);
      const sc = JSON.parse(fs.readFileSync(exportedPath, 'utf8'));
      c.check('导出场景内容为 utweb-scenario 且步骤完整', sc.kind === 'utweb-scenario' && Array.isArray(sc.steps) && sc.steps.length === 2, `kind=${sc.kind} steps=${sc.steps && sc.steps.length}`);
    }

    // 11. 导入场景（选填）
    if (exportedPath) {
      await menuBtn.click();
      await page.waitForTimeout(400);
      const fcP = page.waitForEvent('filechooser', { timeout: 5000 }).catch(() => null);
      await page.locator('.more-menu:visible button.more-item').filter({ hasText: '导入场景' }).click();
      const fc = await fcP;
      if (fc) {
        await fc.setFiles(exportedPath);
        await page.waitForTimeout(1200);
        const importToast = (await toasts(page)).join(' | ');
        const nm = await pg().locator('input[placeholder="例如 网关健康检查"]').inputValue();
        c.check('导入场景 JSON 成功', nm.includes(NAME) || /导入/.test(importToast), `name=${nm} toasts=${importToast}`);
      } else {
        c.check('导入场景 JSON 成功', false, '未触发文件选择器');
      }
    }

    // 12. 删除场景
    await menuBtn.click();
    await page.waitForTimeout(400);
    await clearToasts(page);
    await page.locator('.more-menu:visible button.more-item').filter({ hasText: '删除这条场景' }).click();
    await page.waitForTimeout(1200);
    const savedOpts2 = await pg().locator('select').first().locator('option').allInnerTexts();
    c.check('删除场景并给出提示', !savedOpts2.some((x) => x.includes(NAME)), `opts=${JSON.stringify(savedOpts2)} dialogs=${JSON.stringify(dialogs.slice(-1))} toasts=${JSON.stringify(await toasts(page))}`);
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'sc-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-scenario.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
