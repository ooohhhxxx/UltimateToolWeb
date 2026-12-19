<template>
  <div class="split">
    <div class="side col">
      <div class="card">
        <div class="card-head">
          <span>PLC 连接</span>
          <span class="spacer"></span>
          <span class="badge" :class="st.connected ? 'ok' : ''">{{ st.connected ? '已连接' : '未连接' }}</span>
        </div>
        <div class="card-body col">
          <div class="form-grid">
            <div class="field" style="grid-column: span 2">
              <label>PLC IP</label>
              <input v-model.trim="form.host" class="input" placeholder="192.168.0.1" @keyup.enter="doConnect" />
            </div>
            <div class="field"><label>端口</label><input v-model="form.port" class="input" type="number" /></div>
            <div class="field"><label>机架 Rack</label><input v-model="form.rack" class="input" type="number" min="0" max="7" /></div>
            <div class="field"><label>槽位 Slot</label><input v-model="form.slot" class="input" type="number" min="0" max="31" /></div>
          </div>
          <div class="small muted">S7-1200/1500：机架 0 槽位 1（需开启 PUT/GET）；S7-300/400：机架 0 槽位 2。</div>
          <button v-if="!st.connected" class="btn primary block" :disabled="busy.conn" @click="doConnect">{{ busy.conn ? '连接中…' : '连接 PLC' }}</button>
          <button v-else class="btn danger block" @click="doDisconnect">断开连接</button>
          <div v-if="st.connected" class="small muted">已连接 {{ st.host }}:{{ st.port }} · Rack {{ st.rack }} / Slot {{ st.slot }} <span v-if="st.pdu">· PDU {{ st.pdu }}</span></div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">地址读写</div>
        <div class="card-body col">
          <div class="field">
            <label>地址（DB1.DBX0.0 / DB1.DBB0 / DB1.DBW0 / DB1.DBD0 / M0.0 / I0.0 / Q0.0）</label>
            <input v-model.trim="rw.address" class="input mono" placeholder="DB1.DBW0" />
          </div>
          <div class="row">
            <div class="field grow">
              <label>数据类型</label>
              <select v-model="rw.vtype" class="select">
                <option v-for="t in vtypes" :key="t" :value="t">{{ t }}</option>
              </select>
            </div>
            <div class="field" style="width: 80px"><label>数量</label><input v-model="rw.count" class="input" type="number" min="1" /></div>
          </div>
          <button class="btn primary block" :disabled="!st.connected || busy.read" @click="doRead">{{ busy.read ? '读取中…' : '读取' }}</button>
          <div class="field">
            <label>写入值（多个用英文逗号分隔）</label>
            <input v-model.trim="rw.value" class="input mono" placeholder="如 123 或 1,2,3" @keyup.enter="doWrite" />
          </div>
          <button class="btn block" :disabled="!st.connected || busy.write" @click="doWrite">{{ busy.write ? '写入中…' : '写入' }}</button>
          <div class="field">
            <label>读块（HEX 查看原始字节）</label>
            <div class="row">
              <input v-model.trim="rw.blockAddr" class="input mono grow" placeholder="DB1.DBB0" />
              <input v-model="rw.blockLen" class="input" style="width: 70px" type="number" min="1" max="4096" />
              <button class="btn" :disabled="!st.connected || busy.block" @click="doReadBlock">读块</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="main-col col">
      <div v-if="lastRead" class="card">
        <div class="card-head">
          <span>读取结果</span>
          <span class="badge accent mono">{{ lastRead.address }}</span>
          <span class="badge">{{ lastRead.type }}</span>
          <span class="spacer"></span>
          <div class="seg">
            <button v-for="d in ['dec','hex','bits']" :key="d" :class="{ active: displayMode === d }" @click="setDisplay(d)">{{ d }}</button>
          </div>
        </div>
        <div class="card-body">
          <div class="val-grid">
            <div v-for="(v, i) in lastRead.values" :key="i" class="val-cell">
              <span class="val-addr">#{{ i }}</span>
              <span class="val-num mono">{{ fmtVal(v, lastRead.type) }}</span>
            </div>
          </div>
        </div>
      </div>

      <div v-if="blockHex" class="card">
        <div class="card-head">
          <span>读块结果</span>
          <span class="badge accent mono">{{ rb.address }} · {{ rb.length }} B</span>
          <span class="spacer"></span>
          <button class="btn xs" @click="blockHex = ''">关闭</button>
        </div>
        <div class="card-body"><div class="logbox" style="max-height: 200px">{{ blockHex }}</div></div>
      </div>

      <div class="card">
        <div class="tabs">
          <button class="tab" :class="{ active: tab === 'points' }" @click="tab = 'points'">地址表监控 <span class="cnt">{{ points.length }}</span></button>
          <button class="tab" :class="{ active: tab === 'log' }" @click="tab = 'log'">读写日志 <span class="cnt">{{ logs.length }}</span></button>
        </div>

        <div v-if="tab === 'points'" class="card-body col">
          <div class="row wrap">
            <input v-model.trim="newPoint.address" class="input sm mono" style="width: 150px" placeholder="DB1.DBW0" />
            <select v-model="newPoint.type" class="select sm" style="width: 90px"><option v-for="t in vtypes" :key="t" :value="t">{{ t }}</option></select>
            <input v-model="newPoint.count" class="input sm" style="width: 64px" type="number" min="1" title="数量" />
            <input v-model.trim="newPoint.note" class="input sm grow" placeholder="备注（可选）" />
            <button class="btn sm" @click="addPoint">添加</button>
            <span class="spacer"></span>
            <select v-model.number="intervalMs" class="select sm" style="width: 96px" title="轮询间隔">
              <option :value="500">500 ms</option><option :value="1000">1 s</option><option :value="2000">2 s</option><option :value="5000">5 s</option>
            </select>
            <button class="btn sm" :class="polling ? 'danger' : 'primary'" :disabled="!points.length" @click="togglePoll">{{ polling ? '停止监控' : '开始监控' }}</button>
          </div>
          <div class="table-wrap">
            <table class="table compact">
              <thead><tr><th>地址</th><th>类型</th><th class="num">数量</th><th>备注</th><th class="num">当前值</th><th>状态</th><th style="width: 90px">操作</th></tr></thead>
              <tbody>
                <tr v-for="(p, i) in points" :key="i">
                  <td class="mono">{{ p.address }}</td>
                  <td>{{ p.type }}</td>
                  <td class="num">{{ p.count }}</td>
                  <td>{{ p.note || '-' }}</td>
                  <td class="num mono"><b>{{ p._val ?? '-' }}</b></td>
                  <td><span v-if="p._err" class="badge err" :title="p._err">{{ p._err.slice(0, 24) }}</span><span v-else-if="p._val !== undefined" class="badge ok">OK</span><span v-else class="badge">未读</span></td>
                  <td>
                    <button class="btn xs" :disabled="!st.connected" @click="pollOne(p)">读</button>
                    <button class="btn xs danger" @click="removePoint(i)">删</button>
                  </td>
                </tr>
                <tr v-if="!points.length"><td colspan="7"><div class="empty"><b>暂无点位</b>添加 PLC 地址后可批量轮询监控</div></td></tr>
              </tbody>
            </table>
          </div>
        </div>

        <div v-if="tab === 'log'" class="card-body">
          <div class="row mb8">
            <span class="muted small">共 {{ logs.length }} 条（保留最近 200 条）</span>
            <span class="spacer"></span>
            <button class="btn xs" @click="logs = []">清空</button>
          </div>
          <div class="logbox" style="height: 46vh">
            <div v-for="(l, i) in logs" :key="i"><span class="t">{{ l.t }}</span> <span :class="l.ok ? 'ok' : 'err'">{{ l.ok ? '✓' : '✗' }}</span> {{ l.msg }}</div>
            <div v-if="!logs.length" class="muted">暂无日志</div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onActivated, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import api from '../api'
