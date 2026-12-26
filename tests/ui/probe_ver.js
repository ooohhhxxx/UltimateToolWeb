const { open, nav } = require('./lib');
(async () => {
  const { browser, page, errors } = await open(process.argv[2]);
  const foot = await page.locator('.nav-foot-txt').innerText().catch(() => '(none)');
  console.log('footer:', foot);
  await nav(page, '设置');
  await page.waitForTimeout(1200);
  const t = await page.locator('.main').innerText();
  const okVer = t.includes('调试工具 v1.1.20 · 桌面版') && !t.includes('调试工具 v1.1.9');
  console.log('settings has 调试工具 v1.1.20:', okVer);
  console.log('does not say v1.1.9 as current:', !t.includes('调试工具 v1.1.9'));
  await page.locator('button', { hasText: /^检查更新$/ }).last().click();
  let t2 = '';
  for (let i = 0; i < 60; i++) {
    await page.waitForTimeout(500);
    t2 = await page.locator('.main').innerText();
    if (/已是最新版本[^\n]*|发现新版本[^\n]*|检查更新失败[^\n]*/.test(t2)) break;
  }
  const m = t2.match(/已是最新版本[^\n]*|发现新版本[^\n]*|检查更新失败[^\n]*/);
  const checkText = m ? m[0].trim() : '';
  console.log('check text:', checkText || '(none)');
  // 强断言（v1.1.20）：版本号必须正确，更新检查必须得到“已是最新 v1.1.20 / 发现新版本”之一；
  // 网络失败/超时不再算通过（run_live_tests 会按退出码判失败）。
  const okUpdate = /^已是最新版本 v1\.1\.20\b/.test(checkText) || /^发现新版本 v\d/.test(checkText);
  console.log('update check ok:', okUpdate);
  console.log('errors:', JSON.stringify(errors));
  await browser.close();
  if (!okVer || !okUpdate) {
    console.log('FAIL | 版本/检查更新强断言未通过');
    process.exit(1);
  }
  console.log('PASS | 版本 v1.1.20 与在线检查通过');
})();
