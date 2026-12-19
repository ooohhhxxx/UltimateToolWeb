<template>
  <div class="split">
    <!-- 左侧：连接表单 + 已保存连接 -->
    <div class="side col">
      <div class="card">
        <div class="card-head">
          <span>新建 SSH 连接</span>
          <span class="spacer"></span>
          <span class="badge" :class="connecting ? 'warn' : ''">{{ connecting ? '连接中…' : '待连接' }}</span>
        </div>
        <div class="card-body col">
          <div class="form-grid">
            <div class="field" style="grid-column: span 2">
              <label>主机 / IP</label>
              <input v-model.trim="form.host" class="input" placeholder="10.0.0.5" @keyup.enter="doConnect" />
            </div>
            <div class="field">
              <label>端口</label>
              <input v-model="form.port" class="input" type="number" min="1" max="65535" />
            </div>
            <div class="field">
              <label>用户名</label>
              <input v-model.trim="form.user" class="input" placeholder="root" @keyup.enter="doConnect" />
            </div>
            <div class="field" style="grid-column: span 2">
              <label>密码</label>
              <input v-model="form.password" class="input" type="password" placeholder="密码" @keyup.enter="doConnect" />
            </div>
            <div class="field" style="grid-column: span 2">
              <label>私钥文件（可选，填了优先于密码）</label>
              <input v-model.trim="form.key_path" class="input mono" placeholder="C:\\Users\\me\\.ssh\\id_rsa" />
            </div>
            <div class="field">
              <label>编码</label>
              <select v-model="form.encoding" class="select">
                <option v-for="e in encodings" :key="e" :value="e">{{ e }}</option>
              </select>
            </div>
            <div class="field">
              <label>备注名（可选）</label>
              <input v-model.trim="form.name" class="input" placeholder="如：产线交换机" />
            </div>
          </div>
          <div class="row">
            <button class="btn primary grow" :disabled="connecting" @click="doConnect">
              {{ connecting ? '正在连接…' : '连接' }}
            </button>
            <button v-if="connecting" class="btn danger" @click="cancelConnect">取消</button>
            <button class="btn" title="保存为常用连接" @click="saveRecord">保存</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <span>已保存的连接</span>
          <span class="spacer"></span>
          <span class="muted small">{{ records.length }}</span>
        </div>
        <div class="card-body flush">
          <div v-if="!records.length" class="empty"><b>暂无记录</b>填写连接参数后点「保存」</div>
          <div v-for="r in records" :key="r.id" class="rec-item">
            <div class="grow" style="cursor: pointer" @click="fillRecord(r)">
              <div class="row"><span class="dot" :class="{ ok: r.online }"></span><b>{{ r.name || r.host }}</b></div>
              <div class="small muted mono">{{ r.user }}@{{ r.host }}:{{ r.port || 22 }}</div>
            </div>
            <button class="btn xs primary" title="直接连接" @click="connectRecord(r)">连</button>
            <button class="icon-btn" title="删除记录" @click="deleteRecord(r)">
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 6h12M8 6V4h4v2M6 6l1 10h6l1-10"/></svg>
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 右侧：会话 -->
    <div class="main-col col">
      <div class="card">
        <div class="row" style="padding: 8px 10px; gap: 6px; flex-wrap: wrap; border-bottom: 1px solid var(--border)">
          <span class="muted small" style="margin-right: 4px">会话</span>
          <div v-for="s in sessions" :key="s.id" class="sess-tab" :class="{ active: s.id === activeId }" @click="selectSession(s)">
            <span class="dot" :class="s.connected ? 'ok' : 'err'"></span>
            <span class="mono">{{ s.name }}</span>
            <span class="sess-x" title="断开" @click.stop="disconnectSession(s)">×</span>
          </div>
          <span v-if="!sessions.length" class="muted small">暂无会话，请在左侧连接</span>
        </div>

        <div v-if="active" class="tabs">
          <button class="tab" :class="{ active: tab === 'term' }" @click="tab = 'term'">终端</button>
          <button class="tab" :class="{ active: tab === 'files' }" @click="switchFiles">
            文件管理 <span v-if="active.sftp_error" class="badge err">SFTP 不可用</span>
          </button>
          <button class="tab" :class="{ active: tab === 'snippets' }" @click="tab = 'snippets'">快捷命令</button>
          <span class="spacer"></span>
          <div class="row" style="padding: 4px 8px; gap: 6px">
            <select v-model="activeEnc" class="select sm" style="width: 96px" @change="changeEncoding">
              <option v-for="e in encodings" :key="e" :value="e">{{ e }}</option>
            </select>
            <button class="btn sm" @click="reconnectActive" :disabled="!active">重连</button>
          </div>
        </div>

        <!-- 终端 -->
        <div v-show="tab === 'term'" class="card-body flush" style="position: relative">
          <div v-if="!active" class="empty"><b>未选择会话</b>左侧填写主机、用户名、密码后点击「连接」</div>
          <template v-else>
            <div ref="termEl" class="term" tabindex="0" style="height: 62vh; border-radius: 0" @click="focusTerm" @scroll="onTermScroll"></div>
            <textarea ref="inputEl" class="term-input" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"
              @keydown="onKey" @paste="onPaste" @compositionstart="composing = true" @compositionend="onComposeEnd"></textarea>
            <div class="term-foot">
              <span class="dot" :class="wsReady ? 'ok' : 'warn'"></span>
              <span>{{ wsReady ? '终端已连接' : '终端未连接' }}</span>
              <span class="spacer"></span>
              <span class="mono">{{ active.id }} · {{ active.encoding }}</span>
              <button class="btn xs" @click="clearTerm">清屏</button>
            </div>
          </template>
        </div>

        <!-- 文件管理 -->
        <div v-if="tab === 'files' && active" class="card-body col">
          <div v-if="active.sftp_error" class="alert err">SFTP 不可用：{{ active.sftp_error }}</div>
          <div class="row wrap">
            <button class="btn sm" @click="sftpUp" :disabled="!sftpPath">上级</button>
            <input v-model.trim="sftpPath" class="input sm mono grow" style="min-width: 220px" @keyup.enter="sftpLoad(sftpPath)" />
            <button class="btn sm" @click="sftpLoad(sftpPath)">转到</button>
            <button class="btn sm" @click="sftpRefresh">刷新</button>
            <button class="btn sm" @click="sftpMkdir">新建文件夹</button>
            <button class="btn sm" @click="pickUpload">上传文件</button>
            <input ref="fileInput" type="file" multiple style="display: none" @change="doUpload" />
            <button class="btn sm" :disabled="!selected.size" @click="zipSelected">打包下载 {{ selected.size ? `(${selected.size})` : '' }}</button>
            <button class="btn sm danger" :disabled="!selected.size" @click="deleteSelected">删除</button>
          </div>
          <div v-if="uploadState" class="alert">
            <span>上传 {{ uploadState.name }}：{{ uploadState.done }} / {{ uploadState.total }}</span>
            <span class="spacer"></span>
            <button class="btn xs danger" @click="cancelUpload">取消上传</button>
          </div>
          <div class="table-wrap card" style="max-height: 54vh">
            <table class="table compact">
              <thead>
                <tr>
                  <th style="width: 28px"><input type="checkbox" :checked="allChecked" @change="toggleAll" /></th>
                  <th>名称</th><th class="num">大小</th><th>修改时间</th><th>权限</th><th style="width: 150px">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in sftpRows" :key="r.name">
                  <td><input type="checkbox" :checked="selected.has(sftpJoin(r.name))" @change="toggleOne(sftpJoin(r.name))" /></td>
                  <td>
                    <a href="#" class="row" style="gap: 6px" @click.prevent="sftpOpen(r)">
                      <span class="badge" :class="r.dir ? 'accent' : ''">{{ r.dir ? 'DIR' : 'FILE' }}</span>
                      <span class="mono">{{ r.name }}</span>
                    </a>
                  </td>
                  <td class="num">{{ r.dir ? '-' : fmtSize(r.size) }}</td>
                  <td class="small muted">{{ fmtTime(r.mtime) }}</td>
                  <td class="mono small">{{ modeText(r.mode) }}</td>
                  <td>
                    <button class="btn xs" @click="sftpRename(r)">重命名</button>
                    <button class="btn xs" @click="sftpChmod(r)">权限</button>
                    <button v-if="!r.dir" class="btn xs" @click="download(r)">下载</button>
                  </td>
                </tr>
                <tr v-if="!sftpRows.length"><td colspan="6"><div class="empty">目录为空</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- 快捷命令 -->
        <div v-if="tab === 'snippets' && active" class="card-body col">
          <div class="row wrap">
            <input v-model.trim="newSnippet.name" class="input sm" style="width: 140px" placeholder="名称" />
            <input v-model.trim="newSnippet.cmd" class="input sm mono grow" placeholder="命令，如 systemctl status sshd" />
            <button class="btn sm primary" @click="addSnippet">添加</button>
          </div>
          <div v-if="!snippets.length" class="empty">还没有快捷命令，添加后点一下即可执行</div>
          <div v-for="(s, i) in snippets" :key="i" class="row snip-item">
            <b style="width: 120px">{{ s.name }}</b>
            <span class="mono grow muted">{{ s.cmd }}</span>
            <button class="btn xs primary" @click="runSnippet(s)">执行</button>
            <button class="btn xs danger" @click="removeSnippet(i)">删除</button>
          </div>
          <div v-if="execOutput" class="logbox" style="max-height: 240px">{{ execOutput }}</div>
        </div>
      </div>
    </div>

    <!-- 文本编辑弹窗 -->
    <div v-if="editor.open" class="modal-mask" @click.self="editor.open = false">
      <div class="modal">
        <div class="modal-head">
          <span class="mono grow">{{ editor.path }}</span>
          <span class="badge">{{ editor.size }} B</span>
          <button class="icon-btn" @click="editor.open = false">×</button>
        </div>
        <div class="modal-body">
          <textarea v-model="editor.text" class="textarea mono" style="min-height: 52vh" spellcheck="false"></textarea>
        </div>
        <div class="modal-foot">
          <button class="btn" @click="editor.open = false">关闭</button>
          <button class="btn primary" :disabled="editor.saving" @click="saveEditor">{{ editor.saving ? '保存中…' : '保存' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref, watch } from 'vue'
import api from '../api'
import { store, toast, refreshConn, saveSettings, fmtSize, fmtTime } from '../store'

const encodings = ['utf-8', 'gbk', 'gb18030', 'latin1']

const form = reactive({ host: '', port: 22, user: 'root', password: '', key_path: '', encoding: 'utf-8', name: '' })
const connecting = ref(false)
const connectId = ref('')
const sessions = ref([])
const activeId = ref('')
const active = computed(() => sessions.value.find((s) => s.id === activeId.value) || null)
const activeEnc = ref('utf-8')
const tab = ref('term')
const records = ref([])

// ---------------- 会话 ----------------
async function loadSessions() {
  try {
    const r = await api.ssh.sessions()
    sessions.value = r.sessions || []
    activeId.value = r.active_id || ''
    if (active.value) activeEnc.value = active.value.encoding || 'utf-8'
  } catch (e) { /* 静默 */ }
}

function randomId() {
  return Math.random().toString(36).slice(2, 12)
}

async function doConnect() {
  if (!form.host) return toast('请填写主机地址', 'err')
  if (!form.user) return toast('请填写用户名', 'err')
  if (!form.password && !form.key_path) return toast('请输入密码或指定私钥文件', 'err')
  connecting.value = true
  connectId.value = randomId()
  try {
    const r = await api.ssh.connect({
      host: form.host, port: Number(form.port) || 22, user: form.user,
      password: form.password, key_path: form.key_path || undefined,
      encoding: form.encoding, name: form.name || undefined, connect_id: connectId.value,
    })
    toast(`已连接 ${r.name || form.user + '@' + form.host}`, 'ok')
    form.password = ''
    await loadSessions()
    const s = sessions.value.find((x) => x.id === r.session_id) || sessions.value.find((x) => x.id === r.id)
    if (s) await selectSession(s)
    else if (r.session && r.session.id) { activeId.value = r.session.id; await openTerminal() }
    refreshConn()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    connecting.value = false
  }
}

async function cancelConnect() {
  try {
    await api.ssh.cancelConnect(connectId.value)
    toast('已请求取消连接')
  } catch (e) { toast(e.message, 'err') }
}

async function selectSession(s) {
  if (!s) return
  activeId.value = s.id
  activeEnc.value = s.encoding || 'utf-8'
  if (!s.active) {
    try { await api.ssh.activate(s.id) } catch (e) { toast(e.message, 'err') }
  }
  await loadSessions()
  await openTerminal()
  if (tab.value === 'files') sftpLoad(sftpPath.value || '/')
}

async function disconnectSession(s) {
  try {
    await api.ssh.disconnect(s.id)
    toast('会话已断开')
    closeTerminal()
    await loadSessions()
    if (activeId.value === s.id) activeId.value = sessions.value[0]?.id || ''
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
}

async function reconnectActive() {
  if (!active.value) return
  try {
    await api.ssh.reconnect(active.value.id)
    toast('已重连', 'ok')
    await loadSessions()
    closeTerminal()
    await openTerminal()
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
}

async function changeEncoding() {
  if (!active.value) return
  try {
    await api.ssh.setEncoding(active.value.id, activeEnc.value)
    toast('终端编码已切换为 ' + activeEnc.value)
    await loadSessions()
  } catch (e) { toast(e.message, 'err') }
}

// ---------------- 终端 ----------------
const termEl = ref(null)
const inputEl = ref(null)
const termText = ref('')
const wsReady = ref(false)
const composing = ref(false)
let ws = null
let termBuf = []
let userScrolled = false

function termDims() {
  const el = termEl.value
  if (!el) return { cols: 100, rows: 30 }
  return { cols: Math.max(40, Math.floor(el.clientWidth / 7.8)), rows: Math.max(10, Math.floor(el.clientHeight / 18.5)) }
}

function renderTerm() {
  const el = termEl.value
  if (!el) return
  el.textContent = termBuf.join('')
  if (!userScrolled) el.scrollTop = el.scrollHeight
}

function appendTerm(s) {
  if (!s) return
  termBuf.push(s)
  if (termBuf.length > 4000) termBuf = termBuf.slice(-3000)
  const el = termEl.value
  if (el) {
    el.textContent += s
    if (termBuf.length > 3000) el.textContent = termBuf.join('')
    if (!userScrolled) el.scrollTop = el.scrollHeight
  }
}

function onTermScroll() {
  const el = termEl.value
  if (!el) return
  userScrolled = el.scrollHeight - el.scrollTop - el.clientHeight > 24
}

function clearTerm() {
  termBuf = []
  renderTerm()
}

function focusTerm() {
  inputEl.value && inputEl.value.focus()
}

function closeTerminal() {
  if (ws) {
    try { ws.onclose = null; ws.close() } catch { /* ignore */ }
    ws = null
  }
  wsReady.value = false
}

async function openTerminal() {
  closeTerminal()
  if (!active.value) return
  clearTerm()
  userScrolled = false
  await nextTick()
  const { cols, rows } = termDims()
  const url = api.ssh.terminalUrl(activeId.value, cols, rows)
  const sock = new WebSocket(url)
  ws = sock
  sock.onopen = () => {
    wsReady.value = true
    focusTerm()
    sendResize()
  }
  sock.onmessage = (ev) => {
    let msg
    try { msg = JSON.parse(ev.data) } catch { appendTerm(String(ev.data)); return }
    if (msg.type === 'output') appendTerm(msg.data || '')
    else if (msg.type === 'error') appendTerm(`\r\n[错误] ${msg.data || ''}\r\n`)
    else if (msg.type === 'exit') { wsReady.value = false; appendTerm('\r\n[会话已结束]\r\n') }
  }
  sock.onclose = () => { if (ws === sock) wsReady.value = false }
  sock.onerror = () => { if (ws === sock) wsReady.value = false }
}

function sendResize() {
  if (!ws || ws.readyState !== 1) return
  const { cols, rows } = termDims()
  ws.send(JSON.stringify({ type: 'resize', cols, rows }))
}

let resizeTimer = null
function onWinResize() {
  clearTimeout(resizeTimer)
  resizeTimer = setTimeout(sendResize, 150)
}

function sendInput(data) {
  if (!data) return
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'input', data }))
}

