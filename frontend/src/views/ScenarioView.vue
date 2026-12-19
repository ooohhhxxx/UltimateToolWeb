<template>
  <div class="split">
    <!-- 左侧：场景列表 -->
    <div class="side col">
      <div class="card">
        <div class="card-head">
          <span>我的场景</span>
          <span class="spacer"></span>
          <button class="btn xs primary" @click="newScenario">＋ 新建</button>
        </div>
        <div class="card-body flush">
          <div v-if="!scenarios.length" class="empty"><b>暂无场景</b>点击「新建」编排第一个检查流程</div>
          <div v-for="s in scenarios" :key="s.id" class="sc-item" :class="{ active: cur.id === s.id }" @click="openScenario(s.id)">
            <div class="grow">
              <div class="row"><b>{{ s.name || '未命名' }}</b></div>
              <div class="small muted">{{ s.steps_count }} 步 · {{ fmtTime(s.updated_at) }}</div>
            </div>
            <button class="icon-btn" title="删除场景" @click.stop="deleteScenario(s)">
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 6h12M8 6V4h4v2M6 6l1 10h6l1-10"/></svg>
            </button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">运行历史 <span class="spacer"></span><button class="btn xs" @click="loadRuns">刷新</button></div>
        <div class="card-body flush">
          <div v-if="!runs.length" class="empty">暂无运行记录</div>
          <div v-for="r in runs" :key="r.id" class="sc-item" @click="showRun(r.id)">
            <div class="grow">
              <div class="row">
                <span class="badge" :class="verdictClass(r.verdict)">{{ verdictText(r.verdict) }}</span>
                <b class="ellipsis">{{ r.name || '未命名' }}</b>
              </div>
              <div class="small muted">{{ fmtTime(r.started) }} · {{ r.duration_ms }} ms · {{ r.passed }}/{{ r.total }} 通过</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 右侧：编辑器 + 运行结果 -->
    <div class="main-col col">
      <div v-if="typesInfo.readonly" class="alert warn">当前为只读模式：运行包含写入类步骤（Modbus 写 / S7 写 / 串口收发 / HTTP 请求）会被拦截。</div>

      <div class="card">
        <div class="card-head">
          <span>{{ cur.id ? '编辑场景' : '新建场景' }}</span>
          <span class="spacer"></span>
          <span class="muted small">{{ cur.steps.length }} / {{ typesInfo.max_steps || 50 }} 步</span>
          <button class="btn sm" @click="saveScenario" :disabled="saving">{{ saving ? '保存中…' : '保存' }}</button>
          <button class="btn sm primary" @click="runScenario" :disabled="running || !cur.steps.length">{{ running ? '运行中…' : '▶ 运行' }}</button>
          <button v-if="running" class="btn sm danger" @click="stopScenario">■ 停止</button>
        </div>
        <div class="card-body col">
          <div class="form-grid">
            <div class="field"><label>场景名称</label><input v-model.trim="cur.name" class="input" placeholder="如：产线交换机巡检" /></div>
            <div class="field" style="grid-column: span 2"><label>说明（可选）</label><input v-model.trim="cur.description" class="input" placeholder="这个场景检查什么" /></div>
          </div>

          <div class="row wrap">
            <span class="muted small">添加步骤：</span>
            <button v-for="t in typesInfo.types" :key="t.key" class="btn sm" @click="addStep(t.key)">＋ {{ t.label }}</button>
          </div>

          <div v-if="!cur.steps.length" class="empty card" style="border-style: dashed">
            <b>还没有步骤</b>点上面的按钮添加 SSH / Modbus / S7 / 串口 / HTTP / 等待 步骤
          </div>

          <div v-for="(st, i) in cur.steps" :key="st._key" class="step-card">
            <div class="step-head">
              <span class="step-idx">{{ i + 1 }}</span>
              <select v-model="st.type" class="select sm" style="width: 140px" @change="resetParams(st)">
                <option v-for="t in typesInfo.types" :key="t.key" :value="t.key">{{ t.label }}</option>
              </select>
              <input v-model.trim="st.name" class="input sm grow" :placeholder="typeLabel(st.type)" />
              <label class="check small"><input type="checkbox" v-model="st.continue_on_fail" /> 失败继续</label>
              <button class="icon-btn" title="上移" :disabled="i === 0" @click="moveStep(i, -1)">↑</button>
              <button class="icon-btn" title="下移" :disabled="i === cur.steps.length - 1" @click="moveStep(i, 1)">↓</button>
              <button class="icon-btn" title="复制" @click="dupStep(i)">⧉</button>
              <button class="icon-btn" title="删除" @click="cur.steps.splice(i, 1)">✕</button>
            </div>
            <div class="step-body">
              <div class="form-grid">
                <div v-for="f in paramDefs(st.type)" :key="f.key" class="field" :style="f.wide ? 'grid-column: span 2' : ''">
                  <label>{{ f.label }}</label>
                  <select v-if="f.kind === 'select'" v-model="st.params[f.key]" class="select sm">
                    <option v-for="o in f.options" :key="o.value" :value="o.value">{{ o.label }}</option>
                  </select>
                  <label v-else-if="f.kind === 'check'" class="check"><input type="checkbox" v-model="st.params[f.key]" /> {{ f.label }}</label>
                  <textarea v-else-if="f.kind === 'textarea'" v-model="st.params[f.key]" class="textarea mono" rows="2" spellcheck="false" :placeholder="f.placeholder || ''"></textarea>
                  <input v-else v-model="st.params[f.key]" class="input sm mono" :type="f.kind === 'number' ? 'number' : 'text'" :placeholder="f.placeholder || ''" />
                </div>
                <div class="field">
                  <label>超时(s)</label>
                  <input v-model.number="st.timeout" class="input sm" type="number" min="1" max="120" />
                </div>
                <div class="field">
                  <label>重试次数</label>
                  <input v-model.number="st.retries" class="input sm" type="number" min="0" max="5" />
                </div>
                <div class="field">
                  <label>保存为变量（可选）</label>
                  <input v-model.trim="st.save_as" class="input sm mono" placeholder="如 greeting，后续用 ${greeting}" />
                </div>
              </div>
              <div class="expect-row">
                <span class="small muted">断言（可选）</span>
                <select v-model="st.expect.op" class="select sm" style="width: 130px">
                  <option value="">不校验</option>
                  <option v-for="op in expectOps" :key="op.value" :value="op.value">{{ op.label }}</option>
                </select>
                <template v-if="st.expect.op && !['truthy', 'empty'].includes(st.expect.op)">
                  <input v-model="st.expect.value" class="input sm mono" style="width: 170px" placeholder="期望值 / 关键字 / 正则" />
                </template>
                <template v-if="st.expect.op === 'between'">
                  <span class="small muted">~</span>
                  <input v-model="st.expect.value2" class="input sm mono" style="width: 90px" placeholder="上限" />
                </template>
              </div>
              <div v-if="stepState(i)" class="step-state">
                <span class="badge" :class="statusClass(stepState(i).status)">{{ statusText(stepState(i).status) }}</span>
                <span v-if="stepState(i).subject" class="mono small">取值：{{ stepState(i).subject }}</span>
                <span v-if="stepState(i).error" class="small" style="color: var(--err)">{{ stepState(i).error }}</span>
                <span v-if="stepState(i).duration_ms !== undefined" class="small muted">{{ stepState(i).duration_ms }} ms</span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 运行结果 -->
      <div v-if="runData" class="card">
        <div class="card-head">
          <span>运行结果</span>
          <span class="badge" :class="verdictClass(runData.verdict)">{{ verdictText(runData.verdict) }}</span>
          <span class="badge">{{ runData.passed }} 通过 / {{ runData.failed }} 失败 / 共 {{ runData.total }}</span>
          <span class="badge">{{ runData.duration_ms }} ms</span>
          <span class="spacer"></span>
          <button class="btn xs" @click="openReport(runData.id)" :disabled="runData.verdict === 'running'">导出报告</button>
        </div>
        <div class="card-body col">
          <div v-for="s in runData.steps" :key="s.idx" class="run-step">
            <div class="row wrap">
              <span class="step-idx">{{ s.idx + 1 }}</span>
              <span class="badge" :class="statusClass(s.status)">{{ statusText(s.status) }}</span>
              <b>{{ s.name }}</b>
              <span class="badge">{{ s.type }}</span>
              <span class="small muted">{{ s.duration_ms }} ms</span>
              <span v-if="s.attempts > 1" class="badge warn">重试 {{ s.attempts - 1 }} 次</span>
            </div>
            <div v-if="s.subject" class="small mono run-subject">取值：{{ s.subject }}</div>
            <div v-if="s.error" class="small" style="color: var(--err)">✗ {{ s.error }}</div>
            <div v-if="s.kb && s.kb.length" class="kb-list">
              <div v-for="k in s.kb" :key="k.id" class="kb-item">
                <b>诊断：{{ k.title }}</b>
                <div class="small"><span class="muted">可能原因：</span>{{ k.cause }}</div>
                <div class="small"><span class="muted">处置建议：</span>{{ k.remedy }}</div>
              </div>
            </div>
          </div>
          <div v-if="runData.variables && Object.keys(runData.variables).length" class="small muted">
            变量：<span v-for="(v, k) in runData.variables" :key="k" class="badge mono" style="margin-right: 4px">{{ k }} = {{ v }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 报告弹窗 -->
    <div v-if="report.open" class="modal-mask" @click.self="report.open = false">
      <div class="modal">
        <div class="modal-head"><span>场景运行报告</span><span class="spacer"></span><button class="icon-btn" @click="report.open = false">×</button></div>
        <div class="modal-body"><pre class="code" style="white-space: pre-wrap">{{ report.markdown }}</pre></div>
        <div class="modal-foot">
          <button class="btn" @click="report.open = false">关闭</button>
          <button class="btn" @click="copyReport">复制</button>
          <button class="btn primary" @click="downloadReport">下载 Markdown</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import api from '../api'
import { toast, fmtTime, refreshConn } from '../store'

const expectOps = [
  { value: 'eq', label: '等于' }, { value: 'ne', label: '不等于' },
  { value: 'contains', label: '包含' }, { value: 'not_contains', label: '不包含' },
  { value: 'regex', label: '匹配正则' }, { value: 'gt', label: '大于' }, { value: 'lt', label: '小于' },
  { value: 'ge', label: '≥' }, { value: 'le', label: '≤' }, { value: 'between', label: '介于' },
  { value: 'truthy', label: '非空' }, { value: 'empty', label: '为空' },
]

const typesInfo = reactive({ types: [], max_steps: 50, readonly: false, conn: {} })
const scenarios = ref([])
const runs = ref([])
const cur = reactive({ id: '', name: '', description: '', steps: [] })
const saving = ref(false)
const running = ref(false)
const runData = ref(null)
const report = reactive({ open: false, markdown: '', filename: '' })
let keySeq = 0
let pollTimer = null

// ---------- 步骤参数定义 ----------
function paramDefs(type) {
  switch (type) {
    case 'ssh_exec':
      return [
        { key: 'cmd', label: '命令', kind: 'textarea', wide: true, placeholder: '如 df -h 或 systemctl status sshd；可用 ${变量}' },
        { key: 'sid', label: '会话 ID（留空用当前激活会话）', kind: 'text', placeholder: '' },
      ]
    case 'modbus_read':
      return [
        { key: 'kind', label: '类型', kind: 'select', options: [{ value: 'holding', label: '保持寄存器' }, { value: 'input', label: '输入寄存器' }, { value: 'coil', label: '线圈' }, { value: 'discrete', label: '离散输入' }] },
        { key: 'addr', label: '起始地址', kind: 'number' },
        { key: 'count', label: '数量', kind: 'number' },
        { key: 'unit_id', label: '从站号', kind: 'number' },
      ]
    case 'modbus_write':
      return [
        { key: 'kind', label: '类型', kind: 'select', options: [{ value: 'holding', label: '保持寄存器' }, { value: 'coil', label: '线圈' }] },
        { key: 'addr', label: '地址', kind: 'number' },
        { key: 'value', label: '写入值', kind: 'text' },
        { key: 'unit_id', label: '从站号', kind: 'number' },
      ]
    case 's7_read':
      return [
        { key: 'address', label: '地址', kind: 'text', wide: true, placeholder: 'DB1.DBW0 / M0.0 / I0.0' },
        { key: 'count', label: '数量', kind: 'number' },
        { key: 'vtype', label: '类型', kind: 'select', options: ['AUTO', 'BOOL', 'BYTE', 'WORD', 'INT', 'DWORD', 'DINT', 'REAL'].map((v) => ({ value: v, label: v })) },
      ]
    case 's7_write':
      return [
        { key: 'address', label: '地址', kind: 'text', wide: true, placeholder: 'DB1.DBW0' },
        { key: 'value', label: '写入值', kind: 'text' },
        { key: 'vtype', label: '类型', kind: 'select', options: ['AUTO', 'BOOL', 'BYTE', 'WORD', 'INT', 'DWORD', 'DINT', 'REAL'].map((v) => ({ value: v, label: v })) },
        { key: 'count', label: '数量', kind: 'number' },
      ]
    case 'serial_exchange':
      return [
        { key: 'data', label: '发送内容', kind: 'textarea', wide: true, placeholder: '文本或 HEX（如 01 03 00 00 00 0A C5 CD）' },
        { key: 'hex', label: 'HEX 发送', kind: 'check' },
        { key: 'wait_ms', label: '等待回复(ms)', kind: 'number' },
      ]
    case 'http_get':
      return [
        { key: 'url', label: 'URL', kind: 'text', wide: true, placeholder: 'http://10.0.0.8:8080/health' },
        { key: 'insecure', label: '跳过证书校验', kind: 'check' },
      ]
    case 'http_request':
      return [
        { key: 'method', label: '方法', kind: 'select', options: ['GET', 'POST', 'PUT', 'DELETE', 'PATCH'].map((m) => ({ value: m, label: m })) },
        { key: 'url', label: 'URL', kind: 'text', wide: true, placeholder: 'http://10.0.0.8:8080/rcs/rtas/api/...' },
        { key: 'body', label: '请求体', kind: 'textarea', wide: true, placeholder: '{"reqCode":"REQ-001"}' },
        { key: 'insecure', label: '跳过证书校验', kind: 'check' },
        { key: 'auto_request_id', label: '自动 request-id', kind: 'check' },
      ]
    case 'wait':
      return [{ key: 'ms', label: '等待毫秒', kind: 'number' }]
    default:
      return []
  }
}

function defaultParams(type) {
  switch (type) {
    case 'ssh_exec': return { cmd: '', sid: '' }
    case 'modbus_read': return { kind: 'holding', addr: 0, count: 1, unit_id: 1 }
    case 'modbus_write': return { kind: 'holding', addr: 0, value: '', unit_id: 1 }
    case 's7_read': return { address: 'DB1.DBW0', count: 1, vtype: 'AUTO' }
    case 's7_write': return { address: 'DB1.DBW0', value: '', vtype: 'AUTO', count: 1 }
    case 'serial_exchange': return { data: '', hex: false, wait_ms: 500 }
    case 'http_get': return { url: '', insecure: true }
    case 'http_request': return { method: 'POST', url: '', body: '', insecure: true, auto_request_id: true }
    case 'wait': return { ms: 500 }
    default: return {}
  }
}

function typeLabel(key) {
  return (typesInfo.types.find((t) => t.key === key) || {}).label || key
}

function makeStep(type) {
  return { _key: ++keySeq, type, name: '', params: defaultParams(type), expect: { op: '', value: '', value2: '' }, save_as: '', timeout: 10, retries: 0, continue_on_fail: false }
}

function addStep(type) {
  if (cur.steps.length >= (typesInfo.max_steps || 50)) return toast(`步骤数已达上限 ${typesInfo.max_steps}`, 'err')
  cur.steps.push(makeStep(type))
}

function resetParams(st) {
  st.params = defaultParams(st.type)
}

function moveStep(i, d) {
  const j = i + d
  if (j < 0 || j >= cur.steps.length) return
  const arr = cur.steps
  ;[arr[i], arr[j]] = [arr[j], arr[i]]
}

function dupStep(i) {
  const copy = JSON.parse(JSON.stringify(cur.steps[i]))
  copy._key = ++keySeq
  cur.steps.splice(i + 1, 0, copy)
}

function stepFromServer(s) {
  const p = defaultParams(s.type || 'wait')
  Object.assign(p, s.params || {})
  const e = s.expect || {}
  return {
    _key: ++keySeq, type: s.type, name: s.name || '', params: p,
    expect: { op: e.op || '', value: e.value ?? '', value2: e.value2 ?? '' },
    save_as: s.save_as || '', timeout: s.timeout || 10, retries: s.retries || 0,
    continue_on_fail: !!s.continue_on_fail, id: s.id,
  }
}

// ---------- 场景 CRUD ----------
async function loadList() {
  try {
    const r = await api.scenario.list()
    scenarios.value = r.scenarios || []
  } catch (e) { toast(e.message, 'err') }
}

async function loadTypes() {
  try {
    const r = await api.scenario.types()
    Object.assign(typesInfo, r)
  } catch { /* ignore */ }
}

async function loadRuns() {
  try {
    const r = await api.scenario.runs(20)
    runs.value = r.runs || []
  } catch { /* ignore */ }
}

function newScenario() {
  cur.id = ''; cur.name = ''; cur.description = ''; cur.steps = []
  runData.value = null
  if (cur.steps.length === 0) cur.steps.push(makeStep('ssh_exec'))
}

async function openScenario(id) {
  try {
    const r = await api.scenario.get(id)
    cur.id = r.id; cur.name = r.name || ''; cur.description = r.description || ''
    cur.steps = (r.steps || []).map(stepFromServer)
    runData.value = null
  } catch (e) { toast(e.message, 'err') }
}

async function deleteScenario(s) {
  if (!confirm(`删除场景「${s.name || '未命名'}」？`)) return
  try {
    await api.scenario.del(s.id)
    if (cur.id === s.id) newScenario()
    await loadList()
    toast('已删除')
  } catch (e) { toast(e.message, 'err') }
}

function payloadScenario() {
  return {
    id: cur.id || undefined,
    name: cur.name.trim() || '未命名场景',
    description: cur.description || '',
    steps: cur.steps.map((st) => {
      const out = {
        type: st.type,
        name: st.name || typeLabel(st.type),
        params: cleanParams(st.type, st.params),
        timeout: Number(st.timeout) || 10,
        retries: Number(st.retries) || 0,
        continue_on_fail: !!st.continue_on_fail,
      }
      if (st.save_as) out.save_as = st.save_as
      if (st.expect.op) {
        out.expect = { op: st.expect.op }
        if (!['truthy', 'empty'].includes(st.expect.op)) out.expect.value = st.expect.value
        if (st.expect.op === 'between') out.expect.value2 = st.expect.value2
      }
      if (st.id) out.id = st.id
      return out
    }),
  }
}

function cleanParams(type, p) {
  const out = {}
  for (const f of paramDefs(type)) {
    let v = p[f.key]
    if (f.kind === 'number') v = Number(v)
    else if (f.kind === 'check') v = !!v
    out[f.key] = v
  }
  // 保留后端可能需要的额外字段
  for (const k of Object.keys(p)) if (!(k in out) && !k.startsWith('_')) out[k] = p[k]
  return out
}

async function saveScenario() {
  if (!cur.name.trim()) return toast('请填写场景名称', 'err')
  if (!cur.steps.length) return toast('请至少添加一个步骤', 'err')
  saving.value = true
  try {
    const r = await api.scenario.save(payloadScenario())
    cur.id = r.id
    toast('已保存', 'ok')
    await loadList()
  } catch (e) { toast(e.message, 'err') }
  finally { saving.value = false }
}

// ---------- 运行 ----------
function stopPolling() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null }
}

