<template>
  <div class="app">
    <aside class="sidebar" :class="{ mini: navMini }">
      <div class="brand">
        <div class="brand-logo">UT</div>
        <div class="brand-text">
          <div class="brand-name">调试工具</div>
          <div class="brand-ver">v{{ version }}</div>
        </div>
      </div>
      <nav class="nav">
        <div v-for="g in navGroups" :key="g.title" class="nav-group">
          <div class="nav-group-title">{{ g.title }}</div>
          <button
            v-for="it in g.items"
            :key="it.key"
            class="nav-item"
            :class="{ active: view === it.key }"
            :title="it.label"
            @click="go(it.key)"
          >
            <span class="nav-ic" v-html="icons[it.icon]"></span>
            <span class="nav-label">{{ it.label }}</span>
          </button>
        </div>
      </nav>
      <div class="sidebar-foot">
        <button class="nav-item" :title="navMini ? '展开侧栏' : '收起侧栏'" @click="toggleMini">
          <span class="nav-ic" v-html="icons.collapse"></span>
          <span class="nav-label">收起侧栏</span>
        </button>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div class="topbar-title">
          <h1>{{ curTitle }}</h1>
          <p>{{ curSub }}</p>
        </div>
        <div class="topbar-pills">
          <span class="pill" :class="{ on: c.ssh }" :title="c.sshHost || 'SSH 未连接'">
            <i></i>SSH {{ c.ssh ? (c.sshHost || '已连接') : '未连接' }}
          </span>
          <span class="pill" :class="{ on: c.modbus }">
            <i></i>Modbus {{ c.modbus ? (c.modbusMode || '已连接') : '未连接' }}
          </span>
          <span class="pill" :class="{ on: c.s7 }">
            <i></i>S7 {{ c.s7 ? (c.s7Host || '已连接') : '未连接' }}
          </span>
          <span class="pill" :class="{ on: c.serial }">
            <i></i>串口 {{ c.serial ? (c.serialPort || '已打开') : '未连接' }}
          </span>
          <span v-if="c.readonly" class="pill warn"><i></i>只读模式</span>
          <span v-if="c.scenarioRunning" class="pill warn"><i></i>场景运行中</span>
        </div>
      </header>

      <div class="page">
        <div class="page-inner">
          <KeepAlive>
            <component :is="viewComp" :key="view" @navigate="go" />
          </KeepAlive>
        </div>
      </div>
    </div>

    <div class="toasts">
      <div v-for="t in store.toasts" :key="t.id" class="toast" :class="t.kind">{{ t.msg }}</div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { store, loadSettings, refreshConn, saveSettings, toast } from './store'
import api from './api'
import SshView from './views/SshView.vue'
import ModbusView from './views/ModbusView.vue'
import S7View from './views/S7View.vue'
import SerialView from './views/SerialView.vue'
import HttpView from './views/HttpView.vue'
import ScenarioView from './views/ScenarioView.vue'
import KbView from './views/KbView.vue'
import AuditView from './views/AuditView.vue'
import SettingsView from './views/SettingsView.vue'

const VIEWS = {
  ssh: SshView, modbus: ModbusView, s7: S7View, serial: SerialView, http: HttpView,
  scenario: ScenarioView, kb: KbView, audit: AuditView, settings: SettingsView,
}

const META = {
  ssh: ['SSH 远程管理', '多会话 · 终端 · 文件管理'],
  modbus: ['Modbus TCP / RTU', 'TCP 与串口 · 读写 · 寄存器监控 · 报文日志'],
  s7: ['S7 PLC', 'DB/M/I/Q 读写 · 地址表监控 · 读写日志'],
  serial: ['串口调试', 'HEX/文本收发 · 循环发送'],
  http: ['HTTP 调试', 'RCS-2000 / REST 接口 · 模板 · 历史'],
  scenario: ['场景编排', '多协议步骤串联 · 断言 · 一键复跑 · 报告导出'],
  kb: ['诊断知识库', '现象 → 原因 → 处置 · 断言失败自动匹配'],
  audit: ['审计日志', '写入记录 · 只读模式'],
  settings: ['设置', '连接 · 窗口 · 日志 · 关于'],
}