const ctrlMap = {
  c: '\x03', d: '\x04', z: '\x1a', l: '\x0c', a: '\x01', e: '\x05', u: '\x15', k: '\x0b', w: '\x17', r: '\x12',
}
const keyMap = {
  Enter: '\r', Backspace: '\x7f', Tab: '\t', Escape: '\x1b',
  ArrowUp: '\x1b[A', ArrowDown: '\x1b[B', ArrowRight: '\x1b[C', ArrowLeft: '\x1b[D',
  Home: '\x1b[H', End: '\x1b[F', Delete: '\x1b[3~', PageUp: '\x1b[5~', PageDown: '\x1b[6~',
  Insert: '\x1b[2~',
}

function onKey(e) {
  if (composing.value) return
  if (e.isComposing) return
  if (e.ctrlKey && !e.altKey && !e.metaKey && ctrlMap[e.key.toLowerCase()]) {
    e.preventDefault(); sendInput(ctrlMap[e.key.toLowerCase()]); return
  }
  if (e.altKey || e.metaKey) return
  if (keyMap[e.key]) { e.preventDefault(); sendInput(keyMap[e.key]); return }
  if (e.ctrlKey) return
  if (e.key.length === 1) { e.preventDefault(); sendInput(e.key) }
}

function onPaste(e) {
  const text = (e.clipboardData || window.clipboardData).getData('text')
  if (text) { e.preventDefault(); sendInput(text.replace(/\r?\n/g, '\r')) }
}

