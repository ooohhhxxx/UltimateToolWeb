<template>
  <div class="col">
    <div class="row wrap" style="align-items: stretch">
      <div class="card stat-card">
        <div class="stat-num">{{ stats.total }}</div>
        <div class="stat-label">审计记录总数</div>
      </div>
      <div class="card stat-card">
        <div class="stat-num">{{ stats.hosts?.length || 0 }}</div>
        <div class="stat-label">涉及主机 / 模块</div>
      </div>
      <div class="card stat-card">
        <div class="stat-num">{{ stats.actions?.length || 0 }}</div>
        <div class="stat-label">操作类型</div>
      </div>
      <div class="card stat-card readonly-card" :class="{ on: readonly }">
        <div class="row between">
          <div>
            <div class="stat-num" style="font-size: 18px">{{ readonly ? '只读模式已开启' : '只读模式已关闭' }}</div>
            <div class="stat-label">开启后所有写入 / 发送类操作会被拦截</div>
          </div>
          <button class="btn" :class="readonly ? 'ok' : 'danger'" @click="toggleReadonly">{{ readonly ? '关闭只读' : '开启只读' }}</button>
        </div>
      </div>
    </div>

    <div v-if="readonly" class="alert warn">只读模式生效中：Modbus / S7 写入、串口发送、HTTP 发送、场景中的写入步骤都会被拦截并记录。</div>

    <div class="card">
      <div class="card-head">
        <span>操作日志</span>
        <span class="badge">{{ logs.length }} 条</span>
        <span class="spacer"></span>
        <select v-model="filter.host" class="select sm" style="width: 150px" @change="loadLogs">
          <option value="">全部主机</option>
          <option v-for="h in stats.hosts || []" :key="h.name" :value="h.name">{{ h.name }} ({{ h.count }})</option>
        </select>
        <select v-model="filter.action" class="select sm" style="width: 140px" @change="loadLogs">
          <option value="">全部操作</option>
          <option v-for="a in stats.actions || []" :key="a.name" :value="a.name">{{ a.name }} ({{ a.count }})</option>
        </select>
        <select v-model.number="filter.limit" class="select sm" style="width: 92px" @change="loadLogs">
          <option :value="100">最近 100</option><option :value="300">最近 300</option><option :value="1000">最近 1000</option>
        </select>
        <button class="btn sm" @click="refresh">刷新</button>
        <a class="btn sm primary" :href="exportUrl" target="_blank" download>导出 CSV</a>
      </div>
      <div class="card-body flush">
        <div class="table-wrap" style="max-height: 58vh">
          <table class="table compact">
            <thead><tr><th style="width: 150px">时间</th><th style="width: 140px">主机 / 模块</th><th style="width: 130px">操作</th><th>详情</th></tr></thead>
            <tbody>
              <tr v-for="l in logs" :key="l.id">
                <td class="mono small">{{ fmtTime(l.ts) }}</td>
                <td><span class="badge">{{ l.host }}</span></td>
                <td>{{ l.action }}</td>
                <td style="word-break: break-all">{{ l.detail }}</td>
              </tr>
              <tr v-if="!logs.length"><td colspan="4"><div class="empty"><b>暂无审计记录</b>连接 SSH、写入寄存器、发送 HTTP 等操作都会记录在这里</div></td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="grid" style="grid-template-columns: 1fr 1fr">
      <div class="card">
        <div class="card-head">高频操作</div>
        <div class="card-body col">
          <div v-for="a in (stats.actions || []).slice(0, 8)" :key="a.name" class="bar-row">
            <span style="width: 110px">{{ a.name }}</span>
            <div class="bar"><div class="bar-fill" :style="{ width: barPct(a.count) }"></div></div>
            <span class="mono small" style="width: 40px; text-align: right">{{ a.count }}</span>
          </div>
          <div v-if="!(stats.actions || []).length" class="muted small">暂无数据</div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">活跃主机</div>
        <div class="card-body col">
          <div v-for="h in (stats.hosts || []).slice(0, 8)" :key="h.name" class="bar-row">
            <span class="mono small" style="width: 110px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap" :title="h.name">{{ h.name }}</span>
            <div class="bar"><div class="bar-fill" :style="{ width: barPct(h.count, true) }"></div></div>
            <span class="mono small" style="width: 40px; text-align: right">{{ h.count }}</span>
          </div>
          <div v-if="!(stats.hosts || []).length" class="muted small">暂无数据</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import api from '../api'
import { toast, fmtTime, store, refreshConn } from '../store'

const logs = ref([])
const stats = reactive({ total: 0, hosts: [], actions: [], days: [] })
const readonly = ref(false)
const filter = reactive({ host: '', action: '', limit: 200 })

const maxAction = computed(() => Math.max(1, ...(stats.actions || []).map((a) => a.count)))
const maxHost = computed(() => Math.max(1, ...(stats.hosts || []).map((h) => h.count)))

function barPct(n, host = false) {
  const max = host ? maxHost.value : maxAction.value
  return Math.max(2, Math.round((n / max) * 100)) + '%'
}

const exportUrl = computed(() => api.audit.exportUrl(filter.host || ''))

async function loadLogs() {
  try {
    const r = await api.audit.logs({ host: filter.host || undefined, action: filter.action || undefined, limit: filter.limit })
    logs.value = r.logs || []
    readonly.value = !!r.readonly
  } catch (e) { toast(e.message, 'err') }
}

async function loadStats() {
  try {
    const r = await api.audit.stats()
    Object.assign(stats, r.stats || {})
    if (typeof r.stats?.readonly === 'boolean') readonly.value = r.stats.readonly
  } catch { /* ignore */ }
}

async function refresh() {
  await Promise.all([loadLogs(), loadStats()])
}

async function toggleReadonly() {
  const next = !readonly.value
  if (next && !confirm('开启只读模式后，所有写入 / 发送类操作都会被拦截。确定开启？')) return
  try {
    const r = await api.audit.setReadonly(next)
    readonly.value = !!r.readonly
    toast(readonly.value ? '只读模式已开启' : '只读模式已关闭', readonly.value ? '' : 'ok')
    await refresh()
    refreshConn()
  } catch (e) { toast(e.message, 'err') }
}

onMounted(refresh)
onActivated(refresh)
</script>

<style scoped>
.stat-card { flex: 1; min-width: 170px; padding: 12px 16px; }
.stat-num { font-size: 26px; font-weight: 700; line-height: 1.2; font-variant-numeric: tabular-nums; }
.stat-label { font-size: 12px; color: var(--muted); margin-top: 2px; }
.readonly-card { flex: 2; min-width: 320px; }
.readonly-card.on { border-color: color-mix(in srgb, var(--warn) 50%, transparent); background: var(--warn-soft); }
.bar-row { display: flex; align-items: center; gap: 8px; font-size: 12.5px; }
.bar { flex: 1; height: 8px; border-radius: 4px; background: var(--panel-3); overflow: hidden; }
.bar-fill { height: 100%; border-radius: 4px; background: linear-gradient(90deg, var(--accent), #7c3aed); }
</style>
