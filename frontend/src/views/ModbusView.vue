<template>
  <div class="split">
    <div class="side col">
      <div class="card">
        <div class="card-head">
          <span>连接设置</span>
          <span class="spacer"></span>
          <span class="badge" :class="st.connected ? 'ok' : ''">{{ st.connected ? '已连接' : '未连接' }}</span>
        </div>
        <div class="card-body col">
          <div class="seg" style="align-self: flex-start">
            <button v-for="m in modes" :key="m" :class="{ active: form.mode === m }" @click="form.mode = m">{{ m.toUpperCase() }}</button>
          </div>
          <template v-if="form.mode === 'tcp'">
            <div class="form-grid">
              <div class="field" style="grid-column: span 2">
                <label>主机 / IP</label>
                <input v-model.trim="form.host" class="input" placeholder="10.0.0.5" />
              </div>
              <div class="field">
                <label>端口</label>
                <input v-model="form.port" class="input" type="number" />
              </div>
              <div class="field">
                <label>超时(s)</label>
                <input v-model="form.timeout" class="input" type="number" step="0.5" min="0.5" />
              </div>
            </div>
          </template>
          <template v-else>
            <div class="form-grid">
              <div class="field" style="grid-column: span 2">
                <label>串口</label>
                <input v-model.trim="form.serial_port" class="input mono" placeholder="COM3" />
              </div>
              <div class="field">
                <label>波特率</label>
                <select v-model="form.baudrate" class="select">
                  <option v-for="b in bauds" :key="b" :value="b">{{ b }}</option>
                </select>
              </div>
              <div class="field">
                <label>数据位</label>
                <select v-model="form.bytesize" class="select"><option v-for="b in [8,7,6,5]" :key="b" :value="b">{{ b }}</option></select>
              </div>
              <div class="field">
                <label>校验</label>
                <select v-model="form.parity" class="select"><option v-for="p in ['N','E','O']" :key="p" :value="p">{{ p }}</option></select>
              </div>
              <div class="field">
                <label>停止位</label>
                <select v-model="form.stopbits" class="select"><option v-for="s in [1,2]" :key="s" :value="s">{{ s }}</option></select>
              </div>
              <div class="field">
                <label>超时(s)</label>
                <input v-model="form.timeout" class="input" type="number" step="0.5" min="0.5" />
              </div>
            </div>
          </template>
          <div class="row">
            <div class="field" style="width: 110px">
              <label>从站号（单元 ID）</label>
              <input v-model="unitId" class="input" type="number" min="1" max="255" />
            </div>
            <div class="col grow" style="justify-content: flex-end">
              <button v-if="!st.connected" class="btn primary block" :disabled="busy.conn" @click="doConnect">{{ busy.conn ? '连接中…' : '连接' }}</button>
              <button v-else class="btn danger block" @click="doDisconnect">断开连接</button>
            </div>
          </div>
          <div v-if="st.connected" class="small muted">
            当前：{{ st.mode === 'tcp' ? `${st.host}:${st.port}` : `${st.serial_port} · ${st.baudrate} ${st.bytesize}${st.parity}${st.stopbits}` }}
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">快捷读写</div>
        <div class="card-body col">
          <div class="field">
            <label>点位类型</label>
            <select v-model="rw.kind" class="select">
              <option value="holding">保持寄存器 (holding, 4x)</option>
              <option value="input">输入寄存器 (input, 3x)</option>
              <option value="coil">线圈 (coil, 0x)</option>
              <option value="discrete">离散输入 (discrete, 1x)</option>
            </select>
          </div>
          <div class="row">
            <div class="field grow"><label>起始地址</label><input v-model="rw.addr" class="input" placeholder="0" /></div>
            <div class="field" style="width: 86px"><label>数量</label><input v-model="rw.count" class="input" type="number" min="1" /></div>
          </div>
          <button class="btn primary block" :disabled="!st.connected || busy.read" @click="doRead">{{ busy.read ? '读取中…' : '读取' }}</button>
          <div class="row">
            <div class="field grow"><label>写入值</label><input v-model="rw.value" class="input mono" placeholder="0~65535 / 0/1" /></div>
          </div>
          <button class="btn block" :disabled="!st.connected || busy.write || !['holding','coil'].includes(rw.kind)" @click="doWrite">
            {{ busy.write ? '写入中…' : '写入（仅 holding / coil）' }}
          </button>
        </div>
      </div>
    </div>

    <div class="main-col col">
      <div v-if="lastRead" class="card">
        <div class="card-head">
          <span>最近读取结果</span>
          <span class="badge accent">{{ kindLabel(lastRead.kind) }} @ {{ lastRead.addr }} × {{ lastRead.values.length }}</span>
          <span class="spacer"></span>
          <div class="seg">
            <button v-for="d in ['dec','hex','signed']" :key="d" :class="{ active: displayMode === d }" @click="setDisplay(d)">{{ d }}</button>
          </div>
        </div>
        <div class="card-body">
          <div class="val-grid">
            <div v-for="(v, i) in lastRead.values" :key="i" class="val-cell">
              <span class="val-addr">{{ lastRead.addr + i }}</span>
              <span class="val-num mono">{{ fmtVal(v, lastRead.kind) }}</span>
            </div>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="tabs">
          <button class="tab" :class="{ active: tab === 'points' }" @click="tab = 'points'">点位监控 <span class="cnt">{{ points.length }}</span></button>
          <button class="tab" :class="{ active: tab === 'log' }" @click="tab = 'log'">报文日志 <span class="cnt">{{ logs.length }}</span></button>
        </div>

        <div v-if="tab === 'points'" class="card-body col">
          <div class="row wrap">
            <select v-model="newPoint.kind" class="select sm" style="width: 130px">
              <option value="holding">保持寄存器</option>
              <option value="input">输入寄存器</option>
              <option value="coil">线圈</option>
              <option value="discrete">离散输入</option>
            </select>
            <input v-model="newPoint.addr" class="input sm" style="width: 100px" placeholder="地址" />
            <input v-model.trim="newPoint.note" class="input sm grow" placeholder="备注（可选）" />
            <button class="btn sm" @click="addPoint">添加点位</button>
            <span class="spacer"></span>
            <button class="btn sm" :class="polling ? 'danger' : 'primary'" :disabled="!points.length" @click="togglePoll">
              {{ polling ? '停止监控' : '开始监控' }}
            </button>
          </div>
          <div class="table-wrap">
            <table class="table compact">
              <thead><tr><th>类型</th><th>地址</th><th>备注</th><th class="num">当前值</th><th>状态</th><th style="width: 120px">操作</th></tr></thead>
              <tbody>
                <tr v-for="(p, i) in points" :key="i">
                  <td>{{ kindLabel(p.kind) }}</td>
                  <td class="mono">{{ p.addr }}</td>
                  <td>{{ p.note || '-' }}</td>
                  <td class="num mono"><b>{{ p._val ?? '-' }}</b></td>
                  <td><span v-if="p._err" class="badge err">{{ p._err }}</span><span v-else-if="p._val !== undefined" class="badge ok">OK</span><span v-else class="badge">未读</span></td>
                  <td>
                    <button class="btn xs" :disabled="!st.connected" @click="pollOne(p)">读</button>
                    <button class="btn xs danger" @click="removePoint(i)">删除</button>
                  </td>
                </tr>
                <tr v-if="!points.length"><td colspan="6"><div class="empty"><b>暂无点位</b>添加点位后可定时轮询监控</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>

        <div v-if="tab === 'log'" class="card-body">
          <div class="row mb8">
            <span class="muted small">共 {{ logs.length }} 条，仅保留最近 200 条</span>
            <span class="spacer"></span>
            <button class="btn xs" @click="logs = []">清空</button>
          </div>
          <div class="logbox" style="height: 46vh">
            <div v-for="(l, i) in logs" :key="i"><span class="t">{{ l.t }}</span> <span :class="l.ok ? 'ok' : 'err'">{{ l.ok ? '✓' : '✗' }}</span> {{ l.msg }}</div>
            <div v-if="!logs.length" class="muted">暂无报文</div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref } from 'vue'