function onComposeEnd(e) {
  composing.value = false
  if (e.data) sendInput(e.data)
}

// ---------------- 已保存连接 ----------------
async function loadRecords() {
  try {
    const r = await api.records.list()
    records.value = r.records || []
    records.value.forEach((rec) => { if (sessions.value.some((s) => s.host === rec.host && s.connected)) rec.online = true })
  } catch { /* ignore */ }
}

function fillRecord(r) {
  form.host = r.host || ''
  form.port = r.port || 22
  form.user = r.user || 'root'
  form.name = r.name || ''
  form.key_path = r.key_path || ''
  form.encoding = r.encoding || 'utf-8'
  form.password = ''
}

async function saveRecord() {
  if (!form.host || !form.user) return toast('请先填写主机和用户名', 'err')
  try {
    await api.records.save({
      name: form.name || form.host, host: form.host, port: Number(form.port) || 22, user: form.user,
      password: form.password, key_path: form.key_path, encoding: form.encoding, kind: 'ssh',
    })
    toast('已保存到常用连接', 'ok')
    await loadRecords()
  } catch (e) { toast(e.message, 'err') }
}

let recordSeq = 0
async function connectRecord(r) {
  fillRecord(r)
  if (!r.has_password && !r.key_path) {
    // 记录里没存密码：需要手动输入
    toast('该记录未保存密码，请填写密码后点击连接')
    return
  }
  connecting.value = true
  connectId.value = randomId()
  try {
    const res = await api.records.connect(r.id)
    const sid = res.session_id || res.id || (res.session && res.session.id)
    toast('已连接 ' + (r.name || r.host), 'ok')
    await loadSessions()
    if (sid) {
      const s = sessions.value.find((x) => x.id === sid)
      if (s) await selectSession(s)
    }
    refreshConn()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    connecting.value = false
  }
}

