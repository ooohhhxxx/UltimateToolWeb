<template>
  <div class="col">
    <div class="card">
      <div class="card-head">
        <span>请求</span>
        <span class="spacer"></span>
        <select class="select sm" style="width: 220px" @change="applyTemplate($event.target.value)">
          <option value="">应用模板…</option>
          <option v-for="t in templates" :key="t.id" :value="t.id">{{ t.name }}</option>
        </select>
      </div>
      <div class="card-body col">
        <div class="row wrap">
          <select v-model="req.method" class="select" style="width: 100px">
            <option v-for="m in methods" :key="m" :value="m">{{ m }}</option>
          </select>
          <input v-model.trim="req.url" class="input mono grow" style="min-width: 260px" placeholder="http://10.0.0.8:8080/rcs/rtas/api/... 或输入主机后拼接路径" @keyup.enter="send" />
          <button class="btn primary" :disabled="sending" @click="send">{{ sending ? '发送中…' : '发送' }}</button>
          <button class="btn" @click="saveForm">保存设置</button>
        </div>
        <div class="row wrap">
          <span class="muted small">快速拼接：</span>
          <input v-model.trim="form.host" class="input sm mono" style="width: 210px" placeholder="主机，如 https://10.0.0.8:8080" />
          <input v-model.trim="quickPath" class="input sm mono grow" style="min-width: 160px" placeholder="/rcs/rtas/api/robot/controller/task/submit" @keyup.enter="composeUrl" />
          <button class="btn sm" @click="composeUrl">填入 URL</button>
        </div>
        <div class="row wrap">
          <label class="check"><input type="checkbox" v-model="req.insecure" /> 跳过证书校验（自签名 HTTPS）</label>
          <label class="check"><input type="checkbox" v-model="req.auto_request_id" /> 自动 X-lr-request-id</label>
          <label class="check"><input type="checkbox" v-model="req.save_history" /> 保存历史</label>
          <span class="spacer"></span>
          <span class="muted small">超时(s)</span>
          <input v-model="req.timeout" class="input sm" style="width: 70px" type="number" min="0.5" max="120" step="0.5" />
        </div>
        <div class="grid" style="grid-template-columns: 1fr 1fr">
          <div class="field">
            <label>请求头（每行一个 Key: Value，或 JSON 对象）</label>
            <textarea v-model="req.headersText" class="textarea mono" rows="4" spellcheck="false" placeholder="Content-Type: application/json&#10;X-lr-version: 4.1"></textarea>
          </div>
          <div class="field">
            <label>请求体（JSON / 文本，GET 时忽略）</label>
            <textarea v-model="req.body" class="textarea mono" rows="4" spellcheck="false" placeholder='{"reqCode":"REQ-001"}'></textarea>
          </div>
        </div>
        <div v-if="reqError" class="alert err">{{ reqError }}</div>
      </div>
    </div>

    <div v-if="resp" class="card">
      <div class="card-head">
        <span>响应</span>
        <span v-if="resp.ok" class="badge" :class="resp.status >= 200 && resp.status < 300 ? 'ok' : resp.status >= 400 ? 'err' : 'warn'">HTTP {{ resp.status }} {{ resp.reason }}</span>
        <span v-else class="badge err">请求失败</span>
        <span v-if="resp.elapsed_ms !== undefined" class="badge">{{ resp.elapsed_ms }} ms</span>
        <span v-if="resp.body_bytes !== undefined" class="badge">{{ resp.body_bytes }} B</span>
        <span v-if="resp.request_id" class="badge accent mono" title="X-lr-request-id">rid {{ resp.request_id }}</span>
        <span v-if="resp.binary" class="badge warn">二进制 HEX</span>
        <span v-if="resp.truncated" class="badge warn">已截断 200KB</span>
        <span class="spacer"></span>
        <button class="btn xs" @click="copyResp">复制响应体</button>
      </div>
      <div class="card-body col">
        <div v-if="!resp.ok" class="alert err">{{ resp.error }}</div>
        <template v-else>
          <div class="tabs" style="margin: -4px -14px 0; background: transparent">
            <button class="tab" :class="{ active: respTab === 'body' }" @click="respTab = 'body'">响应体</button>
            <button class="tab" :class="{ active: respTab === 'headers' }" @click="respTab = 'headers'">响应头</button>
            <span class="spacer"></span>
            <label v-if="!resp.binary" class="check" style="padding: 4px 8px"><input type="checkbox" v-model="pretty" /> 格式化 JSON</label>
          </div>
          <div v-if="respTab === 'body'">
            <pre v-if="!resp.binary" class="code" style="max-height: 42vh">{{ bodyShown }}</pre>
            <div v-else class="logbox" style="max-height: 42vh">{{ resp.body }}</div>
          </div>
          <div v-else class="table-wrap">
            <table class="table compact">
              <tbody>
                <tr v-for="(v, k) in resp.headers" :key="k"><td class="mono muted" style="width: 220px">{{ k }}</td><td class="mono">{{ Array.isArray(v) ? v.join(', ') : v }}</td></tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <span>请求历史</span>
        <span class="muted small">{{ history.length }}</span>
        <span class="spacer"></span>
        <button class="btn xs" @click="loadHistory">刷新</button>
        <button class="btn xs danger" :disabled="!history.length" @click="clearHistory">清空历史</button>
      </div>
      <div class="card-body flush">
        <div class="table-wrap" style="max-height: 300px">
          <table class="table compact">
            <thead><tr><th>时间</th><th>结果</th><th>方法</th><th>URL</th><th class="num">耗时</th><th></th></tr></thead>
            <tbody>
              <tr v-for="h in history" :key="h.id">
                <td class="small muted">{{ fmtTime(h.ts) }}</td>
                <td><span class="badge" :class="h.ok ? (h.status >= 400 ? 'warn' : 'ok') : 'err'">{{ h.ok ? h.status : '失败' }}</span></td>
                <td><span class="badge accent">{{ h.method }}</span></td>
                <td class="mono small" style="max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ h.url }}</td>
                <td class="num small">{{ h.duration_ms }} ms</td>
                <td><button class="btn xs" @click="openHistory(h)">详情</button></td>
              </tr>
              <tr v-if="!history.length"><td colspan="6"><div class="empty">暂无请求历史</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- 历史详情 -->
    <div v-if="detail" class="modal-mask" @click.self="detail = null">
      <div class="modal">
        <div class="modal-head">
          <span class="badge accent">{{ detail.method }}</span>
          <span class="mono grow" style="overflow: hidden; text-overflow: ellipsis">{{ detail.url }}</span>
          <span class="badge" :class="detail.ok ? 'ok' : 'err'">{{ detail.ok ? detail.status : '失败' }}</span>
          <button class="icon-btn" @click="detail = null">×</button>
        </div>
        <div class="modal-body col">
          <div v-if="detail.error" class="alert err">{{ detail.error }}</div>
          <div>
            <div class="small muted mb8">请求头</div>
            <pre class="code">{{ JSON.stringify(detail.req_headers || {}, null, 2) }}</pre>
          </div>
          <div>
            <div class="small muted mb8">请求体</div>
            <pre class="code">{{ detail.req_body || '（空）' }}</pre>
          </div>
          <div>
            <div class="small muted mb8">响应体</div>
            <div v-if="detail.binary" class="logbox" style="max-height: 260px">{{ detail.resp_body }}</div>
            <pre v-else class="code" style="max-height: 260px">{{ detail.resp_body || '（空）' }}</pre>
          </div>
        </div>
        <div class="modal-foot">
          <button class="btn" @click="reuseHistory(detail)">回填到请求</button>
          <button class="btn primary" @click="detail = null">关闭</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import api from '../api'