async function pollStatus() {
  try {
    const st = await api.scenario.status()
    if (st.run) runData.value = st.run
    running.value = !!st.running
    typesInfo.readonly = !!st.readonly
    if (st.running) {
      pollTimer = setTimeout(pollStatus, 350)
    } else {
      stopPolling()
      await loadRuns()
      refreshConn()
    }
  } catch {
    stopPolling()
    running.value = false
  }
}

async function runScenario() {
  if (!cur.steps.length) return toast('请先添加步骤', 'err')
  try {
    const r = await api.scenario.run({ scenario: payloadScenario() })
    runData.value = { id: r.run_id, name: cur.name, verdict: 'running', passed: 0, failed: 0, total: cur.steps.length, duration_ms: 0, steps: [], variables: {} }
    running.value = true
    stopPolling()
    pollTimer = setTimeout(pollStatus, 200)
  } catch (e) { toast(e.message, 'err') }
}

async function stopScenario() {
  try {
    const r = await api.scenario.stop()
    toast(r.stopping ? '正在停止…' : '当前没有运行中的场景')
  } catch (e) { toast(e.message, 'err') }
}

function stepState(i) {
  return runData.value?.steps?.find((s) => s.idx === i)
}

function statusText(s) {
  return { ok: '通过', fail: '断言失败', error: '出错', skipped: '跳过', running: '运行中' }[s] || s || ''
}
function statusClass(s) {
  return { ok: 'ok', fail: 'err', error: 'err', skipped: '', running: 'warn' }[s] || ''
}
function verdictText(v) {
  return { pass: '通过', fail: '有失败', stopped: '已停止', running: '运行中' }[v] || v || ''
}
function verdictClass(v) {
  return { pass: 'ok', fail: 'err', stopped: 'warn', running: 'warn' }[v] || ''
}