import api from '../api'
import { toast, refreshConn, store, fmtSize } from '../store'

const modes = ['tcp', 'rtu', 'ascii']
const bauds = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]
const form = reactive({ mode: 'tcp', host: '', port: 502, timeout: 3, serial_port: '', baudrate: 9600, bytesize: 8, parity: 'N', stopbits: 1 })
const unitId = ref(1)
const st = reactive({ connected: false })
const busy = reactive({ conn: false, read: false, write: false })
const rw = reactive({ kind: 'holding', addr: '0', count: 1, value: '' })
const lastRead = ref(null)
const displayMode = ref('dec')
const tab = ref('points')
const logs = ref([])
const points = ref([])
const newPoint = reactive({ kind: 'holding', addr: '', note: '' })
const polling = ref(false)
let pollTimer = null

function log(ok, msg) {
  const d = new Date()
  const t = d.toTimeString().slice(0, 8) + '.' + String(d.getMilliseconds()).padStart(3, '0')
  logs.value.unshift({ t, ok, msg })
  if (logs.value.length > 200) logs.value.length = 200
}

function kindLabel(k) {
  return { holding: '保持寄存器', input: '输入寄存器', coil: '线圈', discrete: '离散输入' }[k] || k
}

function fmtVal(v, kind) {
  if (typeof v === 'boolean') return v ? '1' : '0'
  if (displayMode.value === 'hex') return '0x' + (Number(v) & 0xffff).toString(16).toUpperCase().padStart(4, '0')
  if (displayMode.value === 'signed') return Number(v) > 32767 ? Number(v) - 65536 : Number(v)
  return String(v)
}

async function setDisplay(d) {
  displayMode.value = d
  try { await api.modbus.savePoints({ points: plainPoints(), form: plainForm(), displayMode: d }) } catch { /* ignore */ }
}

function plainPoints() {
  return points.value.map((p) => ({ kind: p.kind, addr: Number(p.addr), note: p.note || '' }))
}

function plainForm() {
  return { ...form }
}

