// SSH 远程管理页面功能测试（连接、终端、片段、查找、保存、清屏、编码、SFTP、记录）
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts , safeSave} = require('./lib');

const SFTP_ROOT = path.join(__dirname, 'mocks', 'sftp_root');
const UP = path.join(__dirname, 'tmp-upload.txt');

(async () => {
  fs.writeFileSync(UP, 'upload by ui test\n第二行\n');
  const { browser, page, errors } = await open(process.argv[2]);
  const c = makeCheck();
  let dialogAnswer = null;
  const dialogs = [];
  page.on('dialog', async (d) => {
    dialogs.push(d.type() + ': ' + d.message());
    try {
      if (d.type() === 'prompt') await d.accept(dialogAnswer ?? d.defaultValue());
      else await d.accept();
    } catch (e) { /* ignore */ }
  });
  const pg = () => page.locator('section.page:visible').first();
  const waitToast = async (text, timeout = 6000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      const ts = await toasts(page);
      const hit = ts.find((x) => x.includes(text));
      if (hit) return hit;
      await page.waitForTimeout(150);
    }
    return null;
  };
  const ctxClick = async (file, item) => {
    await pg().locator('tr:visible, .sftp-row:visible, td:visible').filter({ hasText: file }).first().click({ button: 'right' });
    await page.waitForTimeout(400);
    const menu = page.locator('.ctx-menu:visible').last();
    await menu.locator('div').filter({ hasText: item }).first().click();
    await page.waitForTimeout(400);
  };

  try {
    await nav(page, 'SSH 远程管理');

    // 0. v1.1.23：未连接（SFTP 不可用）时远程文件面板给出 sz 提示
    await page.waitForTimeout(700);
    const hintBefore = await pg().locator('#utw-sz-hint').count().catch(() => 0);
    const hintTxtBefore = hintBefore ? await pg().locator('#utw-sz-hint').innerText().catch(() => '') : '';
    c.check('未连接/SFTP 不可用时显示 sz 下载提示', hintBefore === 1 && hintTxtBefore.includes('sz <文件>'), `count=${hintBefore} txt=${hintTxtBefore.slice(0, 60)}`);

    // 1. 新建主机连接
    await page.locator('button:visible', { hasText: '新建主机' }).first().click();
    const modal = page.locator('.modal-bg:visible .modal').last();
    await modal.locator('input[placeholder="IP 或域名"]').fill('127.0.0.1');
    await modal.locator('input[placeholder="22"]').fill('2222');
    await modal.locator('input[placeholder="root"]').fill('test');
    await modal.locator('input[type=password]').fill('test123');
    await modal.locator('button', { hasText: '连接' }).last().click();
    const tConn = await waitToast('已连接', 8000);
    c.check('SSH 新建主机并连接成功', !!tConn, tConn || JSON.stringify(await toasts(page)));
    await page.waitForTimeout(1500);
    await shot(page, 'ssh-t01-connected');

    const termText = async () => (await pg().locator('.xterm-rows').innerText().catch(() => ''));
    c.check('终端显示欢迎语', (await termText()).includes('Welcome to utw mock ssh server'), (await termText()).slice(0, 80));
    c.check('SFTP 可用后 sz 兜底提示自动移除', (await pg().locator('#utw-sz-hint').count().catch(() => 0)) === 0, 'hint=' + (await pg().locator('#utw-sz-hint').count().catch(() => 0)));
    c.check('连接记录已保存', (await pg().locator('.rec').count()) > 0, 'rec=' + (await pg().locator('.rec').count()));
    c.check('顶部状态为已连接', (await page.locator('.pill').first().innerText()).includes('已连接'), await page.locator('.pill').first().innerText());

    // 2. 终端交互输入命令
    await page.locator('.xterm').click();
    await page.keyboard.type('echo hello-from-term');
    await page.keyboard.press('Enter');
    let t1 = '';
    for (let i = 0; i < 25; i++) {
      await page.waitForTimeout(200);
      t1 = await termText();
      if (t1.includes('hello-from-term') && t1.split('hello-from-term').length >= 3) break;
    }
    c.check('终端输入命令并返回输出', t1.includes('hello-from-term') && t1.split('hello-from-term').length >= 3, t1.slice(-160));
    await shot(page, 'ssh-t02-term-echo');

    // 2b. v1.1.23：终端输入 sz 被接管为命令通道下载（不依赖 SFTP / ZMODEM）
    await page.locator('.xterm').click();
    await clearToasts(page);
    const szRespP = page.waitForResponse((r) => /\/api\/ssh\/exec-download$/.test(r.url()) && r.request().method() === 'POST', { timeout: 8000 }).catch(() => null);
    const szDlP = page.waitForEvent('download', { timeout: 8000 }).catch(() => null);
    await page.keyboard.type('sz /hello.txt');
    await page.keyboard.press('Enter');
    const szResp = await szRespP;
    const szBody = szResp ? await szResp.body().catch(() => Buffer.alloc(0)) : Buffer.alloc(0);
    c.check('sz 命令被接管并走后端 exec-download', !!szResp && szResp.status() === 200 && szBody.toString('utf8').includes('hello from utw mock ssh server'),
      szResp ? `HTTP ${szResp.status()} body=${JSON.stringify(szBody.toString('utf8'))}` : '未发出请求');
    const szToast = await waitToast('已下载 hello.txt', 8000);
    c.check('sz 下载完成提示文件名与大小', !!szToast && /字节/.test(szToast), szToast || JSON.stringify(await toasts(page)));
    const szDl = await szDlP;
    c.check('sz 触发本地文件下载', !!szDl && szDl.suggestedFilename() === 'hello.txt', szDl ? szDl.suggestedFilename() : '无下载事件');
    if (szDl) await safeSave(szDl, path.join(__dirname, 'shots', 'sz-hello.txt')).catch(() => {});
    await shot(page, 'ssh-t02b-sz');

    // 3. 快捷命令片段
    await pg().locator('button', { hasText: '片段' }).click();
    await page.waitForTimeout(400);
    const snipVisible = await page.locator('.snip-list').isVisible().catch(() => false);
    c.check('打开命令片段面板', snipVisible);
    if (snipVisible) {
      await page.locator('.snip-item', { hasText: '磁盘' }).first().click();
      await page.waitForTimeout(600);
      const t2 = await termText();
      c.check('点击片段插入命令', t2 !== t1 && t2.length > 20, t2.slice(-120));
      await page.keyboard.press('Escape');
      await page.locator('.xterm').click();
      await page.keyboard.press('Control+c');
      await page.waitForTimeout(300);
    }

    // 4. 查找
    await pg().locator('button', { hasText: '查找' }).click();
    await page.waitForTimeout(500);
    await shot(page, 'ssh-t03-find');
    const findInputs = await pg().locator('input:visible').evaluateAll((els) => els.map((e) => ({ ph: e.placeholder, cls: e.className })));
    const findInput = pg().locator('input:visible').filter({ hasNot: page.locator('[placeholder="过滤文件名"]') });
    const findPh = findInputs.map((x) => x.ph + '|' + x.cls).join(';');
    // 查找框通常是终端区顶部出现的新输入框
    const findBox = pg().locator('input[placeholder*="查找"], input[placeholder*="搜索终端"], .term-find input, .find-bar input').first();
    const hasFind = (await findBox.count()) > 0 || findInputs.some((x) => /find|search/i.test(x.cls));
    c.check('打开终端查找栏', hasFind, findPh);
    if (hasFind) {
      const box = (await findBox.count()) ? findBox : pg().locator('input:visible').last();
      await box.fill('hello-from-term');
      await page.waitForTimeout(400);
      await shot(page, 'ssh-t03b-find-text');
      await page.keyboard.press('Escape');
    }

    // 5. 保存终端日志（下载）
    const dl1Promise = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await pg().locator('button', { hasText: /^保存$/ }).first().click();
    const dl1 = await dl1Promise;
    c.check('保存终端日志触发下载', !!dl1, dl1 ? dl1.suggestedFilename() : '无下载事件');
    if (dl1) await safeSave(dl1, path.join(__dirname, 'shots', 'term-save.log'));

    // 6. 清屏
    await pg().locator('button', { hasText: '清屏' }).click();
    await page.waitForTimeout(500);
    const t3 = await termText();
    c.check('清屏后终端内容清空', !t3.includes('hello-from-term'), JSON.stringify(t3.slice(0, 60)));

    // 7. 会话编码切换
    await clearToasts(page);
    const encSel = pg().locator('.term-hd select').first();
    await encSel.selectOption({ label: 'GBK' });
    await page.waitForTimeout(600);
    const encT = await toasts(page);
    c.check('切换会话编码 GBK', encT.some((x) => x.includes('GBK')) || (await encSel.inputValue()) === 'GBK', JSON.stringify(encT));
    await encSel.selectOption({ label: 'UTF-8' });
    await page.waitForTimeout(300);

    // 8. SFTP 列表
    await page.waitForTimeout(500);
    let sftpText = await pg().innerText();
    c.check('SFTP 列出根目录文件', sftpText.includes('hello.txt') && sftpText.includes('docs'), sftpText.includes('hello.txt') ? 'ok' : 'missing');
    await shot(page, 'ssh-t04-sftp-list');

    // 9. 进入目录 / 返回上级
    await pg().locator('tr, .sftp-row, td').filter({ hasText: 'docs' }).first().dblclick().catch(async () => {
      await page.getByText('docs', { exact: true }).first().dblclick();
    });
    await page.waitForTimeout(900);
    sftpText = await pg().innerText();
    c.check('双击进入 docs 目录', sftpText.includes('readme.md'), sftpText.slice(sftpText.indexOf('远程文件'), sftpText.indexOf('远程文件') + 200));
    await pg().locator('button', { hasText: '上级' }).click();
    await page.waitForTimeout(800);
    sftpText = await pg().innerText();
    c.check('点击上级返回根目录', sftpText.includes('hello.txt'), '');

    // 10. 新建目录（prompt）
    dialogAnswer = 'uitest-dir';
    await pg().locator('button', { hasText: '新建目录' }).click();
    await page.waitForTimeout(1200);
    sftpText = await pg().innerText();
    c.check('新建目录 uitest-dir', sftpText.includes('uitest-dir') && fs.existsSync(path.join(SFTP_ROOT, 'uitest-dir')), JSON.stringify(dialogs.slice(-1)));
    await shot(page, 'ssh-t05-mkdir');

    // 11. 重命名（prompt）
    dialogAnswer = 'uitest-renamed';
    await ctxClick('uitest-dir', '重命名');
    await page.waitForTimeout(1200);
    sftpText = await pg().innerText();
    c.check('重命名目录为 uitest-renamed', sftpText.includes('uitest-renamed') && fs.existsSync(path.join(SFTP_ROOT, 'uitest-renamed')), JSON.stringify(dialogs.slice(-1)));

    // 12. 修改权限（prompt）
    dialogAnswer = '755';
    await ctxClick('uitest-renamed', '修改权限');
    await page.waitForTimeout(1200);
    const permT = await waitToast('权限已改为', 3000);
    c.check('修改目录权限为 755', !!permT, permT || JSON.stringify(dialogs.slice(-1)));

    // 13. 上传文件
    const fcPromise = page.waitForEvent('filechooser', { timeout: 4000 }).catch(() => null);
    await pg().locator('button', { hasText: /^上传$/ }).click();
    const fc = await fcPromise;
    if (fc) {
      await fc.setFiles(UP);
      const upT = await waitToast('上传完成', 8000);
      await page.waitForTimeout(800);
      sftpText = await pg().innerText();
      c.check('上传文件 tmp-upload.txt', sftpText.includes('tmp-upload.txt') && fs.existsSync(path.join(SFTP_ROOT, 'tmp-upload.txt')), upT || '无完成提示');
    } else {
      c.check('上传文件 tmp-upload.txt', false, '未触发文件选择器');
    }
    await shot(page, 'ssh-t06-uploaded');

    // 14. 查看/编辑并保存（sha256 乐观锁）
    await ctxClick('tmp-upload.txt', '查看 / 编辑');
    await page.waitForTimeout(1200);
    const editor = page.locator('.modal-bg:visible .modal').last();
    await shot(page, 'ssh-t07-editor');
    const ta = editor.locator('textarea').first();
    const before = await ta.inputValue();
    c.check('编辑器载入文件内容', before.includes('upload by ui test'), JSON.stringify(before));
    await ta.fill('edited by uitest\n第二行 modified\n');
    await editor.locator('button', { hasText: '保存' }).click();
    const saveT = await waitToast('已保存', 5000);
    c.check('编辑器保存成功', !!saveT && fs.readFileSync(path.join(SFTP_ROOT, 'tmp-upload.txt'), 'utf8').includes('edited by uitest'), saveT || fs.readFileSync(path.join(SFTP_ROOT, 'tmp-upload.txt'), 'utf8'));

    // 15. 下载文件
    await page.waitForTimeout(600);
    const dl2Promise = page.waitForEvent('download', { timeout: 6000 }).catch(() => null);
    await ctxClick('tmp-upload.txt', '下载');
    const dl2 = await dl2Promise;
    c.check('SFTP 下载文件', !!dl2, dl2 ? dl2.suggestedFilename() : '无下载事件');
    if (dl2) {
      const savePath = path.join(__dirname, 'shots', 'downloaded-tmp-upload.txt');
      await safeSave(dl2, savePath);
      c.check('下载文件内容正确', fs.existsSync(savePath) && fs.readFileSync(savePath, 'utf8').includes('edited by uitest'), fs.existsSync(savePath) ? fs.readFileSync(savePath, 'utf8').slice(0, 60) : 'no file');
    }

    // 16. 删除文件（confirm）
    const tDel = Date.now();
    await ctxClick('tmp-upload.txt', '删除');
    for (let i = 0; i < 30; i++) {
      await page.waitForTimeout(200);
      sftpText = await pg().innerText();
      if (!sftpText.includes('tmp-upload.txt') && !fs.existsSync(path.join(SFTP_ROOT, 'tmp-upload.txt'))) break;
    }
    c.check('删除文件 tmp-upload.txt', !sftpText.includes('tmp-upload.txt') && !fs.existsSync(path.join(SFTP_ROOT, 'tmp-upload.txt')), `耗时=${Date.now() - tDel}ms ` + JSON.stringify(dialogs.slice(-1)));

    // 17. 删除目录（需输入目录名确认）
    dialogAnswer = 'uitest-renamed';
    const tDelDir = Date.now();
    await ctxClick('uitest-renamed', '删除');
    for (let i = 0; i < 30; i++) {
      await page.waitForTimeout(200);
      sftpText = await pg().innerText();
      if (!sftpText.includes('uitest-renamed') && !fs.existsSync(path.join(SFTP_ROOT, 'uitest-renamed'))) break;
    }
    c.check('删除目录 uitest-renamed', !sftpText.includes('uitest-renamed') && !fs.existsSync(path.join(SFTP_ROOT, 'uitest-renamed')), `耗时=${Date.now() - tDelDir}ms ` + JSON.stringify(dialogs.slice(-1)));

    // 18. 断开连接
    await clearToasts(page);
    await page.locator('button:visible').filter({ hasText: /^断开$/ }).first().click();
    const dcT = await waitToast('已关闭会话', 5000) || (await waitToast('已断开', 2000));
    await page.waitForTimeout(800);
    c.check('断开 SSH 连接', !!dcT, dcT || JSON.stringify(await toasts(page)));

    // 19. 记录免密重连（连接选中记录）
    await pg().locator('.rec').first().click();
    await clearToasts(page);
    await pg().locator('button', { hasText: '连接选中记录' }).click();
    const recT = await waitToast('已连接', 8000);
    await page.waitForTimeout(1200);
    c.check('连接记录免密重连', !!recT, recT || JSON.stringify(await toasts(page)));

    // 20. 编辑记录弹窗
    await pg().locator('.rec').first().click();
    await pg().locator('button', { hasText: '编辑记录' }).click();
    await page.waitForTimeout(500);
    const editModal = page.locator('.modal-bg:visible .modal').last();
    const emText = await editModal.innerText();
    const emVal = await editModal.locator('input').first().inputValue().catch(() => '');
    c.check('打开编辑记录弹窗', emText.includes('编辑连接记录') && (emText.includes('127.0.0.1') || emVal.includes('127.0.0.1')), emText.replace(/\n/g, ' | ').slice(0, 80) + ' val=' + emVal);
    await shot(page, 'ssh-t08-record-edit');
    await editModal.locator('button', { hasText: '取消' }).click();
    await page.waitForTimeout(300);

    // 21. 导出连接记录
    const dl3Promise = page.waitForEvent('download', { timeout: 5000 }).catch(() => null);
    await pg().locator('button', { hasText: /^导出$/ }).click();
    const dl3 = await dl3Promise;
    c.check('导出连接记录 JSON', !!dl3, dl3 ? dl3.suggestedFilename() : '无下载事件');
    if (dl3) await safeSave(dl3, path.join(__dirname, 'shots', 'ssh-records-export.json'));

    // 22. 断开清理
    await page.locator('button:visible').filter({ hasText: /^断开$/ }).first().click();
    await page.waitForTimeout(1000);
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'ssh-error').catch(() => {});
  }
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-ssh.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