import { toast, fmtTime } from '../store'

const methods = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']
const templates = ref([])
const history = ref([])
const form = reactive({ host: '', insecure: false, auto_request_id: true, base_path: '' })
const quickPath = ref('/rcs/rtas/api/robot/controller/task/submit')
const req = reactive({
  method: 'POST', url: '', headersText: 'Content-Type: application/json',
  body: '', insecure: true, auto_request_id: true, save_history: true, timeout: 10,
})
const sending = ref(false)
const reqError = ref('')
const resp = ref(null)
const respTab = ref('body')
const pretty = ref(true)
const detail = ref(null)

const bodyShown = computed(() => {
  const b = resp.value?.body ?? ''
  if (!pretty.value) return b
  try { return JSON.stringify(JSON.parse(b), null, 2) } catch { return b }
})

function parseHeaders(text) {
  const s = (text || '').trim()
  if (!s) return {}
  if (s.startsWith('{')) {
    const obj = JSON.parse(s)
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) throw new Error('请求头 JSON 必须是对象')
    const out = {}
    for (const [k, v] of Object.entries(obj)) out[k] = String(v)
    return out
  }
  const out = {}
  for (const line of s.split(/\r?\n/)) {
    const t = line.trim()
    if (!t) continue
    const i = t.indexOf(':')
    if (i <= 0) throw new Error(`请求头格式不正确：${line}`)
    out[t.slice(0, i).trim()] = t.slice(i + 1).trim()
  }
  return out
}

