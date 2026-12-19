<template>
  <div class="col">
    <div class="card">
      <div class="card-head">
        <span>诊断知识库</span>
        <span class="badge">{{ total }} 条</span>
        <span class="spacer"></span>
        <input v-model.trim="q" class="input sm" style="width: 200px" placeholder="搜索标题 / 现象 / 原因 / 标签" @keyup.enter="load" />
        <select v-model="protocol" class="select sm" style="width: 120px" @change="load">
          <option value="">全部协议</option>
          <option v-for="p in protocols" :key="p.value" :value="p.value">{{ p.label }}</option>
        </select>
        <button class="btn sm" @click="load">搜索</button>
        <button class="btn sm primary" @click="openEdit(null)">＋ 新增条目</button>
      </div>
      <div class="card-body col">
        <div class="row wrap">
          <input v-model.trim="testText" class="input sm mono grow" placeholder="故障现象匹配测试：粘贴报错文本，如 S7 读取失败：DB 不存在" @keyup.enter="runMatch" />
          <select v-model="testProto" class="select sm" style="width: 110px">
            <option value="">任意协议</option>
            <option v-for="p in protocols" :key="p.value" :value="p.value">{{ p.label }}</option>
          </select>
          <button class="btn sm" @click="runMatch">匹配</button>
          <button v-if="matches.length" class="btn sm ghost" @click="matches = []">清除</button>
        </div>
        <div v-if="matches.length" class="col">
          <div v-for="m in matches" :key="m.id" class="match-item">
            <div class="row">
              <span class="badge accent">匹配度 {{ m.score }}</span>
              <b>{{ m.title }}</b>
              <span class="badge">{{ protoLabel(m.protocol) }}</span>
              <span v-if="m.builtin" class="badge">内置</span>
            </div>
            <div class="small"><span class="muted">处置：</span>{{ m.remedy }}</div>
          </div>
        </div>
      </div>
    </div>

    <div v-if="!entries.length" class="card"><div class="empty"><b>没有匹配的条目</b>换个关键词，或点右上角「新增条目」</div></div>

    <div class="kb-grid">
      <div v-for="e in entries" :key="e.id" class="card kb-card">
        <div class="card-body col">
          <div class="row wrap">
            <b class="grow">{{ e.title }}</b>
            <span class="badge" :class="e.builtin ? 'accent' : 'ok'">{{ e.builtin ? '内置' : '自定义' }}</span>
            <span class="badge">{{ protoLabel(e.protocol) }}</span>
          </div>
          <div class="kb-sec"><span class="kb-label">现象</span><span>{{ e.symptoms || '-' }}</span></div>
          <div class="kb-sec"><span class="kb-label">原因</span><span>{{ e.cause || '-' }}</span></div>
          <div class="kb-sec"><span class="kb-label">处置</span><span>{{ e.remedy || '-' }}</span></div>
          <div class="row wrap">
            <span v-for="t in tagsOf(e.tags)" :key="t" class="badge">{{ t }}</span>
            <span class="spacer"></span>
            <button class="btn xs" @click="copyAsCustom(e)">复制为自定义</button>
            <template v-if="!e.builtin">
              <button class="btn xs" @click="openEdit(e)">编辑</button>
              <button class="btn xs danger" @click="remove(e)">删除</button>
            </template>
          </div>
        </div>
      </div>
    </div>

    <div v-if="editing" class="modal-mask" @click.self="editing = null">
      <div class="modal" style="width: min(680px, 92vw)">
        <div class="modal-head">
          <span>{{ editing.id ? '编辑知识库条目' : '新增知识库条目' }}</span>
          <span class="spacer"></span>
          <button class="icon-btn" @click="editing = null">×</button>
        </div>
        <div class="modal-body col">
          <div class="form-grid">
            <div class="field" style="grid-column: span 2"><label>标题（必填）</label><input v-model.trim="editing.title" class="input" placeholder="如：交换机 SSH 端口被 ACL 拦截" /></div>
            <div class="field">
              <label>适用协议</label>
              <select v-model="editing.protocol" class="select">
                <option v-for="p in protocols" :key="p.value" :value="p.value">{{ p.label }}</option>
                <option value="any">通用</option>
              </select>
            </div>
            <div class="field"><label>标签（逗号分隔）</label><input v-model.trim="editing.tags" class="input" placeholder="超时,acl,端口" /></div>
          </div>
          <div class="field"><label>现象（报错文本 / 表现）</label><textarea v-model="editing.symptoms" class="textarea" rows="2"></textarea></div>
          <div class="field"><label>可能原因</label><textarea v-model="editing.cause" class="textarea" rows="2"></textarea></div>
          <div class="field"><label>处置建议</label><textarea v-model="editing.remedy" class="textarea" rows="3"></textarea></div>
        </div>
        <div class="modal-foot">
          <button class="btn" @click="editing = null">取消</button>
          <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onActivated, onMounted, ref } from 'vue'