async function deleteRecord(r) {
  if (!confirm(`删除连接记录「${r.name || r.host}」？`)) return
  try {
    await api.records.del(r.id)
    await loadRecords()
  } catch (e) { toast(e.message, 'err') }
}

// ---------------- SFTP ----------------
const sftpPath = ref('/')
const sftpRows = ref([])
const selected = reactive(new Set())
const uploadState = ref(null)
const fileInput = ref(null)
let uploadId = ''

const allChecked = computed(() => sftpRows.value.length > 0 && sftpRows.value.every((r) => selected.has(sftpJoin(r.name))))

function sftpJoin(name) {
  if (name.startsWith('/')) return name
  if (sftpPath.value === '/' || sftpPath.value === '') return '/' + name
  return sftpPath.value.replace(/\/+$/, '') + '/' + name
}

function parentPath(p) {
  if (!p || p === '/') return '/'
  const parts = p.replace(/\/+$/, '').split('/')
  parts.pop()
  return parts.join('/') || '/'
}

function modeText(mode) {
  if (!mode) return '-'
  return (mode & 0o777).toString(8).padStart(3, '0')
}

async function switchFiles() {
  tab.value = 'files'
  if (!sftpRows.value.length) await sftpLoad(sftpPath.value || '/')
}

async function sftpLoad(path) {
  if (!active.value) return
  sftpPath.value = path || '/'
  selected.clear()
  try {
    const r = await api.sftp.list(activeId.value, sftpPath.value)
    sftpRows.value = r.rows || []
    sftpPath.value = r.path || sftpPath.value
  } catch (e) {
    sftpRows.value = []
    toast(e.message, 'err')
  }
}

