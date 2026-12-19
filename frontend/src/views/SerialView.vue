<template>
  <div class="split">
    <div class="side col">
      <div class="card">
        <div class="card-head">
          <span>串口设置</span>
          <span class="spacer"></span>
          <span class="badge" :class="st.connected ? 'ok' : ''">{{ st.connected ? '已打开' : '未打开' }}</span>
        </div>
        <div class="card-body col">
          <div class="field">
            <label>串口</label>
            <div class="row">
              <select v-model="form.port" class="select grow" :disabled="st.connected">
                <option value="" disabled>选择串口</option>
                <option v-for="p in ports" :key="p.device" :value="p.device">{{ p.device }} — {{ p.description }}</option>
                <option v-if="form.port && !ports.some((p) => p.device === form.port)" :value="form.port">{{ form.port }}</option>
              </select>
              <button class="btn sm" title="刷新串口列表" @click="loadPorts">刷新</button>
            </div>
          </div>
          <div class="form-grid">
            <div class="field">
              <label>波特率</label>
              <select v-model.number="form.baudrate" class="select" :disabled="st.connected">
                <option v-for="b in bauds" :key="b" :value="b">{{ b }}</option>
              </select>
            </div>
            <div class="field">
              <label>数据位</label>
              <select v-model.number="form.bytesize" class="select" :disabled="st.connected"><option v-for="b in [8,7,6,5]" :key="b" :value="b">{{ b }}</option></select>
            </div>
            <div class="field">
              <label>校验位</label>
              <select v-model="form.parity" class="select" :disabled="st.connected"><option v-for="p in ['N','E','O','M','S']" :key="p" :value="p">{{ p }}</option></select>
            </div>
            <div class="field">
              <label>停止位</label>
              <select v-model.number="form.stopbits" class="select" :disabled="st.connected"><option v-for="s in [1,1.5,2]" :key="s" :value="s">{{ s }}</option></select>
            </div>
            <div class="field">
              <label>文本编码</label>
              <select v-model="form.encoding" class="select" :disabled="st.connected">
                <option v-for="e in ['utf-8','gbk','gb18030','ascii','latin1']" :key="e" :value="e">{{ e }}</option>
              </select>
            </div>
          </div>
          <button v-if="!st.connected" class="btn primary block" :disabled="busy || !form.port" @click="doConnect">{{ busy ? '打开中…' : '打开串口' }}</button>
          <button v-else class="btn danger block" @click="doDisconnect">关闭串口</button>
          <div v-if="st.connected" class="row small muted">
            <span>TX <b class="mono">{{ stats.tx }}</b> B</span>
            <span>RX <b class="mono">{{ stats.rx }}</b> B</span>
            <span class="spacer"></span>
            <span class="mono">{{ st.meta?.port }} {{ st.meta?.baudrate }} {{ st.meta?.bytesize }}{{ st.meta?.parity }}{{ st.meta?.stopbits }}</span>
          </div>
          <div class="small muted">收到数据会通过实时流推送到右上角接收区。</div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">发送</div>
        <div class="card-body col">
          <textarea v-model="tx.text" class="textarea mono" rows="3" placeholder="要发送的内容；HEX 模式示例：01 03 00 00 00 0A C5 CD" @keyup.ctrl.enter="doSend"></textarea>
          <div class="row wrap">
            <label class="check"><input type="checkbox" v-model="tx.hex" /> HEX 发送</label>
            <label class="check"><input type="checkbox" v-model="tx.newline" :disabled="tx.hex" /> 追加 CRLF</label>
            <span class="spacer"></span>
            <button class="btn primary" :disabled="!st.connected || !tx.text" @click="doSend">发送</button>
          </div>
          <div class="row wrap">
            <label class="check"><input type="checkbox" v-model="tx.repeat" @change="toggleRepeat" /> 循环发送</label>
            <input v-model.number="tx.interval" class="input sm" style="width: 84px" type="number" min="50" step="50" @change="restartRepeat" />
            <span class="small muted">ms</span>
            <span class="spacer"></span>
            <span v-if="tx.repeat" class="badge warn">已发送 {{ tx.count }} 次</span>
          </div>
        </div>
      </div>
    </div>

    <div class="main-col">
      <div class="card">
        <div class="card-head">
          <span>接收区</span>
          <span class="badge">{{ rxBytes }} B</span>
          <span class="spacer"></span>
          <div class="seg">
            <button :class="{ active: rxMode === 'text' }" @click="rxMode = 'text'">文本</button>
            <button :class="{ active: rxMode === 'hex' }" @click="rxMode = 'hex'">HEX</button>
          </div>
          <label class="check"><input type="checkbox" v-model="rxAutoScroll" /> 自动滚动</label>
          <label class="check"><input type="checkbox" v-model="rxPause" /> 暂停刷新</label>
          <button class="btn sm" @click="clearRx">清空</button>
          <button class="btn sm" @click="saveRx">导出</button>
        </div>
        <div class="card-body flush">
          <div ref="rxEl" class="term" style="height: 66vh; border-radius: 0">{{ rxView }}</div>
          <div class="rx-foot">
            <span class="small muted">支持 HEX / 文本查看；文本按「{{ form.encoding }}」解码，不可打印字符以 · 显示</span>
            <span class="spacer"></span>
            <span class="small muted">RX {{ stats.rx }} B · TX {{ stats.tx }} B</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onActivated, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import api from '../api'