function composeUrl() {
  if (!form.host) return toast('请先填写主机', 'err')
  const host = form.host.replace(/\/+$/, '')
  let path = quickPath.value || '/'
  if (!path.startsWith('/')) path = '/' + path
  req.url = host + path
}

async function send() {
  reqError.value = ''
  if (!req.url) { reqError.value = '请输入请求 URL'; return }
  let headers
  try { headers = parseHeaders(req.headersText) } catch (e) { reqError.value = e.message; return }
  sending.value = true
  try {
    const d = await api.http.send({
      method: req.method, url: req.url, headers, body: req.body,
      timeout: Number(req.timeout) || 10, insecure: !!req.insecure,
      auto_request_id: !!req.auto_request_id, save_history: !!req.save_history,
    })
    if (d._httpStatus === 400 && d.ok === false && !d.status) {
      reqError.value = d.error || '请求参数不正确'
      return
    }
    resp.value = d
    respTab.value = d.ok ? 'body' : 'body'
    if (d.ok) toast(`HTTP ${d.status} · ${d.elapsed_ms} ms`, d.status < 400 ? 'ok' : '')
    else toast(d.error || '请求失败', 'err')
    if (req.save_history) loadHistory()
  } catch (e) {
    reqError.value = e.message
  } finally {
    sending.value = false
  }
}

async function copyResp() {
  if (!resp.value) return
  try {
    await navigator.clipboard.writeText(resp.value.ok ? (resp.value.body || '') : (resp.value.error || ''))
    toast('已复制', 'ok')
  } catch { toast('复制失败，请手动选择文本', 'err') }
}

async function loadTemplates() {
  try {
    const r = await api.http.templates()
    templates.value = r.templates || []
  } catch { /* ignore */ }
}

function applyTemplate(id) {
  const t = templates.value.find((x) => x.id === id)
  if (!t) return
  req.method = t.method
  const host = (form.host || 'http://127.0.0.1:8080').replace(/\/+$/, '')
  req.url = host + (t.basePath || '') + (t.path || '')
  req.headersText = JSON.stringify(t.headers || {}, null, 2)
  req.body = t.bodyText || ''
  if (typeof t.insecureDefault === 'boolean') req.insecure = t.insecureDefault
  if (typeof t.autoRequestId === 'boolean') req.auto_request_id = t.autoRequestId
  resp.value = null
  reqError.value = ''
  toast(`已应用模板：${t.name}`)
}

async function loadSettings() {
  try {
    const r = await api.http.getSettings()
    Object.assign(form, r.form || {})
    if (form.auto_request_id !== undefined) req.auto_request_id = form.auto_request_id
    if (form.insecure !== undefined) req.insecure = form.insecure
  } catch { /* ignore */ }
}

async function saveForm() {
  try {
    await api.http.saveSettings({
      host: form.host, insecure: req.insecure, auto_request_id: req.auto_request_id, timeout: Number(req.timeout) || 10,
    })
    toast('HTTP 调试设置已保存', 'ok')
  } catch (e) { toast(e.message, 'err') }
}

async function loadHistory() {
  try {
    const r = await api.http.history(30)
    history.value = r.items || []
  } catch { /* ignore */ }
}

async function openHistory(h) {
  try {
    detail.value = await api.http.historyDetail(h.id)
  } catch (e) { toast(e.message, 'err') }
}

function reuseHistory(d) {
  req.method = d.method || 'GET'
  req.url = d.url || ''
  req.headersText = JSON.stringify(d.req_headers || {}, null, 2)
  req.body = d.req_body || ''
  detail.value = null
  toast('已回填到请求')
}

async function clearHistory() {
  if (!confirm('清空全部 HTTP 请求历史？')) return
  try {
    await api.http.clearHistory()
    history.value = []
    toast('历史已清空')
  } catch (e) { toast(e.message, 'err') }
}

onMounted(async () => {
  await loadSettings()
  await loadTemplates()
  await loadHistory()
  if (!form.host) form.host = ''
})
onActivated(loadHistory)
</script>