async function sftpRefresh() { await sftpLoad(sftpPath.value) }
async function sftpUp() { await sftpLoad(parentPath(sftpPath.value)) }

function sftpOpen(r) {
  if (r.dir) sftpLoad(sftpJoin(r.name))
  else openEditor(r)
}

function toggleOne(p) { selected.has(p) ? selected.delete(p) : selected.add(p) }
function toggleAll() {
  if (allChecked.value) sftpRows.value.forEach((r) => selected.delete(sftpJoin(r.name)))
  else sftpRows.value.forEach((r) => selected.add(sftpJoin(r.name)))
}

async function sftpMkdir() {
  const name = prompt('新建文件夹名称：')
  if (!name) return
  try {
    await api.sftp.mkdir(activeId.value, sftpJoin(name.trim()))
    await sftpRefresh()
  } catch (e) { toast(e.message, 'err') }
}

async function sftpRename(r) {
  const dst = prompt('重命名为：', r.name)
  if (!dst || dst === r.name) return
  try {
    await api.sftp.rename(activeId.value, sftpJoin(r.name), sftpJoin(dst.trim()))
    await sftpRefresh()
  } catch (e) { toast(e.message, 'err') }
}

async function sftpChmod(r) {
  const mode = prompt('权限（八进制，如 644 / 755）：', modeText(r.mode))
  if (!mode) return
  try {
    await api.sftp.chmod(activeId.value, sftpJoin(r.name), mode.trim())
    await sftpRefresh()
  } catch (e) { toast(e.message, 'err') }
}