async function doConnect() {
  busy.conn = true
  try {
    if (form.mode === 'tcp' && !form.host) throw new Error('请填写主机地址')
    if (form.mode !== 'tcp' && !form.serial_port) throw new Error('请填写串口')
    const payload = { ...form, port: Number(form.port) || 502, timeout: Number(form.timeout) || 3, baudrate: Number(form.baudrate), bytesize: Number(form.bytesize), stopbits: Number(form.stopbits) }
    const r = await api.modbus.connect(payload)
    st.connected = true
    Object.assign(st, r)
    log(true, `已连接 ${form.mode.toUpperCase()} ${form.mode === 'tcp' ? form.host + ':' + payload.port : form.serial_port + ' ' + payload.baudrate}`)
    toast('Modbus 已连接', 'ok')
    saveForm()
    refreshConn()
  } catch (e) {
    log(false, e.message)
    toast(e.message, 'err')
  } finally { busy.conn = false }
}

async function doDisconnect() {
  try {
    await api.modbus.disconnect()
    st.connected = false
    stopPoll()
    log(true, '已断开连接')
    toast('已断开')
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
}

async function saveForm() {
  try { await api.modbus.savePoints({ points: plainPoints(), form: plainForm(), displayMode: displayMode.value }) } catch { /* ignore */ }
}

async function doRead() {
  busy.read = true
  try {
    const addr = parseInt(rw.addr, 10)
    const count = parseInt(rw.count, 10) || 1
    const r = await api.modbus.read(rw.kind, addr, count, Number(unitId.value) || 1)
    lastRead.value = r
    log(true, `读 ${kindLabel(rw.kind)} 地址=${addr} 数量=${count} → ${r.values.map((v) => fmtVal(v, rw.kind)).join(', ')}`)
  } catch (e) {
    log(false, e.message)
    toast(e.message, 'err')
  } finally { busy.read = false }
}

async function doWrite() {
  if (rw.value === '' || rw.value === null) return toast('请输入写入值', 'err')
  busy.write = true
  try {
    const addr = parseInt(rw.addr, 10)
    let v = rw.value
    if (rw.kind === 'holding') v = Number(rw.value)
    const r = await api.modbus.write(rw.kind, addr, v, Number(unitId.value) || 1)
    log(true, `写 ${kindLabel(rw.kind)} 地址=${addr} 值=${r.value}`)
    toast('写入成功', 'ok')
  } catch (e) {
    log(false, e.message)
    toast(e.message, 'err')
  } finally { busy.write = false }
}

// ---------------- 点位监控 ----------------
async function loadPoints() {
  try {
    const r = await api.modbus.points()
    points.value = (r.points || []).map((p) => ({ ...p, _val: undefined, _err: '' }))
    if (r.displayMode) displayMode.value = r.displayMode
    if (r.form && Object.keys(r.form).length) Object.assign(form, r.form)
  } catch { /* ignore */ }
}

async function persistPoints() {
  try { await api.modbus.savePoints({ points: plainPoints(), form: plainForm(), displayMode: displayMode.value }) } catch { /* ignore */ }
}

async function addPoint() {
  const addr = parseInt(newPoint.addr, 10)
  if (isNaN(addr) || addr < 0 || addr > 65535) return toast('请输入 0~65535 的地址', 'err')
  points.value.push({ kind: newPoint.kind, addr, note: newPoint.note, _val: undefined, _err: '' })
  newPoint.addr = ''; newPoint.note = ''
  await persistPoints()
}

async function removePoint(i) {
  points.value.splice(i, 1)
  await persistPoints()
}

async function pollOne(p) {
  try {
    const r = await api.modbus.read(p.kind, Number(p.addr), 1, Number(unitId.value) || 1)
    p._val = fmtVal(r.values[0], p.kind)
    p._err = ''
  } catch (e) {
    p._err = e.message
  }
}

async function pollAll() {
  if (!st.connected) return stopPoll()
  await Promise.all(points.value.map((p) => pollOne(p)))
}

function togglePoll() {
  if (polling.value) stopPoll()
  else {
    if (!st.connected) return toast('请先连接 Modbus', 'err')
    polling.value = true
    pollAll()
    pollTimer = setInterval(pollAll, 1000)
  }
}

function stopPoll() {
  polling.value = false
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
}

async function syncStatus() {
  try {
    const r = await api.modbus.status()
    st.connected = !!r.connected
    Object.assign(st, r)
    if (!r.connected) stopPoll()
  } catch { /* ignore */ }
}

onMounted(async () => {
  await loadPoints()
  await syncStatus()
})
onActivated(syncStatus)
onDeactivated(() => {})
onBeforeUnmount(stopPoll)
</script>

<style scoped>
.val-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(108px, 1fr)); gap: 6px; max-height: 220px; overflow: auto; }
.val-cell { border: 1px solid var(--border); border-radius: 7px; background: var(--panel-2); padding: 5px 8px; display: flex; flex-direction: column; }
.val-addr { font-size: 10.5px; color: var(--muted); }
.val-num { font-size: 13.5px; font-weight: 600; }
</style>