import { toast, refreshConn } from '../store'

const vtypes = ['AUTO', 'BOOL', 'BYTE', 'WORD', 'INT', 'DWORD', 'DINT', 'REAL']
const form = reactive({ host: '', port: 102, rack: 0, slot: 1 })
const st = reactive({ connected: false })
const busy = reactive({ conn: false, read: false, write: false, block: false })
const rw = reactive({ address: 'DB1.DBW0', vtype: 'AUTO', count: 1, value: '', blockAddr: 'DB1.DBB0', blockLen: 32 })
const lastRead = ref(null)
const displayMode = ref('dec')
const rb = reactive({ address: '', length: 0 })
const blockHex = ref('')
const tab = ref('points')
const logs = ref([])
const points = ref([])
const newPoint = reactive({ address: '', type: 'AUTO', count: 1, note: '' })
const polling = ref(false)
const intervalMs = ref(1000)
let pollTimer = null

function log(ok, msg) {
  const d = new Date()
  logs.value.unshift({ t: d.toTimeString().slice(0, 8) + '.' + String(d.getMilliseconds()).padStart(3, '0'), ok, msg })
  if (logs.value.length > 200) logs.value.length = 200
}

function fmtVal(v, type) {
  if (type === 'BOOL' || typeof v === 'boolean') return (v ? 1 : 0).toString()
  if (displayMode.value === 'bits') {
    if (type === 'REAL') return String(v)
    return '0b' + (Number(v) >>> 0).toString(2).padStart(type === 'BYTE' ? 8 : type === 'WORD' || type === 'INT' ? 16 : 32, '0')
  }
  if (displayMode.value === 'hex') {
    if (type === 'REAL') return '0x' + floatToHex(v)
    return '0x' + (Number(v) >>> 0).toString(16).toUpperCase()
  }
  return typeof v === 'number' ? String(v) : String(v)
}