function download(r) {
  window.open(api.sftp.downloadUrl(activeId.value, sftpJoin(r.name)), '_blank')
}

function pickUpload() { fileInput.value && fileInput.value.click() }

async function doUpload(ev) {
  const files = Array.from(ev.target.files || [])
  ev.target.value = ''
  if (!files.length) return
  uploadId = randomId()
  const total = files.reduce((a, f) => a + f.size, 0)
  uploadState.value = { name: files.map((f) => f.name).join(', '), done: 0, total }
  try {
    await api.sftp.upload(activeId.value, sftpPath.value, files, uploadId, (loaded) => {
      if (uploadState.value) uploadState.value.done = loaded
    })
    toast('上传完成', 'ok')
    await sftpRefresh()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    uploadState.value = null
  }
}

async function cancelUpload() {
  if (!uploadId) return
  try { await api.sftp.uploadCancel(uploadId); toast('已取消上传') } catch (e) { toast(e.message, 'err') }
}

async function deleteSelected() {
  const paths = Array.from(selected)
  if (!paths.length) return
  if (!confirm(`确定删除选中的 ${paths.length} 项？目录会递归删除，不可恢复。`)) return
  for (const p of paths) {
    const row = sftpRows.value.find((r) => sftpJoin(r.name) === p)
    try { await api.sftp.del(activeId.value, p, !!row?.dir) } catch (e) { toast(e.message, 'err') }
  }
  toast('删除完成', 'ok')
  await sftpRefresh()
}

