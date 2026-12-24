const { chromium } = require('playwright-core');
const fs = require('fs');
const path = require('path');

const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const SHOTS = path.join(__dirname, 'shots');
fs.mkdirSync(SHOTS, { recursive: true });

async function open(base) {
  let browser;
  let page;
  const cdp = process.env.UTW_CDP;
  const errors = [];
  if (cdp) {
    // 连接到真实可见窗口（Edge --app 或桌面壳 WebView2 + --remote-debugging-port）
    browser = await chromium.connectOverCDP(cdp);
    const ctx = browser.contexts()[0];
    page = ctx.pages().find((p) => p.url().startsWith('http://127.0.0.1')) || ctx.pages()[0];
    const realClose = browser.close.bind(browser);
    browser.close = async () => { await realClose().catch(() => {}); };
  } else {
    browser = await chromium.launch({ executablePath: EDGE, headless: true, args: ['--no-proxy-server', '--disable-gpu'] });
    page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  }
  page.on('pageerror', (e) => errors.push(e.message));
  // 必须在页面加载前注入：屏蔽 showSaveFilePicker，强制前端走 <a download> / blob 下载（否则 WebView2 弹原生保存框）
  await page.addInitScript(() => {
    try { Object.defineProperty(window, 'showSaveFilePicker', { value: undefined, configurable: true }); } catch (e) {}
  });
  if (cdp) {
    await page.goto(base, { waitUntil: 'load', timeout: 20000 }).catch(() => {});
    // 虚拟桌面中的窗口可能没有前台焦点：强制页面聚焦（否则双击/prompt 等交互可能被忽略）
    try {
      await page.bringToFront();
      const sess = await page.context().newCDPSession(page);
      await sess.send('Emulation.setFocusEmulationEnabled', { enabled: true });
      await sess.detach().catch(() => {});
    } catch (e) {}
  } else {
    await page.goto(base, { waitUntil: 'networkidle' });
  }
  await page.waitForTimeout(600);
  await page.evaluate(() => {
    window.__toasts = [];
    const obs = new MutationObserver(() => {
      document.querySelectorAll('.toast-wrap > *').forEach((el) => {
        const t = el.innerText.trim();
        if (t && !window.__toasts.includes(t)) window.__toasts.push(t);
      });
    });
    obs.observe(document.body, { childList: true, subtree: true, characterData: true });
  });
  return { browser, page, errors };
}

async function nav(page, text) {
  await page.locator('aside.nav button.nav-item', { hasText: text }).first().click();
  await page.waitForTimeout(500);
}

async function toasts(page) {
  return page.evaluate(() => window.__toasts.slice());
}

async function clearToasts(page) {
  await page.evaluate(() => { window.__toasts = []; });
}

async function shot(page, name) {
  await page.screenshot({ path: path.join(SHOTS, name + '.png'), fullPage: true });
}

async function activePage(page) {
  return page.locator('section.page:visible').first();
}

// 保存下载文件：浏览器模式用 Playwright saveAs；WebView2 桌面窗口下载直接落到系统「下载」目录
// （Playwright saveAs 在 WebView2 上会挂起），改为从 Downloads 按建议文件名取回。
async function safeSave(dl, dest) {
  if (!dl) return false;
  const name = dl.suggestedFilename ? dl.suggestedFilename() : '';
  const t0 = Date.now() - 1000;
  const isFresh = (p) => {
    try { return fs.existsSync(p) && fs.statSync(p).size > 0 && fs.statSync(p).mtimeMs >= t0; } catch (e) { return false; }
  };
  try {
    await Promise.race([
      dl.saveAs(dest).then(() => true).catch(() => false),
      new Promise((r) => setTimeout(() => r(false), 2500)),
    ]);
    if (isFresh(dest)) return true;
  } catch (e) {}
  try {
    const dlDir = path.join(process.env.USERPROFILE || '', 'Downloads');
    if (!name || !fs.existsSync(dlDir)) return false;
    const stem = name.replace(/\.[^.]+$/, '');
    const cands = fs.readdirSync(dlDir)
      .filter((f) => (f === name || f.includes(stem)) && !f.endsWith('.tmp'))
      .map((f) => path.join(dlDir, f)).filter(isFresh)
      .sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs);
    if (cands.length) { fs.copyFileSync(cands[0], dest); return fs.statSync(dest).size > 0; }
  } catch (e) {}
  return false;
}

function makeCheck() {
  const results = [];
  return {
    results,
    check(name, ok, detail = '') {
      results.push({ name, ok: !!ok, detail: String(detail).slice(0, 300) });
      console.log(`${ok ? 'PASS' : 'FAIL'} | ${name}${detail ? ' | ' + String(detail).slice(0, 200) : ''}`);
    },
    summary() {
      const failed = results.filter((r) => !r.ok);
      console.log(`SUMMARY: ${results.length - failed.length}/${results.length} passed`);
      if (failed.length) console.log('FAILED:', failed.map((f) => f.name + ' :: ' + f.detail).join(' || '));
      return failed.length === 0;
    },
  };
}

module.exports = { open, nav, toasts, clearToasts, shot, activePage, makeCheck, safeSave, SHOTS };