// ---------- 运行记录 / 报告 ----------
async function showRun(id) {
  try {
    runData.value = await api.scenario.runDetail(id)
    if (cur.steps.length) {
      // 只展示结果，不改编辑器
    }
  } catch (e) { toast(e.message, 'err') }
}

async function openReport(id) {
  try {
    const r = await api.scenario.report(id)
    report.markdown = r.markdown
    report.filename = r.filename || 'scenario-report.md'
    report.open = true
  } catch (e) { toast(e.message, 'err') }
}

async function copyReport() {
  try { await navigator.clipboard.writeText(report.markdown); toast('已复制', 'ok') } catch { toast('复制失败', 'err') }
}

function downloadReport() {
  const blob = new Blob([report.markdown], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = report.filename
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 3000)
}

onMounted(async () => {
  await loadTypes()
  await loadList()
  await loadRuns()
  try {
    const st = await api.scenario.status()
    running.value = !!st.running
    if (st.run) runData.value = st.run
    if (st.running) pollTimer = setTimeout(pollStatus, 300)
  } catch { /* ignore */ }
  if (!cur.steps.length && scenarios.value.length) await openScenario(scenarios.value[0].id)
})
onActivated(() => { loadTypes(); loadRuns() })
onBeforeUnmount(stopPolling)
</script>

<style scoped>
.sc-item { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-bottom: 1px solid var(--border); cursor: pointer; }
.sc-item:last-child { border-bottom: 0; }
.sc-item:hover { background: var(--panel-2); }
.sc-item.active { background: var(--accent-soft); }
.ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.step-card { border: 1px solid var(--border); border-radius: 9px; background: var(--panel-2); overflow: hidden; }
.step-head { display: flex; align-items: center; gap: 6px; padding: 7px 10px; border-bottom: 1px solid var(--border); background: var(--panel-3); }
.step-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; }
.step-idx { width: 22px; height: 22px; border-radius: 50%; background: var(--accent); color: #fff; display: inline-grid; place-items: center; font-size: 12px; font-weight: 700; flex-shrink: 0; }
.expect-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.step-state { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding-top: 6px; border-top: 1px dashed var(--border); }
.run-step { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; gap: 5px; }
.run-subject { color: var(--text-2); word-break: break-all; }
.kb-list { display: flex; flex-direction: column; gap: 6px; }
.kb-item { border-left: 3px solid var(--warn); background: var(--warn-soft); border-radius: 0 6px 6px 0; padding: 6px 10px; display: flex; flex-direction: column; gap: 2px; }
</style>