import api from '../api'
import { toast } from '../store'

const protocols = [
  { value: 'ssh', label: 'SSH' }, { value: 'modbus', label: 'Modbus' }, { value: 's7', label: 'S7' },
  { value: 'serial', label: '串口' }, { value: 'http', label: 'HTTP' }, { value: 'any', label: '通用' },
]
const q = ref('')
const protocol = ref('')
const entries = ref([])
const total = ref(0)
const testText = ref('')
const testProto = ref('')
const matches = ref([])
const editing = ref(null)
const saving = ref(false)

function protoLabel(v) {
  if (v === 'any') return '通用'
  return (protocols.find((p) => p.value === v) || {}).label || v
}

function tagsOf(tags) {
  return String(tags || '').split(/[,，\s]+/).filter(Boolean)
}

async function load() {
  try {
    const r = await api.kb.list(q.value, protocol.value)
    entries.value = r.entries || []
    total.value = r.total || entries.value.length
  } catch (e) { toast(e.message, 'err') }
}

async function runMatch() {
  if (!testText.value.trim()) return toast('请输入故障文本', 'err')
  try {
    const r = await api.kb.match(testProto.value, testText.value)
    matches.value = r.matches || []
    if (!matches.value.length) toast('没有匹配到条目，可将其新增为自定义知识')
  } catch (e) { toast(e.message, 'err') }
}

function openEdit(e) {
  editing.value = e
    ? { id: e.id, title: e.title, protocol: e.protocol || 'any', symptoms: e.symptoms || '', cause: e.cause || '', remedy: e.remedy || '', tags: e.tags || '', builtin: e.builtin }
    : { id: '', title: '', protocol: 'any', symptoms: '', cause: '', remedy: '', tags: '' }
}

function copyAsCustom(e) {
  editing.value = { id: '', title: e.title + '（副本）', protocol: e.protocol || 'any', symptoms: e.symptoms || '', cause: e.cause || '', remedy: e.remedy || '', tags: e.tags || '' }
}

async function save() {
  if (!editing.value.title.trim()) return toast('标题不能为空', 'err')
  saving.value = true
  try {
    await api.kb.save({
      id: editing.value.id && !editing.value.builtin ? editing.value.id : undefined,
      title: editing.value.title, protocol: editing.value.protocol,
      symptoms: editing.value.symptoms, cause: editing.value.cause,
      remedy: editing.value.remedy, tags: editing.value.tags,
    })
    toast('已保存', 'ok')
    editing.value = null
    await load()
  } catch (e) { toast(e.message, 'err') }
  finally { saving.value = false }
}

async function remove(e) {
  if (!confirm(`删除知识库条目「${e.title}」？`)) return
  try {
    await api.kb.del(e.id)
    toast('已删除')
    await load()
  } catch (err) { toast(err.message, 'err') }
}

onMounted(load)
onActivated(load)
</script>

<style scoped>
.kb-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 12px; }
.kb-card { height: 100%; }
.kb-sec { display: grid; grid-template-columns: 38px 1fr; gap: 6px; font-size: 12.5px; line-height: 1.5; }
.kb-label { color: var(--muted); font-size: 12px; padding-top: 1px; }
.match-item { border-left: 3px solid var(--accent); background: var(--accent-soft); border-radius: 0 7px 7px 0; padding: 7px 10px; display: flex; flex-direction: column; gap: 3px; }
</style>