const svg = (inner) => `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${inner}</svg>`
const icons = {
  ssh: svg('<rect x="2.5" y="3.5" width="15" height="13" rx="2"/><path d="M6 8l2.2 2L6 12M10.5 12h3.5"/>'),
  modbus: svg('<path d="M3 5h14M3 10h14M3 15h14"/><circle cx="6.5" cy="5" r="1.4" fill="currentColor"/><circle cx="13.5" cy="10" r="1.4" fill="currentColor"/><circle cx="8.5" cy="15" r="1.4" fill="currentColor"/>'),
  s7: svg('<rect x="3" y="3" width="14" height="14" rx="2"/><rect x="6.5" y="6.5" width="7" height="7" rx="1"/><path d="M1 7h2M1 13h2M17 7h2M17 13h2M7 1v2M13 1v2M7 17v2M13 17v2"/>'),
  serial: svg('<path d="M4 6h12v8H4z"/><path d="M7 10h.01M10 10h.01M13 10h.01M2 10h2M16 10h2"/>'),
  http: svg('<circle cx="10" cy="10" r="7.5"/><path d="M2.5 10h15M10 2.5a12 12 0 010 15a12 12 0 010-15"/>'),
  scenario: svg('<circle cx="5" cy="5" r="2"/><circle cx="15" cy="10" r="2"/><circle cx="5" cy="15" r="2"/><path d="M7 5h3a3 3 0 013 3v0M7 15h3a3 3 0 003-3v0"/>'),
  kb: svg('<path d="M4 4.5A1.5 1.5 0 015.5 3H16v14H5.5A1.5 1.5 0 004 18.5z"/><path d="M4 15.5A1.5 1.5 0 015.5 14H16M7 7h6M7 10h4"/>'),
  audit: svg('<path d="M10 2.5l6 2.5v5c0 3.6-2.5 6.2-6 7.5c-3.5-1.3-6-3.9-6-7.5V5z"/><path d="M7.5 10l1.8 1.8L13 8"/>'),
  settings: svg('<circle cx="10" cy="10" r="2.6"/><path d="M10 2v2M10 16v2M2 10h2M16 10h2M4.4 4.4l1.4 1.4M14.2 14.2l1.4 1.4M15.6 4.4l-1.4 1.4M5.8 14.2l-1.4 1.4"/>'),
  collapse: svg('<path d="M4 4h12v12H4zM8 4v12"/><path d="M12 8l-2 2 2 2"/>'),
}

const navGroups = [
  { title: '调试', items: [
    { key: 'ssh', label: 'SSH 远程管理', icon: 'ssh' },
    { key: 'modbus', label: 'Modbus TCP', icon: 'modbus' },
    { key: 's7', label: 'S7 PLC', icon: 's7' },
    { key: 'serial', label: '串口调试', icon: 'serial' },
    { key: 'http', label: 'HTTP 调试', icon: 'http' },
  ] },
  { title: '编排与分析', items: [
    { key: 'scenario', label: '场景编排', icon: 'scenario' },
    { key: 'kb', label: '诊断知识库', icon: 'kb' },
    { key: 'audit', label: '审计日志', icon: 'audit' },
  ] },
  { title: '系统', items: [{ key: 'settings', label: '设置', icon: 'settings' }] },
]

function initialView() {
  const h = location.hash.replace(/^#\/?/, '')
  if (VIEWS[h]) return h
  const saved = localStorage.getItem('utw_view')
  return VIEWS[saved] ? saved : 'ssh'
}

const view = ref(initialView())
const navMini = ref(false)
const version = ref('1.1.9')
const c = store.conn

const viewComp = computed(() => VIEWS[view.value] || SshView)
const curTitle = computed(() => (META[view.value] || ['', ''])[0])
const curSub = computed(() => (META[view.value] || ['', ''])[1])

function go(key) {
  if (VIEWS[key]) {
    view.value = key
    localStorage.setItem('utw_view', key)
    if (location.hash !== '#' + key) history.replaceState(null, '', '#' + key)
  }
}

function toggleMini() {
  navMini.value = !navMini.value
  saveSettings({ navMini: navMini.value }).catch(() => {})
  setTimeout(() => window.dispatchEvent(new Event('resize')), 220)
}

let timer = null
onMounted(async () => {
  window.addEventListener('hashchange', () => {
    const h = location.hash.replace(/^#\/?/, '')
    if (VIEWS[h] && h !== view.value) go(h)
  })
  await loadSettings()
  navMini.value = !!store.settings.navMini
  try {
    const h = await api.health()
    version.value = h.version || version.value
  } catch { /* 状态轮询里会提示 */ }
  await refreshConn()
  timer = setInterval(refreshConn, 2500)
})
onBeforeUnmount(() => timer && clearInterval(timer))
</script>