async function zipSelected() {
  const paths = Array.from(selected)
  if (!paths.length) return
  try {
    const res = await fetch('/api/sftp/zip', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: activeId.value, paths, archive_name: 'archive' }),
    })
    if (!res.ok) {
      let msg = `打包失败（HTTP ${res.status}）`
      try { msg = (await res.json()).error || msg } catch { /* ignore */ }
      throw new Error(msg)
    }
    const blob = await res.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'archive.zip'
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 5000)
    toast('压缩包已开始下载', 'ok')
  } catch (e) { toast(e.message, 'err') }
}

// ---------------- 编辑器 ----------------
const editor = reactive({ open: false, path: '', text: '', size: 0, sha256: '', saving: false })

async function openEditor(r) {
  const p = sftpJoin(r.name)
  try {
    const d = await api.sftp.readText(activeId.value, p, activeEnc.value)
    editor.path = p
    editor.text = d.text || ''
    editor.size = d.size || 0
    editor.sha256 = d.sha256 || ''
    editor.open = true
  } catch (e) { toast(e.message, 'err') }
}

async function saveEditor() {
  editor.saving = true
  try {
    await api.sftp.writeText(activeId.value, editor.path, editor.text, activeEnc.value, editor.sha256)
    toast('已保存', 'ok')
    editor.open = false
    await sftpRefresh()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    editor.saving = false
  }
}

// ---------------- 快捷命令 ----------------
const snippets = ref([])
const newSnippet = reactive({ name: '', cmd: '' })
const execOutput = ref('')

function loadSnippets() {
  snippets.value = Array.isArray(store.settings.sshSnippets) ? JSON.parse(JSON.stringify(store.settings.sshSnippets)) : []
}

async function persistSnippets() {
  await saveSettings({ sshSnippets: snippets.value })
}

async function addSnippet() {
  if (!newSnippet.cmd.trim()) return toast('请输入命令', 'err')
  snippets.value.push({ name: newSnippet.name.trim() || '命令', cmd: newSnippet.cmd.trim() })
  newSnippet.name = ''; newSnippet.cmd = ''
  try { await persistSnippets() } catch (e) { toast(e.message, 'err') }
}

async function removeSnippet(i) {
  snippets.value.splice(i, 1)
  try { await persistSnippets() } catch (e) { toast(e.message, 'err') }
}

async function runSnippet(s) {
  if (!active.value) return
  execOutput.value = `$ ${s.cmd}\n`
  try {
    const r = await api.ssh.exec(activeId.value, s.cmd, 20)
    execOutput.value += (r.stdout || '') + (r.stderr ? `\n[stderr]\n${r.stderr}` : '') + `\n[exit ${r.exit_status ?? 0}]`
  } catch (e) {
    execOutput.value += `[错误] ${e.message}`
  }
}

// ---------------- 生命周期 ----------------
let inited = false
onMounted(async () => {
  loadSnippets()
  await loadSessions()
  await loadRecords()
  window.addEventListener('resize', onWinResize)
  if (activeId.value && active.value) { await openTerminal() }
  if (store.settings.autoSftp === false) tab.value = 'term'
  inited = true
})
onActivated(() => {
  if (inited && activeId.value && !ws && tab.value === 'term') openTerminal()
  window.addEventListener('resize', onWinResize)
})
onDeactivated(() => {
  // 离开视图时保留会话与 WS，只移除 resize 监听
  window.removeEventListener('resize', onWinResize)
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', onWinResize)
  closeTerminal()
})

watch(activeEnc, () => {})
</script>

<style scoped>
.rec-item { display: flex; align-items: center; gap: 6px; padding: 7px 10px; border-bottom: 1px solid var(--border); }
.rec-item:last-child { border-bottom: 0; }
.sess-tab {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 10px; border-radius: 7px; cursor: pointer;
  border: 1px solid var(--border); background: var(--panel-2);
  font-size: 12.5px;
}
.sess-tab.active { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.sess-x { color: var(--muted); padding: 0 1px; border-radius: 4px; }
.sess-x:hover { color: var(--err); background: var(--err-soft); }
.term-input { position: absolute; opacity: 0; left: -9999px; width: 1px; height: 1px; }
.term { border: 0 !important; }
.term-foot { display: flex; align-items: center; gap: 8px; padding: 6px 12px; font-size: 12px; color: var(--muted); border-top: 1px solid var(--border); }
.snip-item { padding: 6px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel-2); }
</style>
