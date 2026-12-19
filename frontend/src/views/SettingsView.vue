<template>
  <div class="col">
    <div class="alert warn" v-if="updateMsg">{{ updateMsg }}</div>

    <div class="grid" style="grid-template-columns: 1fr 1fr">
      <!-- 常规设置 -->
      <div class="card">
        <div class="card-head">常规设置</div>
        <div class="card-body col">
          <div class="set-row">
            <div><b>深色主题</b><div class="small muted">切换界面明暗配色</div></div>
            <label class="switch"><input type="checkbox" :checked="s.darkTheme" @change="patch({ darkTheme: $event.target.checked })" /><span></span></label>
          </div>
          <div class="set-row">
            <div><b>连接后自动打开文件管理</b><div class="small muted">SSH 连接成功后默认展示 SFTP 面板</div></div>
            <label class="switch"><input type="checkbox" :checked="s.autoSftp" @change="patch({ autoSftp: $event.target.checked })" /><span></span></label>
          </div>
          <div class="set-row">
            <div><b>断线自动重连</b><div class="small muted">SSH 连接意外断开时尝试自动恢复</div></div>
            <label class="switch"><input type="checkbox" :checked="s.reconnect" @change="patch({ reconnect: $event.target.checked })" /><span></span></label>
          </div>
          <div class="set-row">
            <div><b>记住窗口位置与大小</b><div class="small muted">下次启动恢复上次窗口状态</div></div>
            <label class="switch"><input type="checkbox" :checked="s.rememberWindow" @change="patch({ rememberWindow: $event.target.checked })" /><span></span></label>
          </div>
          <div class="set-row">
            <div><b>窗口置顶</b><div class="small muted">调试工具始终显示在其他窗口之上</div></div>
            <label class="switch"><input type="checkbox" :checked="s.alwaysOnTop" @change="patch({ alwaysOnTop: $event.target.checked })" /><span></span></label>
          </div>
          <div class="set-row">
            <div><b>启动时检查更新</b><div class="small muted">自动获取最新版本信息</div></div>
            <label class="switch"><input type="checkbox" :checked="s.checkUpdate" @change="patch({ checkUpdate: $event.target.checked })" /><span></span></label>
          </div>
          <div class="form-grid">
            <div class="field">
              <label>默认终端编码</label>
              <select class="select" :value="s.encoding || 'UTF-8'" @change="patch({ encoding: $event.target.value })">
                <option v-for="e in ['UTF-8','GBK','GB18030','latin1']" :key="e" :value="e">{{ e }}</option>
              </select>
            </div>
            <div class="field">
              <label>界面缩放</label>
              <select class="select" :value="s.scale || '100%'" @change="patch({ scale: $event.target.value })">
                <option v-for="v in ['90%','100%','110%','125%','150%']" :key="v" :value="v">{{ v }}</option>
              </select>
            </div>
            <div class="field">
              <label>关闭窗口时</label>
              <select class="select" :value="s.closeAction || '直接退出'" @change="patch({ closeAction: $event.target.value })">
                <option value="直接退出">直接退出</option>
                <option value="最小化到托盘">最小化到托盘</option>
                <option value="每次询问">每次询问</option>
              </select>
            </div>
            <div class="field">
              <label>日志保留时长</label>
              <select class="select" :value="s.logKeep || '7 天'" @change="patch({ logKeep: $event.target.value })">
                <option v-for="v in ['1 天','7 天','30 天','永久']" :key="v" :value="v">{{ v }}</option>
              </select>
            </div>
          </div>
          <div class="small muted">注：桌面壳（窗口 / 缩放 / 关闭行为）在网页模式下不会生效，安装版客户端会按这些设置执行。</div>
        </div>
      </div>

      <!-- 关于与更新 -->
      <div class="card">
        <div class="card-head">
          <span>关于与更新</span>
          <span class="spacer"></span>
          <span class="badge accent">v{{ up.current_version || '1.1.9' }}</span>
        </div>
        <div class="card-body col">
          <div class="row">
            <div class="brand-logo" style="width: 44px; height: 44px; font-size: 18px">UT</div>
            <div>
              <div style="font-weight: 700; font-size: 15px">调试工具 UltimateToolWeb</div>
              <div class="small muted">SSH · SFTP · Modbus · S7 · 串口 · HTTP · 场景编排 · 知识库 · 审计</div>
            </div>
          </div>
          <div class="row wrap">
            <button class="btn" :disabled="upBusy" @click="checkUpdate">{{ up.state === 'checking' ? '检查中…' : '检查更新' }}</button>
            <button v-if="up.state === 'available'" class="btn primary" :disabled="upBusy" @click="downloadUpdate">下载更新 {{ up.latest_version ? 'v' + up.latest_version : '' }}</button>
            <button v-if="up.state === 'ready'" class="btn ok" @click="installUpdate">立即安装</button>
            <span class="spacer"></span>
            <span class="badge" :class="stateClass">{{ stateText }}</span>
          </div>
          <div v-if="up.latest_version" class="alert" :class="up.state === 'available' ? 'warn' : up.state === 'uptodate' ? 'ok' : ''">{{ up.message }}</div>
          <div v-else-if="up.message" class="alert">{{ up.message }}</div>
          <div v-if="up.state === 'downloading' || up.state === 'ready'" class="col">
            <div class="progress"><div class="progress-fill" :style="{ width: (up.progress || 0) + '%' }"></div></div>
            <div class="small muted">下载进度 {{ up.progress || 0 }}% <span v-if="up.size">· 大小 {{ fmtSize(up.size) }}</span></div>
          </div>
          <div v-if="up.notes" class="col">
            <div class="small muted">更新说明</div>
            <pre class="code" style="max-height: 160px">{{ up.notes }}</pre>
          </div>
          <div class="small muted">
            更新源：Gitee / GitHub Pages 的 version.json；下载后会做 SHA256 校验（若提供）。
            <span v-if="up.date">发布日期：{{ up.date }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 数据与备份 -->
    <div class="card">
      <div class="card-head">数据与备份</div>
      <div class="card-body col">
        <div class="row wrap">
          <a class="btn" :href="api.backup.exportUrl" target="_blank" download>导出整机备份（JSON）</a>
          <button class="btn" @click="pickJson('backup')">从备份文件恢复</button>
          <a class="btn" :href="api.records.exportUrl" target="_blank" download>导出连接记录</a>
          <button class="btn" @click="pickJson('records')">导入连接记录</button>
          <button class="btn" @click="openLogs">打开数据 / 日志目录</button>
          <input ref="jsonInput" type="file" accept=".json,application/json" style="display: none" @change="doImport" />
        </div>
        <div class="small muted">备份文件包含：设置、连接记录、Modbus / S7 点位表、场景编排、诊断知识库。恢复前会先校验文件类型，导入后立即生效。</div>
      </div>
    </div>

    <!-- 连接记录管理 -->
    <div class="card">
      <div class="card-head">
        <span>连接记录管理</span>
        <span class="badge">{{ records.length }}</span>
        <span class="spacer"></span>
        <button class="btn sm" @click="loadRecords">刷新</button>
        <button class="btn sm danger" :disabled="!records.length" @click="clearRecords">清空全部</button>
      </div>
      <div class="card-body flush">
        <div class="table-wrap" style="max-height: 320px">
          <table class="table compact">
            <thead><tr><th>名称</th><th>主机</th><th>端口</th><th>用户</th><th>编码</th><th>密码</th><th>备注</th><th style="width: 80px"></th></tr></thead>
            <tbody>
              <tr v-for="r in records" :key="r.id">
                <td><b>{{ r.name || r.host }}</b></td>
                <td class="mono">{{ r.host }}</td>
                <td>{{ r.port || 22 }}</td>
                <td>{{ r.user || '-' }}</td>
                <td>{{ r.encoding || 'utf-8' }}</td>
                <td><span class="badge" :class="r.has_password ? 'ok' : ''">{{ r.has_password ? '已保存' : '无' }}</span></td>
                <td class="small muted">{{ r.key_path || '' }}</td>
                <td><button class="btn xs danger" @click="delRecord(r)">删除</button></td>
              </tr>
              <tr v-if="!records.length"><td colspan="8"><div class="empty">暂无保存的连接记录</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import api from '../api'
import { store, toast, saveSettings, loadSettings, fmtSize, fmtTime } from '../store'

const s = computed(() => store.settings)
const records = ref([])
const jsonInput = ref(null)
let importKind = 'backup'
const updateMsg = ref('')
const up = reactive({ state: 'idle', message: '', progress: 0, current_version: '1.1.9', latest_version: '', notes: '', size: 0, date: '', feed: '' })
let upTimer = null

const upBusy = computed(() => ['checking', 'downloading'].includes(up.state))
const stateText = computed(() => ({ idle: '空闲', checking: '检查中', uptodate: '已是最新', available: '发现新版本', downloading: '下载中', ready: '可安装', installing: '安装中', error: '出错' }[up.state] || up.state))
const stateClass = computed(() => ({ uptodate: 'ok', available: 'warn', ready: 'ok', downloading: 'warn', error: 'err', checking: 'warn', installing: 'warn' }[up.state] || ''))

function applyScale() {
  const pct = parseInt(String(s.value.scale || '100%'), 10) || 100
  document.documentElement.style.fontSize = pct === 100 ? '' : (13.5 * pct / 100) + 'px'
}

async function patch(obj) {
  try {
    await saveSettings(obj)
    applyScale()
    toast('设置已保存', 'ok')
  } catch (e) { toast(e.message, 'err') }
}

// ---------------- 更新 ----------------
function applyUpdate(st) {
  Object.assign(up, {
    state: st.state || 'idle', message: st.message || '', progress: st.progress || 0,
    current_version: st.current_version || st.local_version || up.current_version,
    latest_version: st.latest_version || '', notes: st.notes || '', size: st.size || 0,
    date: st.date || '', feed: st.feed || '',
  })
  if (st.state === 'checking' || st.state === 'downloading') startPoll()
  else stopPoll()
}

function startPoll() {
  stopPoll()
  upTimer = setInterval(async () => {
    try {
      const st = await api.update.status()
      applyUpdate(st)
    } catch { /* ignore */ }
  }, 400)
}
function stopPoll() {
  if (upTimer) { clearInterval(upTimer); upTimer = null }
}

async function loadUpdate() {
  try { applyUpdate(await api.update.status()) } catch { /* ignore */ }
}

async function checkUpdate() {
  updateMsg.value = ''
  try { applyUpdate(await api.update.check()) } catch (e) { updateMsg.value = e.message; toast(e.message, 'err') }
}

async function downloadUpdate() {
  try { applyUpdate(await api.update.download()) } catch (e) { updateMsg.value = e.message; toast(e.message, 'err') }
}

async function installUpdate() {
  if (!confirm('将启动安装程序并关闭当前程序，确定立即安装？')) return
  try {
    applyUpdate(await api.update.install())
    toast('安装程序已启动')
  } catch (e) { toast(e.message, 'err') }
}

// ---------------- 备份 / 导入 ----------------
function pickJson(kind) {
  importKind = kind
  jsonInput.value && jsonInput.value.click()
}

async function doImport(ev) {
  const file = ev.target.files && ev.target.files[0]
  ev.target.value = ''
  if (!file) return
  try {
    const text = await file.text()
    let data
    try { data = JSON.parse(text) } catch { throw new Error('文件不是合法的 JSON') }
    if (importKind === 'backup') {
      if (data.type !== 'utw-backup') throw new Error('不是有效的调试工具备份文件')
      if (!confirm('导入备份会覆盖当前的设置、连接记录、点位表、场景与知识库，确定继续？')) return
      const r = await api.backup.importData(data)
      toast('备份已恢复', 'ok')
      await loadSettings()
      await loadRecords()
    } else {
      const r = await api.records.importData(data)
      toast(`已导入 ${r.imported ?? 0} 条连接记录`, 'ok')
      await loadRecords()
    }
  } catch (e) { toast(e.message, 'err') }
}

async function openLogs() {
  try {
    const r = await api.logsOpen()
    toast('数据目录：' + (r.path || ''))
    if (r.path) { try { await navigator.clipboard.writeText(r.path) } catch { /* ignore */ } }
  } catch (e) { toast(e.message, 'err') }
}

// ---------------- 连接记录 ----------------
async function loadRecords() {
  try {
    const r = await api.records.list()
    records.value = r.records || []
  } catch { /* ignore */ }
}

async function delRecord(r) {
  try {
    await api.records.del(r.id)
    await loadRecords()
    toast('已删除')
  } catch (e) { toast(e.message, 'err') }
}

async function clearRecords() {
  if (!confirm('清空全部保存的连接记录？')) return
  try {
    await api.records.clear()
    records.value = []
    toast('已清空')
  } catch (e) { toast(e.message, 'err') }
}

onMounted(async () => {
  applyScale()
  await loadUpdate()
  await loadRecords()
  if (s.value.checkUpdate && up.state === 'idle') {
    // 启动后静默检查一次（失败不打扰用户）
    try { applyUpdate(await api.update.check()) } catch { /* ignore */ }
  }
})
onActivated(() => { loadUpdate(); loadRecords() })
onBeforeUnmount(stopPoll)
</script>

<style scoped>
.set-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 8px 0; border-bottom: 1px dashed var(--border); }
.set-row:last-of-type { border-bottom: 0; }
.switch { position: relative; display: inline-block; width: 38px; height: 22px; flex-shrink: 0; }
.switch input { opacity: 0; width: 0; height: 0; }
.switch span { position: absolute; inset: 0; background: var(--border-strong); border-radius: 22px; transition: background .15s; cursor: pointer; }
.switch span::before { content: ''; position: absolute; width: 16px; height: 16px; left: 3px; top: 3px; background: #fff; border-radius: 50%; transition: transform .15s; box-shadow: 0 1px 3px rgba(0,0,0,.3); }
.switch input:checked + span { background: var(--accent); }
.switch input:checked + span::before { transform: translateX(16px); }
.progress { height: 8px; border-radius: 4px; background: var(--panel-3); overflow: hidden; }
.progress-fill { height: 100%; background: linear-gradient(90deg, var(--accent), #7c3aed); transition: width .2s; }
</style>
