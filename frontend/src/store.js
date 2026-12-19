import { reactive } from 'vue'
import api from './api'

let toastSeq = 0

export const store = reactive({
  ready: false,
  settings: {},
  conn: {
    ssh: false, sshHost: '', sshCount: 0,
    modbus: false, modbusMode: '',
    s7: false, s7Host: '',
    serial: false, serialPort: '',
    readonly: false,
    scenarioRunning: false,
    kbCount: 0,
    httpStatus: '',
  },
  toasts: [],
  filesTarget: null,
})

export function toast(msg, kind = '') {
  const id = ++toastSeq
  store.toasts.push({ id, msg, kind })
  setTimeout(() => {
    const i = store.toasts.findIndex((t) => t.id === id)
    if (i >= 0) store.toasts.splice(i, 1)
  }, 3200)
}

export async function loadSettings() {
  try {
    store.settings = await api.getSettings()
    applyTheme()
  } catch (e) {
    toast(e.message, 'err')
  }
}

export function applyTheme() {
  const dark = !!store.settings.darkTheme
  document.documentElement.classList.toggle('dark', dark)
}

export async function saveSettings(patch) {
  const r = await api.saveSettings(patch)
  store.settings = r
  applyTheme()
  return r
}

export async function refreshConn() {
  const c = store.conn
  const tasks = [
    api.ssh.sessions().then((r) => {
      const list = r.sessions || []
      const on = list.filter((s) => s.connected)
      c.sshCount = on.length
      const act = on.find((s) => s.active) || on[0]
      c.ssh = on.length > 0
      c.sshHost = act ? `${act.user}@${act.host}` : ''
    }).catch(() => {}),
    api.modbus.status().then((r) => {
      c.modbus = !!r.connected
      c.modbusMode = r.connected ? (r.mode === 'tcp' ? `${r.host}:${r.port}` : (r.serial_port || r.mode)) : ''
    }).catch(() => {}),
    api.s7.status().then((r) => {
      c.s7 = !!r.connected
      c.s7Host = r.connected ? `${r.host || ''}` : ''
    }).catch(() => {}),
    api.serial.status().then((r) => {
      c.serial = !!r.connected
      c.serialPort = r.connected ? (r.meta?.port || '') : ''
    }).catch(() => {}),
    api.scenario.status().then((r) => {
      c.readonly = !!r.readonly
      c.scenarioRunning = !!r.running
    }).catch(() => {}),
  ]
  await Promise.all(tasks)
  store.ready = true
}

export function errorText(e) {
  return (e && e.message) || String(e)
}

export function fmtTime(ts) {
  if (!ts) return '-'
  const d = new Date(ts > 1e12 ? ts : ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtSize(n) {
  n = Number(n) || 0
  if (n < 1024) return n + ' B'
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB'
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(2) + ' MB'
  return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB'
}

export function fmtHex(bytes) {
  return Array.from(bytes || []).map((b) => b.toString(16).padStart(2, '0').toUpperCase()).join(' ')
}