import { toast, refreshConn } from '../store'

const bauds = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600, 115200, 230400, 460800, 921600]
const ports = ref([])
const form = reactive({ port: '', baudrate: 115200, bytesize: 8, parity: 'N', stopbits: 1, encoding: 'utf-8' })
const st = reactive({ connected: false, meta: {}, stats: {} })
const stats = reactive({ tx: 0, rx: 0 })
const busy = ref(false)
const tx = reactive({ text: '', hex: false, newline: false, repeat: false, interval: 1000, count: 0 })
const rxChunks = ref([])        // { hex, text } 分段，text 在渲染时按当前编码解码
const rxBytes = ref(0)
const rxMode = ref('text')
const rxAutoScroll = ref(true)
const rxPause = ref(false)
const rxEl = ref(null)
let ws = null
let repeatTimer = null
let reconnectTimer = null
let decoder = null
let pendingBytes = []

const rxView = computed(() => {
  const chunks = rxChunks.value
  if (!chunks.length) return ''
  if (rxMode.value === 'hex') return chunks.map((c) => c.hex).join(' ')
  let out = ''
  for (const c of chunks) {
    try {
      const bytes = new Uint8Array(c.raw)
      out += new TextDecoder(form.encoding, { fatal: false }).decode(bytes)
    } catch {
      out += c.text
    }
  }
  return out.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g, '·')
})

watch(rxChunks, async () => {
  if (rxPause.value || !rxAutoScroll.value) return
  await nextTick()
  const el = rxEl.value
  if (el) el.scrollTop = el.scrollHeight
}, { deep: true })

function hexOf(bytes) {
  return Array.from(bytes).map((b) => b.toString(16).toUpperCase().padStart(2, '0')).join(' ')
}

function decodeText(bytes) {
  try { return new TextDecoder(form.encoding).decode(new Uint8Array(bytes)) } catch { return '' }
}

function appendRx(bytes) {
  const arr = Array.from(bytes)
  if (!arr.length) return
  rxBytes.value += arr.length
  // 合并最后一块以降低渲染碎片（同一帧内到达的数据）
  const last = rxChunks.value[rxChunks.value.length - 1]
  const hex = hexOf(arr)
  const text = decodeText(arr)
  if (last && last.raw.length < 4096 && Date.now() - last.ts < 60) {
    const merged = new Uint8Array(last.raw.length + arr.length)
    merged.set(last.raw, 0); merged.set(arr, last.raw.length)
    rxChunks.value[rxChunks.value.length - 1] = { raw: merged, hex: last.hex + ' ' + hex, text: last.text + text, ts: Date.now() }
  } else {
    rxChunks.value.push({ raw: new Uint8Array(arr), hex, text, ts: Date.now() })
  }
  if (rxChunks.value.length > 3000) {
    const removed = rxChunks.value.splice(0, 1000)
    rxBytes.value -= removed.reduce((a, c) => a + c.raw.length, 0)
  }
}

function clearRx() {
  rxChunks.value = []
  rxBytes.value = 0
}