function floatToHex(f) {
  const buf = new ArrayBuffer(4)
  new DataView(buf).setFloat32(0, Number(f) || 0)
  return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).toUpperCase().padStart(2, '0')).join('')
}

async function doConnect() {
  if (!form.host) return toast('请填写 PLC IP', 'err')
  busy.conn = true
  try {
    const r = await api.s7.connect({ host: form.host, port: Number(form.port) || 102, rack: Number(form.rack) || 0, slot: Number(form.slot) || 1 })
    Object.assign(st, r)
    log(true, `已连接 ${form.host}:${r.port} Rack ${r.rack} Slot ${r.slot}${r.pdu ? ' PDU=' + r.pdu : ''}`)
    toast('S7 已连接', 'ok')
    savePoints()
    refreshConn()
  } catch (e) { log(false, e.message); toast(e.message, 'err') }
  finally { busy.conn = false }
}

async function doDisconnect() {
  try {
    await api.s7.disconnect()
    st.connected = false
    stopPoll()
    log(true, '已断开')
    toast('已断开')
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
}

async function doRead() {
  if (!rw.address) return toast('请输入地址', 'err')
  busy.read = true
  try {
    const r = await api.s7.read(rw.address, Number(rw.count) || 1, rw.vtype)
    lastRead.value = r
    log(true, `读 ${r.address}(${r.type}) × ${r.count} → ${r.values.map((v) => fmtVal(v, r.type)).join(', ')}`)
  } catch (e) { log(false, e.message); toast(e.message, 'err') }
  finally { busy.read = false }
}

async function doWrite() {
  if (!rw.address) return toast('请输入地址', 'err')
  if (rw.value === '') return toast('请输入写入值', 'err')
  busy.write = true
  try {
    const count = Number(rw.count) || 1
    let value = rw.value
    if (rw.vtype === 'REAL') value = rw.value.split(',').map((s) => parseFloat(s.trim()))
    else if (count > 1) value = rw.value.split(',').map((s) => s.trim())
    else if (!['BOOL', 'AUTO'].includes(rw.vtype)) value = rw.value
    const r = await api.s7.write(rw.address, value, rw.vtype, count)
    log(true, `写 ${r.address}(${r.type}) = ${rw.value}`)
    toast('写入成功', 'ok')
  } catch (e) { log(false, e.message); toast(e.message, 'err') }
  finally { busy.write = false }
}

async function doReadBlock() {
  busy.block = true
  try {
    const r = await api.s7.readBytes(rw.blockAddr, Number(rw.blockLen) || 32)
    rb.address = rw.blockAddr
    rb.length = r.length || 0
    const hx = (r.raw || '').toUpperCase()
    let out = ''
    for (let off = 0; off < hx.length; off += 32) {
      const chunk = hx.slice(off, off + 32)
      out += String(off / 2).padStart(4, '0').toUpperCase() + '  ' + chunk.match(/.{1,2}/g).join(' ') + '\n'
    }
    blockHex.value = out.trim()
    log(true, `读块 ${rw.blockAddr} ${rb.length} 字节`)
  } catch (e) { log(false, e.message); toast(e.message, 'err') }
  finally { busy.block = false }
}

// ---------------- 地址表 ----------------
async function loadPoints() {
  try {
    const r = await api.s7.points()
    points.value = (r.points || []).map((p) => ({ ...p, _val: undefined, _err: '' }))
    if (r.displayMode) displayMode.value = r.displayMode
    if (r.intervalMs) intervalMs.value = r.intervalMs
    if (r.form && Object.keys(r.form).length) Object.assign(form, r.form)
  } catch { /* ignore */ }
}

function plainPoints() {
  return points.value.map((p) => ({ address: p.address, type: p.type || 'AUTO', count: Number(p.count) || 1, note: p.note || '' }))
}

async function savePoints() {
  try {
    await api.s7.savePoints({ points: plainPoints(), form: { ...form }, displayMode: displayMode.value, intervalMs: intervalMs.value })
  } catch { /* ignore */ }
}

async function setDisplay(d) {
  displayMode.value = d
  await savePoints()
}

async function addPoint() {
  if (!newPoint.address) return toast('请输入 S7 地址', 'err')
  points.value.push({ address: newPoint.address, type: newPoint.type, count: Number(newPoint.count) || 1, note: newPoint.note, _val: undefined, _err: '' })
  newPoint.address = ''; newPoint.note = ''; newPoint.count = 1
  await savePoints()
}

async function removePoint(i) {
  points.value.splice(i, 1)
  await savePoints()
}

async function pollOne(p) {
  try {
    const r = await api.s7.read(p.address, Number(p.count) || 1, p.type)
    p._val = r.values.map((v) => fmtVal(v, r.type)).join(', ')
    p._err = ''
  } catch (e) { p._err = e.message }
}

async function pollAll() {
  if (!st.connected) return stopPoll()
  try {
    const items = points.value.map((p) => ({ address: p.address, count: Number(p.count) || 1, value_type: p.type }))
    const r = await api.s7.readMany(items)
    ;(r.results || []).forEach((res, i) => {
      const p = points.value[i]
      if (!p) return
      if (res.ok) { p._val = res.values.map((v) => fmtVal(v, res.type)).join(', '); p._err = '' }
      else { p._err = res.error || '读取失败' }
    })
  } catch (e) { /* 连接被断开等情况 */ }
}

function togglePoll() {
  if (polling.value) return stopPoll()
  if (!st.connected) return toast('请先连接 PLC', 'err')
  polling.value = true
  pollAll()
  schedule()
}

function schedule() {
  clearInterval(pollTimer)
  pollTimer = setInterval(pollAll, intervalMs.value)
}

function stopPoll() {
  polling.value = false
  clearInterval(pollTimer)
  pollTimer = null
}

async function syncStatus() {
  try {
    const r = await api.s7.status()
    st.connected = !!r.connected
    Object.assign(st, r)
    if (!r.connected) stopPoll()
  } catch { /* ignore */ }
}

onMounted(async () => { await loadPoints(); await syncStatus() })
onActivated(syncStatus)
onBeforeUnmount(stopPoll)
</script>

<style scoped>
.val-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 6px; max-height: 220px; overflow: auto; }
.val-cell { border: 1px solid var(--border); border-radius: 7px; background: var(--panel-2); padding: 5px 8px; display: flex; flex-direction: column; }
.val-addr { font-size: 10.5px; color: var(--muted); }
.val-num { font-size: 13.5px; font-weight: 600; word-break: break-all; }
</style>
