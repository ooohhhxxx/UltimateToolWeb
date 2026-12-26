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

    // 9.5 批量 / 循环运行面板（v1.1.21，DOM 注入）
    const batchBtn = pg().locator('#utw-sc-batch-btn');
    c.check('场景页注入「批量 / 循环」按钮', await batchBtn.isVisible().catch(() => false), '');
    await batchBtn.click();
    await page.waitForTimeout(500);
    const scPanel = pg().locator('#utw-sc-panel');
    c.check('批量/循环面板展开', await scPanel.isVisible().catch(() => false), '');
    const panelText = async (needle, timeout = 15000) => {
      const t0 = Date.now();
      let s = '';
      while (Date.now() - t0 < timeout) {
        s = await pg().locator('#utw-sc-status').innerText().catch(() => '');
        if (s.includes(needle)) return s;
        await page.waitForTimeout(200);
      }
      return s;
    };
    // 非法变量集
    await pg().locator('#utw-sc-dataset').fill('badline');
    await pg().locator('#utw-sc-run').click();
    await page.waitForTimeout(500);
    let scStat = await pg().locator('#utw-sc-status').innerText();
    c.check('变量集格式错误给出提示', scStat.includes('变量集有误') && scStat.includes('第 1 行'), scStat);
    // 批量 2 组 × 循环 2 轮 = 4 次执行
    await pg().locator('#utw-sc-mode-batch').check();
    await pg().locator('#utw-sc-dataset').fill('ms=10\nms=20');
    await pg().locator('#utw-sc-times').fill('2');
    await pg().locator('#utw-sc-interval').fill('0');
    await pg().locator('#utw-sc-stoponfail').check();
    await clearToasts(page);
    await pg().locator('#utw-sc-run').click();
    scStat = await panelText('已结束', 20000);
    const scRows = await pg().locator('#utw-sc-results tbody tr').count().catch(() => 0);
    const scResTxt = (await pg().locator('#utw-sc-results').innerText().catch(() => '')).replace(/\n/g, ' ');
    c.check('批量×循环：2 组 × 2 轮共 4 次且全部通过', scStat.includes('通过') && scStat.includes('执行 4 次') && scStat.includes('失败 0') && scRows === 4, `stat=${scStat} rows=${scRows}`);
    c.check('执行汇总表含轮次/数据组列', scResTxt.includes('数据组') && scResTxt.includes('通过') && /1\s+1\s+1/.test(scResTxt) && /2\s+2/.test(scResTxt.replace(/\s+/g, ' ')), scResTxt.slice(0, 160));
    // 保存变量集到场景
    await pg().locator('#utw-sc-savedataset').click();
    scStat = await panelText('变量集已保存');
    const curId = await pg().locator('.sc-bar-bd select').first().inputValue();
    const apiOne = await page.evaluate((id) => fetch('/api/scenario/' + id).then((r) => r.json()), curId);
    const dsList = apiOne.dataset || [];
    c.check('保存变量集到场景（dataset 落库）', dsList.length === 2 && dsList[0].ms === '10' && dsList[1].ms === '20' && scStat.includes('2 组'), `dataset=${JSON.stringify(dsList)} stat=${scStat}`);
    // 切换场景后自动回填数据集
    await pg().locator('.sc-bar-bd select').first().selectOption('');
    await page.waitForTimeout(500);
    await pg().locator('.sc-bar-bd select').first().selectOption(curId);
    await page.waitForTimeout(1000);
    const dsVal = (await pg().locator('#utw-sc-dataset').inputValue()).replace(/\r/g, '');
    c.check('切换场景自动回填已存变量集', dsVal === 'ms=10\nms=20', JSON.stringify(dsVal));
    // 持续运行（0 轮 = 一直跑）并点面板「停止」
    await pg().locator('#utw-sc-mode-single').check();
    await pg().locator('#utw-sc-times').fill('0');
    await pg().locator('#utw-sc-interval').fill('100');
    await pg().locator('#utw-sc-run').click();
    const runTxt = await panelText('运行中');
    c.check('持续循环运行中显示轮次状态', runTxt.includes('运行中：第') && runTxt.includes('∞'), runTxt);
    const origRunBtn = pg().locator('.sc-bar-bd button').filter({ hasText: /^运行$/ });
    c.check('面板运行期间原「运行」按钮被禁用', await origRunBtn.isDisabled(), '');
    await page.waitForTimeout(400);
    const tStop0 = Date.now();
    await pg().locator('#utw-sc-stop').click();
    const stopTxt = await panelText('已停止', 6000);
    c.check('面板停止按钮可停止持续循环', stopTxt.includes('已结束：已停止') && Date.now() - tStop0 < 4000, stopTxt);
    c.check('面板停止后原「运行」按钮恢复可用', await origRunBtn.isEnabled(), '');
    // 恢复面板默认状态便于后续步骤
    await pg().locator('#utw-sc-mode-single').check();
    await pg().locator('#utw-sc-times').fill('1');
    await pg().locator('#utw-sc-interval').fill('0');
    // 未保存修改提示 + 保存并运行（v1.1.22）
    const dirtyBadge = pg().locator('#utw-sc-dirty');
    c.check('加载场景后未保存提示默认隐藏', !(await dirtyBadge.isVisible().catch(() => false)), '');
    const st2b = pg().locator('.sc-step').nth(1);
    if (!(await st2b.locator('input.inp:not(.sc-name)').first().isVisible().catch(() => false))) {
      await st2b.locator('.sc-no').click();
      await page.waitForTimeout(400);
    }
    await st2b.locator('input.inp:not(.sc-name)').first().fill('120');
    await page.waitForTimeout(300);
    c.check('编辑步骤后出现未保存修改提示', await dirtyBadge.isVisible().catch(() => false), '');
    await clearToasts(page);
    await pg().locator('#utw-sc-saverun').click();
    const srTxt = await panelText('已结束：通过', 20000);
    const srSaved = await page.evaluate((id) => fetch('/api/scenario/' + id).then((r) => r.json()), curId);
    const waitMs = srSaved.steps && srSaved.steps[1] && srSaved.steps[1].params && srSaved.steps[1].params.ms;
    c.check('「保存并运行」先保存修改再运行并通过', String(waitMs) === '120' && srTxt.includes('已结束：通过') && srTxt.includes('执行 1 次'), `waitMs=${waitMs} stat=${srTxt}`);
    c.check('保存后未保存修改提示消失', !(await dirtyBadge.isVisible().catch(() => false)), '');
    await shot(page, 'sc-t05-panel');
    // 切场景回填变量集时原页面的运行结果被重置（c.value=null），这里用原「运行」重新产出结果供导出报告使用
    await pg().locator('button', { hasText: /^运行$/ }).click();
    const reRunOk = await waitText('通过 2', 12000);
    c.check('面板运行后原页面「运行」仍正常', reRunOk, (await pg().innerText()).slice(0, 80).replace(/\n/g, ' '));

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
    const expRespP = page.waitForResponse((r) => /\/api\/scenario\/[^/]+\/export$/.test(r.url()) && r.request().method() === 'GET', { timeout: 6000 }).catch(() => null);
    dlP = page.waitForEvent('download', { timeout: 6000 }).catch(() => null);
    await page.locator('.more-menu:visible button.more-item').filter({ hasText: '导出场景' }).click();
    const expResp = await expRespP;
    const expToasts = (await toasts(page)).join(' | ');
    dl = await dlP;
    let exportedPath = '';
    c.check('导出场景走后端脱敏接口', !!expResp && expResp.status() === 200, expResp ? 'HTTP ' + expResp.status() : '未捕获导出请求');
    c.check('导出场景 JSON', !!dl && /\.json$/i.test(dl.suggestedFilename()), dl ? dl.suggestedFilename() : '无下载事件');
    if (dl) {
      exportedPath = path.join(__dirname, 'shots', 'scenario-export.json');
      await safeSave(dl, exportedPath);
      let rawExp = fs.readFileSync(exportedPath, 'utf8');
      // WebView2 真实窗口：下载落到系统「下载」目录，从那里按文件名取最新一份
      if (!rawExp.includes('utweb-scenario') && process.env.UTW_CDP) {
        try {
          const dlDir = path.join(process.env.USERPROFILE || '', 'Downloads');
          const cands = fs.readdirSync(dlDir).filter((f) => /\.json$/i.test(f) && /scenario|自检/i.test(f))
            .map((f) => path.join(dlDir, f)).sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs);
          for (const f of cands.slice(0, 5)) {
            const c2 = fs.readFileSync(f, 'utf8');
            if (c2.includes('utweb-scenario')) { rawExp = c2; fs.writeFileSync(exportedPath, c2); break; }
          }
        } catch (e) {}
      }
      const sc = JSON.parse(rawExp);
      c.check('导出场景内容为 utweb-scenario 且步骤完整', sc.kind === 'utweb-scenario' && Array.isArray(sc.steps) && sc.steps.length === 2, `kind=${sc.kind} steps=${sc.steps && sc.steps.length}`);
      c.check('导出包带后端 schema/secrets_removed 标记', sc.schema === 'utw.scenario/1' && sc.secrets_removed === false, `schema=${sc.schema} secrets_removed=${sc.secrets_removed}`);
      c.check('导出 toast 标注脱敏与清空项数', /已导出/.test(expToasts) && /脱敏/.test(expToasts) && /敏感字段已脱敏 0 项/.test(expToasts), expToasts);
    }

    // 11. 导入场景（选填）
    if (exportedPath) {
      await menuBtn.click();
      await page.waitForTimeout(400);
      await clearToasts(page);
      const impRespP = page.waitForResponse((r) => /\/api\/scenario\/import$/.test(r.url()) && r.request().method() === 'POST', { timeout: 6000 }).catch(() => null);
      const fcP = page.waitForEvent('filechooser', { timeout: 5000 }).catch(() => null);
      await page.locator('.more-menu:visible button.more-item').filter({ hasText: '导入场景' }).click();
      const fc = await fcP;
      if (fc) {
        await fc.setFiles(exportedPath);
        const impResp = await impRespP;
        await page.waitForTimeout(1500);
        const impJson = impResp ? await impResp.json().catch(() => ({})) : {};
        const importToast = (await toasts(page)).join(' | ');
        const nm = await pg().locator('input[placeholder="例如 网关健康检查"]').inputValue();
        const optsNow = await pg().locator('.sc-bar-bd select').first().locator('option').allInnerTexts();
        c.check('导入场景走后端入库接口（同名自动改名）', !!impResp && impResp.status() === 200 && impJson.created === 1 && (impJson.items || [])[0] && String((impJson.items || [])[0].name).includes(NAME + '（导入）'), `status=${impResp && impResp.status()} body=${JSON.stringify(impJson).slice(0, 140)}`);
        c.check('导入后刷新列表并载入编辑器', nm.includes(NAME + '（导入）') && optsNow.some((x) => x.includes(NAME + '（导入）')) && /已导入场景库/.test(importToast), `name=${nm} opts=${JSON.stringify(optsNow)} toasts=${importToast}`);
      } else {
        c.check('导入场景走后端入库接口（同名自动改名）', false, '未触发文件选择器');
      }
    }

    // 12. 删除场景
    await menuBtn.click();
    await page.waitForTimeout(400);
    await clearToasts(page);
    await page.locator('.more-menu:visible button.more-item').filter({ hasText: '删除这条场景' }).click();
    await page.waitForTimeout(1200);
    const savedOpts2 = await pg().locator('select').first().locator('option').allInnerTexts();
    // v1.1.21 起导入走后端入库（同名自动改名为「（导入）」）：这里删除的是导入副本，原场景应保留
    c.check('删除场景并给出提示', !savedOpts2.some((x) => x.includes(NAME + '（导入）')) && savedOpts2.some((x) => x.includes(NAME)), `opts=${JSON.stringify(savedOpts2)} dialogs=${JSON.stringify(dialogs.slice(-1))} toasts=${JSON.stringify(await toasts(page))}`);

    // 13. 未保存场景导出：必须先确认并明确提示「不脱敏」（v1.1.22 安全收紧）
    await pg().locator('button', { hasText: /^新建$/ }).click();
    await page.waitForTimeout(400);
    await pg().locator('select').nth(1).selectOption({ label: '等待' });
    await pg().locator('button', { hasText: '添加步骤' }).click();
    await page.waitForTimeout(500);
    dialogs.length = 0;
    await clearToasts(page);
    const menuBtn2 = pg().locator('button', { hasText: '···' }).first();
    await menuBtn2.click();
    await page.waitForTimeout(400);
    const dlP2 = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await page.locator('.more-menu:visible button.more-item').filter({ hasText: '导出场景' }).click();
    await page.waitForTimeout(1200);
    const dlgTxt = dialogs.join(' | ');
    c.check('未保存场景导出弹出「不脱敏」确认', dlgTxt.includes('尚未保存') && dlgTxt.includes('不会清除'), dlgTxt);
    c.check('确认后本地导出 toast 标明未脱敏', (await toasts(page)).some((t) => t.includes('本地导出') && t.includes('未脱敏')), (await toasts(page)).join(' | '));
    await dlP2;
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
