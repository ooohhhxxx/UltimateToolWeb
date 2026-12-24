// 验证：设置→快捷键「选中即复制」开关存在、可持久化，并真实控制终端选中自动复制
const { chromium } = require('playwright-core');
const BASE = process.argv[2];
(async () => {
  const results = [];
  const check = (name, ok, detail) => { results.push({ name, ok: !!ok, detail: detail || '' }); console.log(`${ok ? 'PASS' : 'FAIL'} | ${name} | ${detail || ''}`); };
  const browser = await chromium.launch({ executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless: true, args: ['--no-proxy-server', '--disable-gpu'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  await page.addInitScript(() => {
    window.__copied = [];
    try {
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: {
          writeText: async (t) => { window.__copied.push(String(t)); },
          readText: async () => '',
        },
      });
    } catch (e) {}
  });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const nav = async (name) => {
    await page.locator('aside.nav button.nav-item', { hasText: name }).first().click();
    await page.waitForTimeout(700);
  };
  const swInfo = async () => page.evaluate(() => {
    const cards = [...document.querySelectorAll('.card')];
    const card = cards.find((c) => (c.querySelector('.card-hd') || {}).textContent && c.querySelector('.card-hd').textContent.trim() === '快捷键');
    if (!card) return null;
    const row = [...card.querySelectorAll('.set-row')].find((r) => { const b = r.querySelector('b'); return b && b.textContent.trim() === '选中即复制'; });
    if (!row) return null;
    const btn = row.querySelector('button.sw[data-utw-autocopy]');
    return {
      hasBtn: !!btn,
      on: btn ? btn.classList.contains('on') : null,
      title: btn ? btn.title : '',
      ls: localStorage.getItem('utweb.term.autoCopy'),
      txt: row.innerText.replace(/\n/g, ' | '),
    };
  });
  try {
    await page.goto(BASE, { waitUntil: 'networkidle' });
    await page.waitForTimeout(700);

    // 1. 设置页快捷键卡片出现开关，默认开启
    await nav('设置');
    let info = await swInfo();
    check('设置→快捷键卡片出现“选中即复制”开关', info && info.hasBtn, JSON.stringify(info));
    check('默认处于开启状态（与终端原有行为一致）', info && info.on === true && /已开启/.test(info.title), JSON.stringify(info));

    // 2. 点击关闭 → localStorage=0；刷新后仍保持关闭
    await page.locator('button.sw[data-utw-autocopy]').click();
    await page.waitForTimeout(250);
    info = await swInfo();
    check('点击关闭后开关离开发开态并写入 localStorage=0', info && info.on === false && info.ls === '0' && /Ctrl\+C|右键/.test(info.title), JSON.stringify(info));
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForTimeout(700);
    await nav('设置');
    info = await swInfo();
    check('刷新页面后关闭状态保持', info && info.on === false && info.ls === '0', JSON.stringify(info));

    // 3. 开启 → localStorage=1，刷新保持
    await page.locator('button.sw[data-utw-autocopy]').click();
    await page.waitForTimeout(250);
    info = await swInfo();
    check('点击开启写入 localStorage=1', info && info.on === true && info.ls === '1', JSON.stringify(info));

    // 4. 连接 SSH 终端，关闭时选中文字不自动复制
    await nav('SSH 远程管理');
    await page.locator('button:visible', { hasText: '新建主机' }).first().click();
    const modal = page.locator('.modal-bg:visible .modal').last();
    await modal.locator('input[placeholder="IP 或域名"]').fill('127.0.0.1');
    await modal.locator('input[placeholder="22"]').fill('2222');
    await modal.locator('input[placeholder="root"]').fill('test');
    await modal.locator('input[type=password]').fill('test123');
    await modal.locator('button', { hasText: '连接' }).last().click();
    await page.waitForTimeout(2600);
    await page.locator('.xterm').click();
    await page.keyboard.type('echo select-copy-test');
    await page.keyboard.press('Enter');
    await page.waitForTimeout(700);
    let termTxt = await page.locator('.xterm-rows').innerText();
    check('终端已连接并有输出', termTxt.includes('select-copy-test'), termTxt.slice(-80).replace(/\n/g, ' | '));

    const dragSelect = async (dx1, dx2, dy) => {
      const box = await page.locator('.xterm-screen').boundingBox();
      await page.mouse.move(box.x + dx1, box.y + dy);
      await page.mouse.down();
      await page.mouse.move(box.x + dx2, box.y + dy + 2, { steps: 12 });
      await page.mouse.up();
      await page.waitForTimeout(600);
    };

    // 关闭状态：选两行文字，不应有自动复制
    await nav('设置');
    await page.locator('button.sw[data-utw-autocopy]').click();
    await page.waitForTimeout(250);
    await nav('SSH 远程管理');
    await page.waitForTimeout(1300);
    await page.evaluate(() => { window.__copied = []; });
    await dragSelect(20, 260, 8);
    let copiedOff = await page.evaluate(() => window.__copied.slice());
    check('关闭开关后终端选中文字不会自动复制', copiedOff.length === 0, JSON.stringify(copiedOff).slice(0, 120));

    // 开启状态：选中另一行文字应自动复制
    await nav('设置');
    await page.locator('button.sw[data-utw-autocopy]').click();
    await page.waitForTimeout(250);
    await nav('SSH 远程管理');
    await page.waitForTimeout(1300);
    await page.evaluate(() => { window.__copied = []; });
    await dragSelect(60, 330, 26);
    let copiedOn = await page.evaluate(() => window.__copied.slice());
    check('开启开关后终端选中文字自动写入剪贴板', copiedOn.length >= 1 && copiedOn[0].length > 0, copiedOn.map(s => s.slice(0, 60)).join(' / ').slice(0, 160));

    // 恢复默认（开启）
    await nav('设置');
    info = await swInfo();
    if (info && info.on === false) { await page.locator('button.sw[data-utw-autocopy]').click(); await page.waitForTimeout(200); }
    info = await swInfo();
    check('恢复为默认开启状态', info && info.on === true && info.ls === '1', JSON.stringify(info));
    check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 2).join(' | '));
  } catch (e) {
    check('测试脚本异常', false, e.message);
  }
  const passed = results.filter((r) => r.ok).length;
  console.log(`SUMMARY: ${passed}/${results.length} passed`);
  await browser.close();
  process.exit(passed === results.length ? 0 : 1);
})();