function saveRx() {
  const blob = new Blob([rxView.value], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `serial-rx-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.txt`
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 3000)
}

// ---------------- WebSocket 流 ----------------
function connectStream() {
  if (ws && (ws.readyState === 0 || ws.readyState === 1)) return
  try {
    const sock = new WebSocket(api.serial.streamUrl())
    sock.binaryType = 'arraybuffer'
    ws = sock
    sock.onmessage = (ev) => {
      if (typeof ev.data === 'string') {
        try {
          const m = JSON.parse(ev.data)
          if (m.type === 'closed') { toast(m.message || '串口已断开', 'err'); syncStatus() }
        } catch { /* ignore */ }
        return
      }
      if (ev.data instanceof ArrayBuffer) appendRx(new Uint8Array(ev.data))
    }
    sock.onclose = () => {
      if (ws === sock) ws = null
      if (reconnectTimer) clearTimeout(reconnectTimer)
      reconnectTimer = setTimeout(connectStream, 1500)
    }
    sock.onerror = () => {}
  } catch { /* ignore */ }
}

function closeStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null }
  if (ws) { try { ws.onclose = null; ws.close() } catch { /* ignore */ } ws = null }
}

// ---------------- 串口操作 ----------------
async function loadPorts() {
  try {
    const r = await api.serial.ports()
    ports.value = r.ports || []
    if (!form.port && ports.value.length) form.port = ports.value[0].device
  } catch { /* ignore */ }
}

async function doConnect() {
  if (!form.port) return toast('请选择串口', 'err')
  busy.value = true
  try {
    const payload = { ...form, baudrate: Number(form.baudrate), bytesize: Number(form.bytesize), stopbits: Number(form.stopbits) }
    const r = await api.serial.connect(payload)
    Object.assign(st, r)
    st.connected = true
    toast(`串口 ${form.port} 已打开`, 'ok')
    try { await api.serial.setEncoding(form.encoding) } catch { /* ignore */ }
    syncStatus()
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
  finally { busy.value = false }
}

async function doDisconnect() {
  stopRepeat()
  try {
    await api.serial.disconnect()
    st.connected = false
    toast('串口已关闭')
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
}

async function doSend() {
  if (!tx.text) return
  try {
    const r = await api.serial.send({ text: tx.text, hex: tx.hex, newline: tx.newline })
    if (tx.repeat) tx.count += 1
    syncStatus()
    return r
  } catch (e) {
    toast(e.message, 'err')
    if (tx.repeat) { tx.repeat = false; stopRepeat() }
  }
}

function toggleRepeat() {
  if (tx.repeat) {
    if (!st.connected) { tx.repeat = false; return toast('请先打开串口', 'err') }
    if (!tx.text) { tx.repeat = false; return toast('请填写发送内容', 'err') }
    tx.count = 0
    doSend()
    restartRepeat()
  } else stopRepeat()
}

function restartRepeat() {
  if (repeatTimer) clearInterval(repeatTimer)
  if (!tx.repeat) return
  const ms = Math.max(50, Number(tx.interval) || 1000)
  repeatTimer = setInterval(doSend, ms)
}

function stopRepeat() {
  if (repeatTimer) { clearInterval(repeatTimer); repeatTimer = null }
}

async function syncStatus() {
  try {
    const r = await api.serial.status()
    st.connected = !!r.connected
    st.meta = r.meta || {}
    stats.tx = r.stats?.tx || 0
    stats.rx = r.stats?.rx || 0
    if (!r.connected) { stopRepeat(); tx.repeat = false }
  } catch { /* ignore */ }
}

watch(() => form.encoding, async (enc) => {
  if (st.connected) {
    try { await api.serial.setEncoding(enc) } catch { /* ignore */ }
  }
})

let pollTimer = null
onMounted(async () => {
  connectStream()
  await loadPorts()
  await syncStatus()
  pollTimer = setInterval(syncStatus, 2000)
})
onActivated(() => { connectStream(); syncStatus() })
onBeforeUnmount(() => {
  closeStream()
  stopRepeat()
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<style scoped>
.rx-foot { display: flex; align-items: center; gap: 8px; padding: 6px 12px; border-top: 1px solid var(--border); }
.term { border: 0 !important; }
</style>
