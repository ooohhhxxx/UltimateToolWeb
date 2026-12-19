// 后端 API 统一封装：所有业务接口返回 { ok, ... }，失败抛 Error(error)

const BASE = ''

async function req(method, path, body) {
  const opt = { method, headers: {} }
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json'
    opt.body = JSON.stringify(body)
  }
  let res
  try {
    res = await fetch(BASE + path, opt)
  } catch (e) {
    throw new Error('无法连接后端服务：' + (e.message || e))
  }
  let data = null
  const ct = res.headers.get('content-type') || ''
  if (ct.includes('application/json')) {
    try { data = await res.json() } catch { data = null }
  } else {
    data = await res.text()
  }
  if (!res.ok || (data && typeof data === 'object' && data.ok === false)) {
    const msg = (data && data.error) || `请求失败（HTTP ${res.status}）`
    const err = new Error(msg)
    err.status = res.status
    err.data = data
    throw err
  }
  return data
}

function qs(params) {
  if (!params) return ''
  const q = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') q.set(k, v)
  })
  const s = q.toString()
  return s ? '?' + s : ''
}

const get = (p, params) => req('GET', p + qs(params))
const post = (p, body) => req('POST', p, body ?? {})

export const api = {
  health: () => get('/api/health'),
  getSettings: () => get('/api/settings'),
  saveSettings: (patch) => post('/api/settings', patch),

  // ---------- SSH ----------
  ssh: {
    connect: (cfg) => post('/api/ssh/connect', cfg),
    cancelConnect: (connectId) => post('/api/ssh/connect-cancel', { connect_id: connectId }),
    reconnect: (sessionId) => post('/api/ssh/reconnect', { session_id: sessionId }),
    sessions: () => get('/api/ssh/sessions'),
    activate: (sessionId) => post('/api/ssh/activate', { session_id: sessionId }),
    disconnect: (sessionId) => post('/api/ssh/disconnect', { session_id: sessionId }),
    exec: (sessionId, cmd, timeout = 15) => post('/api/ssh/exec', { session_id: sessionId, cmd, timeout }),
    setEncoding: (sessionId, encoding) => post('/api/ssh/encoding', { session_id: sessionId, encoding }),
    terminalUrl: (sessionId, cols, rows) => {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
      return `${proto}//${location.host}/api/ssh/terminal?session_id=${encodeURIComponent(sessionId)}&cols=${cols}&rows=${rows}`
    },
  },

  // ---------- SFTP ----------
  sftp: {
    list: (sessionId, path) => post('/api/sftp/list', { session_id: sessionId, path }),
    mkdir: (sessionId, path) => post('/api/sftp/mkdir', { session_id: sessionId, path }),
    rename: (sessionId, src, dst) => post('/api/sftp/rename', { session_id: sessionId, src, dst }),
    chmod: (sessionId, path, mode) => post('/api/sftp/chmod', { session_id: sessionId, path, mode }),
    del: (sessionId, path, isDir) => post('/api/sftp/delete', { session_id: sessionId, path, is_dir: !!isDir }),
    readText: (sessionId, path, encoding) => get('/api/sftp/read-text', { session_id: sessionId, path, encoding }),
    writeText: (sessionId, path, text, encoding, expectedSha256) =>
      post('/api/sftp/write-text', { session_id: sessionId, path, text, encoding, expected_sha256: expectedSha256 }),
    downloadUrl: (sessionId, path) => `/api/sftp/download?session_id=${encodeURIComponent(sessionId)}&path=${encodeURIComponent(path)}`,
    upload: (sessionId, remote, files, uploadId, onProgress) => {
      return new Promise((resolve, reject) => {
        const fd = new FormData()
        fd.append('session_id', sessionId)
        fd.append('remote', remote)
        if (uploadId) fd.append('upload_id', uploadId)
        for (const f of files) fd.append('files', f, f.name)
        const xhr = new XMLHttpRequest()
        xhr.open('POST', '/api/sftp/upload')
        xhr.upload.onprogress = (e) => { if (onProgress && e.lengthComputable) onProgress(e.loaded, e.total) }
        xhr.onload = () => {
          try {
            const d = JSON.parse(xhr.responseText)
            if (!xhr.ok || d.ok === false) reject(new Error(d.error || `上传失败（HTTP ${xhr.status}）`))
            else resolve(d)
          } catch { reject(new Error('上传响应解析失败')) }
        }
        xhr.onerror = () => reject(new Error('上传网络错误'))
        xhr.send(fd)
      })
    },
    uploadCancel: (uploadId) => post('/api/sftp/upload-cancel', { upload_id: uploadId }),
    uploadProgress: (uploadId) => get('/api/sftp/upload-progress', { upload_id: uploadId }),
    zip: (sessionId, paths, archiveName) => post('/api/sftp/zip', { session_id: sessionId, paths, archive_name: archiveName }),
  },

  // ---------- Modbus ----------
  modbus: {
    connect: (cfg) => post('/api/modbus/connect', cfg),
    disconnect: () => post('/api/modbus/disconnect'),
    status: () => get('/api/modbus/status'),
    read: (kind, addr, count = 1, unitId = 1) => post('/api/modbus/read', { kind, addr, count, unit_id: unitId }),
    write: (kind, addr, value, unitId = 1) => post('/api/modbus/write', { kind, addr, value, unit_id: unitId }),
    points: () => get('/api/modbus/points'),
    savePoints: (data) => post('/api/modbus/points', data),
  },

  // ---------- S7 ----------
  s7: {
    connect: (cfg) => post('/api/s7/connect', cfg),
    disconnect: () => post('/api/s7/disconnect'),
    status: () => get('/api/s7/status'),
    read: (address, count = 1, valueType = 'AUTO') => post('/api/s7/read', { address, count, value_type: valueType }),
    write: (address, value, valueType = 'AUTO', count = 1) =>
      post('/api/s7/write', { address, value, value_type: valueType, count }),
    readMany: (items) => post('/api/s7/read-many', { items }),
    readBytes: (address, length = 32) => post('/api/s7/read-bytes', { address, length }),
    points: () => get('/api/s7/points'),
    savePoints: (data) => post('/api/s7/points', data),
  },

  // ---------- 串口 ----------
  serial: {
    ports: () => get('/api/serial/ports'),
    connect: (cfg) => post('/api/serial/connect', cfg),
    disconnect: () => post('/api/serial/disconnect'),
    status: () => get('/api/serial/status'),
    send: (body) => post('/api/serial/send', body),
    setEncoding: (encoding) => post('/api/serial/encoding', { encoding }),
    streamUrl: () => {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
      return `${proto}//${location.host}/api/serial/stream`
    },
  },

  // ---------- 场景编排 ----------
  scenario: {
    types: () => get('/api/scenario/types'),
    list: () => get('/api/scenario/list'),
    get: (id) => get(`/api/scenario/${id}`),
    save: (payload) => post('/api/scenario/save', payload),
    del: (id) => req('DELETE', `/api/scenario/${id}`),
    run: (payload) => post('/api/scenario/run', payload),
    stop: () => post('/api/scenario/stop'),
    status: () => get('/api/scenario/status'),
    runs: (limit = 20) => get('/api/scenario/runs', { limit }),
    runDetail: (id) => get(`/api/scenario/runs/${id}`),
    report: (id) => get(`/api/scenario/runs/${id}/report`),
  },

  // ---------- 知识库 ----------
  kb: {
    list: (q, protocol) => get('/api/kb/list', { q, protocol }),
    get: (id) => get(`/api/kb/${id}`),
    save: (payload) => post('/api/kb/save', payload),
    del: (id) => req('DELETE', `/api/kb/${id}`),
    match: (protocol, text) => get('/api/kb/match', { protocol, text }),
  },

  // ---------- HTTP 调试 ----------
  http: {
    send: async (payload) => {
      const res = await fetch('/api/http/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      let data = null
      try { data = await res.json() } catch { data = { ok: false, error: '响应解析失败' } }
      data._httpStatus = res.status
      return data
    },
    templates: () => get('/api/http/templates'),
    history: (limit = 30) => get('/api/http/history', { limit }),
    historyDetail: (id) => get(`/api/http/history/${id}`),
    clearHistory: () => req('DELETE', '/api/http/history'),
    getSettings: () => get('/api/http/settings'),
    saveSettings: (form) => post('/api/http/settings', { form }),
  },

  // ---------- 在线更新 ----------
  update: {
    status: () => get('/api/update/status'),
    check: () => post('/api/update/check'),
    download: () => post('/api/update/download'),
    install: () => post('/api/update/install'),
  },

  // ---------- 审计 ----------
  audit: {
    logs: (params) => get('/api/audit/logs', params),
    stats: () => get('/api/audit/stats'),
    setReadonly: (readonly) => post('/api/audit/readonly', { readonly }),
    exportUrl: (host) => '/api/audit/export' + qs({ host }),
  },

  // ---------- 连接记录 / 备份 ----------
  records: {
    list: () => get('/api/records'),
    save: (rec) => post('/api/records', rec),
    del: (id) => req('DELETE', `/api/records/${id}`),
    clear: () => post('/api/records/clear'),
    connect: (id) => post(`/api/records/${id}/connect`),
    exportUrl: '/api/records/export',
    importData: (data) => post('/api/records/import', data),
  },
  backup: {
    exportUrl: '/api/backup/export',
    importData: (data) => post('/api/backup/import', data),
  },
  logsOpen: () => post('/api/logs/open'),
}

export default api
