// SSH 命令通道文件管理测试（v1.1.25）：连接无 SFTP 子系统设备（mock 127.0.0.1:2223），
// 验证自动降级 ExecFS（exec 通道 ls/stat/cat/cat>/mv/rm/mkdir/chmod）后文件面板与下载/上传/编辑全部可用。
const fs = require('fs');
const path = require('path');
const { open, nav, shot, makeCheck, toasts, clearToasts } = require('./lib');

const EXEC_ROOT = path.join(__dirname, 'mocks', 'sftp_root_exec');
const DL_DIR = path.join(__dirname, 'shots', 'downloads-v125');
const UP = path.join(__dirname, 'tmp-upload-exec.txt');

(async () => {
  fs.writeFileSync(UP, 'upload via exec fallback\n');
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
    fs.rmSync(DL_DIR, { recursive: true, force: true });
    fs.mkdirSync(DL_DIR, { recursive: true });
    await page.evaluate(async (dir) => {
      await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ downloadDir: dir }) });
    }, DL_DIR);
    await nav(page, 'SSH 远程管理');

    // 1. 连接无 SFTP 模拟设备（端口 2223）：自动切到命令通道模式
    await page.locator('button:visible', { hasText: '新建主机' }).first().click();
    const modal = page.locator('.modal-bg:visible .modal').last();
    await modal.locator('input[placeholder="IP 或域名"]').fill('127.0.0.1');
    await modal.locator('input[placeholder="22"]').fill('2223');
    await modal.locator('input[placeholder="root"]').fill('test');
    await modal.locator('input[type=password]').fill('test123');
    await modal.locator('button', { hasText: '连接' }).last().click();
    const tConn = await waitToast('已连接', 10000);
    const toastsNow = await toasts(page);
    c.check('无 SFTP 设备连接成功且不提示未启用 SFTP', !!tConn && !toastsNow.some((x) => x.includes('未启用 SFTP')), tConn || JSON.stringify(toastsNow));
    await page.waitForTimeout(1800);
    const sess = await page.evaluate(() => fetch('/api/ssh/sessions').then((r) => r.json()));
    const act = (sess.sessions || []).find((x) => x.session_id === sess.active);
    c.check('会话自动降级为命令通道（sftp=true / sftp_mode=exec / 保留 sftp_error）',
      !!act && act.sftp === true && act.sftp_mode === 'exec' && act.sftp_error === 'EOF during negotiation', JSON.stringify(act));

    // 2. 终端正常（回退不影响终端）
    const termText = async () => (await pg().locator('.xterm-rows').innerText().catch(() => ''));
    c.check('终端显示欢迎语', (await termText()).includes('Welcome to utw mock ssh server'), (await termText()).slice(0, 60));

    // 3. 文件面板列出根目录（等文件列表出现）
    let sftpText = '';
    for (let i = 0; i < 30; i++) {
      sftpText = await pg().innerText();
      if (sftpText.includes('hello.txt') && sftpText.includes('docs')) break;
      await page.waitForTimeout(200);
    }
    c.check('命令通道列出根目录（hello.txt / docs）', sftpText.includes('hello.txt') && sftpText.includes('docs'), sftpText.includes('hello.txt') ? 'ok' : sftpText.slice(-160));
    await shot(page, 'sshx-t01-list');

    // 4. 进入 docs 再返回上级
    await pg().locator('tr, .sftp-row, td').filter({ hasText: 'docs' }).first().dblclick().catch(async () => {
      await page.getByText('docs', { exact: true }).first().dblclick();
    });
    await page.waitForTimeout(900);
    sftpText = await pg().innerText();
    c.check('双击进入 docs 目录列出 readme.md', sftpText.includes('readme.md'), '');
    await pg().locator('button', { hasText: '上级' }).click();
    await page.waitForTimeout(800);
    c.check('点击上级返回根目录', (await pg().innerText()).includes('hello.txt'), '');

    // 5. 新建目录（exec mkdir）
    dialogAnswer = 'exec-dir';
    await pg().locator('button', { hasText: '新建目录' }).click();
    await page.waitForTimeout(1300);
    c.check('命令通道新建目录 exec-dir', (await pg().innerText()).includes('exec-dir') && fs.existsSync(path.join(EXEC_ROOT, 'exec-dir')), JSON.stringify(dialogs.slice(-1)));

    // 6. 重命名（exec mv）
    dialogAnswer = 'exec-renamed';
    await ctxClick('exec-dir', '重命名');
    await page.waitForTimeout(1300);
    c.check('命令通道重命名目录为 exec-renamed', (await pg().innerText()).includes('exec-renamed') && fs.existsSync(path.join(EXEC_ROOT, 'exec-renamed')) && !fs.existsSync(path.join(EXEC_ROOT, 'exec-dir')), JSON.stringify(dialogs.slice(-1)));

    // 7. 修改权限（exec chmod）
    dialogAnswer = '755';
    await ctxClick('exec-renamed', '修改权限');
    await page.waitForTimeout(1200);
    const permT = await waitToast('权限已改为', 5000);
    c.check('命令通道修改目录权限为 755', !!permT, permT || JSON.stringify(dialogs.slice(-1)));

    // 8. 上传（exec cat > file）
    const fcPromise = page.waitForEvent('filechooser', { timeout: 6000 }).catch(() => null);
    await pg().locator('button', { hasText: /^上传$/ }).click();
    const fc = await fcPromise;
    if (fc) {
      await fc.setFiles(UP);
      const upT = await waitToast('上传完成', 12000);
      await page.waitForTimeout(1000);
      const upFile = path.join(EXEC_ROOT, 'tmp-upload-exec.txt');
      c.check('命令通道上传文件落盘', (await pg().innerText()).includes('tmp-upload-exec.txt') && fs.existsSync(upFile) && fs.readFileSync(upFile, 'utf8').includes('upload via exec fallback') && !!upT, upT || fs.existsSync(upFile) ? 'file exists' : 'missing');
    } else {
      c.check('命令通道上传文件落盘', false, '未触发文件选择器');
    }
    await shot(page, 'sshx-t02-uploaded');

    // 9. 文本编辑：读取（cat）→ 保存（cat >，sha256 乐观锁）
    await ctxClick('tmp-upload-exec.txt', '查看 / 编辑');
    await page.waitForTimeout(1300);
    const editor = page.locator('.modal-bg:visible .modal').last();
    const ta = editor.locator('textarea').first();
    const before = await ta.inputValue();
    c.check('编辑器通过命令通道载入文件内容', before.includes('upload via exec fallback'), JSON.stringify(before));
    await ta.fill('edited via exec fallback\n第二行\n');
    await editor.locator('button', { hasText: '保存' }).click();
    const saveT = await waitToast('已保存', 7000);
    const savedOnDisk = fs.readFileSync(path.join(EXEC_ROOT, 'tmp-upload-exec.txt'), 'utf8');
    c.check('编辑器保存通过命令通道写回', !!saveT && savedOnDisk.includes('edited via exec fallback'), saveT || JSON.stringify(savedOnDisk.slice(0, 60)));
    await page.waitForTimeout(600);

    // 10. 下载保存到设置的下载目录（/api/sftp/download-save → ExecFS 流式 cat）
    await clearToasts(page);
    const dlRespP = page.waitForResponse((r) => /\/api\/sftp\/download-save$/.test(r.url()) && r.request().method() === 'POST', { timeout: 8000 }).catch(() => null);
    await ctxClick('tmp-upload-exec.txt', '下载');
    const dlResp = await dlRespP;
    const dlJson = dlResp ? await dlResp.json().catch(() => ({})) : {};
    const savedPath = path.join(DL_DIR, 'tmp-upload-exec.txt');
    c.check('命令通道下载返回落盘路径', !!dlResp && dlResp.status() === 200 && dlJson.saved === true && dlJson.path === savedPath, dlResp ? JSON.stringify(dlJson) : '无响应');
    let dlContent = '';
    for (let i = 0; i < 25; i++) {
      if (fs.existsSync(savedPath)) {
        dlContent = fs.readFileSync(savedPath, 'utf8');
        if (dlContent.includes('edited via exec fallback')) break;
      }
      await page.waitForTimeout(120);
    }
    c.check('命令通道下载内容正确', dlContent.includes('edited via exec fallback'), JSON.stringify(dlContent.slice(0, 60)));
    const dlToast = await waitToast(savedPath, 6000);
    c.check('命令通道下载 toast 显示保存路径', !!dlToast && /字节/.test(dlToast), dlToast || JSON.stringify(await toasts(page)));
    await shot(page, 'sshx-t03-downloaded');

    // 10b. v1.1.26：无 SFTP 会话在终端输入 sz → /api/ssh/download → ExecFS（cat 流式，设备无 base64 也可用）
    await clearToasts(page);
    const szP = page.waitForResponse((r) => /\/api\/ssh\/download$/.test(r.url()) && r.request().method() === 'POST', { timeout: 8000 }).catch(() => null);
    await page.locator('.xterm').click();
    await page.keyboard.type('sz /hello.txt');
    await page.keyboard.press('Enter');
    const szR = await szP;
    const szJ = szR ? await szR.json().catch(() => ({})) : {};
    const szOk = !!szR && szR.status() === 200 && szJ.saved === true && fs.existsSync(szJ.path || '') && fs.readFileSync(szJ.path, 'utf8').includes('hello from utw mock ssh server');
    c.check('无 SFTP 设备终端 sz 接管下载成功', szOk, szR ? `HTTP ${szR.status()} ${JSON.stringify(szJ)}` : '未发出请求');
    const szT = await waitToast('已保存 hello.txt', 6000);
    c.check('终端 sz 下载完成提示', !!szT && /字节/.test(szT), szT || JSON.stringify(await toasts(page)));

    // 10c. v1.1.26：exec 通道 cat 流式读取——直接调 exec-download，mock 设备对 base64 一律回 127（模拟精简 BusyBox）
    const raw = await page.evaluate(async (sid) => {
      const r = await fetch('/api/ssh/exec-download', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session_id: sid, path: '/hello.txt' }) });
      const buf = await r.arrayBuffer();
      return { status: r.status, text: new TextDecoder().decode(buf), len: buf.byteLength };
    }, act.session_id);
    c.check('exec 通道 cat 流式读取不依赖 base64（字节原样）', raw.status === 200 && raw.text.includes('hello from utw mock ssh server'), JSON.stringify(raw).slice(0, 160));
    // 文件不存在：wc 探测阶段给出明确错误
    const raw404 = await page.evaluate(async (sid) => {
      const r = await fetch('/api/ssh/exec-download', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session_id: sid, path: '/no-such-file.bin' }) });
      return { status: r.status, body: await r.text() };
    }, act.session_id);
    c.check('exec 通道下载不存在的文件返回明确错误', raw404.status === 400 && /无法读取/.test(raw404.body), JSON.stringify(raw404).slice(0, 160));

    // 11. 下载 docs/readme.md（进入子目录再下载，验证相对/多级路径）
    await pg().locator('tr, .sftp-row, td').filter({ hasText: 'docs' }).first().dblclick().catch(async () => {
      await page.getByText('docs', { exact: true }).first().dblclick();
    });
    await page.waitForTimeout(900);
    await clearToasts(page);
    const dl2P = page.waitForResponse((r) => /\/api\/sftp\/download-save$/.test(r.url()) && r.request().method() === 'POST', { timeout: 8000 }).catch(() => null);
    await ctxClick('readme.md', '下载');
    const dl2 = await dl2P;
    const dl2Json = dl2 ? await dl2.json().catch(() => ({})) : {};
    c.check('子目录下载 docs/readme.md 成功', !!dl2 && dl2.status() === 200 && dl2Json.saved === true && fs.existsSync(dl2Json.path || '') && fs.readFileSync(dl2Json.path, 'utf8').includes('# 文档'), dl2 ? JSON.stringify(dl2Json) : '无响应');
    await pg().locator('button', { hasText: '上级' }).click();
    await page.waitForTimeout(800);

    // 12. 删除文件与目录（exec rm / 递归 rmdir）
    await ctxClick('tmp-upload-exec.txt', '删除');
    await page.waitForTimeout(1300);
    c.check('命令通道删除文件', !fs.existsSync(path.join(EXEC_ROOT, 'tmp-upload-exec.txt')) && !(await pg().innerText()).includes('tmp-upload-exec.txt'), JSON.stringify(dialogs.slice(-1)));
    dialogAnswer = 'exec-renamed';
    await ctxClick('exec-renamed', '删除');
    await page.waitForTimeout(1300);
    c.check('命令通道删除目录', !fs.existsSync(path.join(EXEC_ROOT, 'exec-renamed')), JSON.stringify(dialogs.slice(-1)));

    // 13. 断开
    await page.locator('button:visible').filter({ hasText: /^断开$/ }).first().click();
    await page.waitForTimeout(1000);
  } catch (e) {
    c.check('测试脚本异常', false, e.message);
    await shot(page, 'sshx-error').catch(() => {});
  }
  // 恢复默认下载设置（每次询问）
  await page.evaluate(async () => {
    await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ downloadDir: '' }) });
  }).catch(() => {});
  c.check('页面无 JS 运行时错误', errors.length === 0, errors.slice(0, 3).join(' | '));
  const ok = c.summary();
  fs.writeFileSync(path.join(__dirname, 'result-ssh-execfs.json'), JSON.stringify(c.results, null, 1));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
