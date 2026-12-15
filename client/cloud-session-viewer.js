const CLOUD_STAGE_LABELS = {
  inspect: '输入检查',
  normalize: '范围与布局',
  images: '页面图生成',
  prepare: '结构准备',
  transcribe: '视觉转写',
  verify: '章节校验',
  assemble: '整书装配',
  glossary: '术语分析',
  lgProject: '翻译准备',
  translate: '段落翻译',
  translationCheck: '译文校验',
  review: '联合审校',
  publish: '发布',
}

function cloudStageLabel(stage) {
  return CLOUD_STAGE_LABELS[stage] || stage || '—'
}

function cloudProgressLine(src) {
  if (!src) return ''
  const parts = []
  const tp = src.transcriptionProgress
  if (tp?.total) {
    const pct = tp.percent ?? Math.min(100, Math.round(((tp.completed ?? 0) / tp.total) * 100))
    parts.push(`转写 ${tp.completed ?? 0}/${tp.total} 页（${pct}%）`)
    if (Array.isArray(tp.active) && tp.active.length) {
      parts.push(`正在处理第 ${tp.active.map(p => p.page).join('、')} 页`)
    }
    if (tp.failed) parts.push(`${tp.failed} 页待重试`)
  }
  const gp = src.glossaryProgress
  if (gp?.stats?.total) {
    parts.push(`术语 ${gp.stats.completed ?? 0}/${gp.stats.total}`)
  }
  const trp = src.translationProgress
  if (trp?.run_progress?.total_line) {
    const rp = trp.run_progress
    parts.push(`翻译 ${rp.line ?? 0}/${rp.total_line} 块`)
  }
  const revp = src.reviewProgress
  if (revp?.totalPackets) {
    parts.push(`审校 ${revp.completedPackets ?? 0}/${revp.totalPackets} 包`)
  }
  return parts.join(' · ')
}

const CLOUD_ROLE_LABELS = {
  all: '全部角色',
  orchestrator: '编排调度',
  worker: '转写 Worker',
  linguagacha: '术语与翻译',
  review: '联合审校',
}

function CloudSessionViewerModal({ task, api, onClose }) {
  const [connState, setConnState] = useState('connecting')
  const [connError, setConnError] = useState('')
  const [liveTask, setLiveTask] = useState(null)
  const [events, setEvents] = useState([])
  const [roleFilter, setRoleFilter] = useState('all')
  const [autoScroll, setAutoScroll] = useState(true)
  const [expandedTraces, setExpandedTraces] = useState({})
  const listRef = useRef(null)
  const cursorRef = useRef(null)

  useEffect(() => {
    const onKey = e => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => {
    let closed = false
    let retryTimer = null
    let activeCtrl = null

    const appendEvent = ev => {
      if (!ev?.id) return
      setEvents(prev => {
        if (prev.some(x => x.id === ev.id)) return prev
        const next = [...prev, ev]
        return next.length > 600 ? next.slice(-600) : next
      })
    }

    const connect = async () => {
      if (closed) return
      activeCtrl = new AbortController()
      setConnState('connecting')
      setConnError('')
      const qs = cursorRef.current != null ? `?cursor=${encodeURIComponent(String(cursorRef.current))}` : ''
      try {
        const res = await fetch(
          `/api/paper-reader/pipeline/tasks/${encodeURIComponent(task.id)}/cloud/stream${qs}`,
          { signal: activeCtrl.signal },
        )
        if (!res.ok) {
          let msg = `连接失败 (${res.status})`
          try { const j = await res.json(); if (j.error) msg = j.error } catch {}
          throw new Error(msg)
        }
        setConnState('live')
        const reader = res.body?.getReader()
        if (!reader) throw new Error('浏览器不支持流式读取')
        const decoder = new TextDecoder()
        let buf = ''
        let evName = 'message'
        let dataLines = []
        const flushFrame = () => {
          if (!dataLines.length) return
          const raw = dataLines.join('\n')
          dataLines = []
          let parsed
          try { parsed = JSON.parse(raw) } catch { return }
          if (evName === 'snapshot') {
            if (parsed.task) setLiveTask(parsed.task)
            if (typeof parsed.cursor === 'number') cursorRef.current = parsed.cursor
            if (Array.isArray(parsed.events)) {
              setEvents(prev => {
                if (parsed.reset || !prev.length) return parsed.events.slice(-600)
                const seen = new Set(prev.map(x => x.id))
                const merged = [...prev]
                for (const item of parsed.events) {
                  if (item?.id && !seen.has(item.id)) {
                    seen.add(item.id)
                    merged.push(item)
                  }
                }
                return merged.slice(-600)
              })
            }
          } else if (evName === 'log') {
            if (typeof parsed.cursor === 'number') cursorRef.current = parsed.cursor
            if (parsed.event) appendEvent(parsed.event)
          } else if (evName === 'task' && parsed.task) {
            setLiveTask(prev => ({ ...(prev ?? {}), ...parsed.task }))
          }
          evName = 'message'
        }
        while (!closed) {
          const { value, done } = await reader.read()
          if (done) break
          buf += decoder.decode(value, { stream: true })
          let nl
          while ((nl = buf.indexOf('\n')) !== -1) {
            const line = buf.slice(0, nl).replace(/\r$/, '')
            buf = buf.slice(nl + 1)
            if (!line) {
              flushFrame()
            } else if (line.startsWith('event:')) {
              evName = line.slice(6).trim()
            } else if (line.startsWith('data:')) {
              dataLines.push(line.slice(5).trim())
            }
          }
        }
      } catch (err) {
        if (closed) return
        setConnState('reconnecting')
        setConnError(String(err?.message ?? err))
      }
      if (!closed) {
        retryTimer = setTimeout(connect, 2500)
      }
    }

    void connect()
    return () => {
      closed = true
      clearTimeout(retryTimer)
      activeCtrl?.abort()
    }
  }, [task.id])

  const filteredEvents = useMemo(
    () => (roleFilter === 'all' ? events : events.filter(e => e.role === roleFilter)),
    [events, roleFilter],
  )

  useEffect(() => {
    if (autoScroll && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight
    }
  }, [filteredEvents.length, autoScroll])

  const toggleTrace = async requestId => {
    if (!requestId) return
    const cur = expandedTraces[requestId]
    if (cur?.open) {
      setExpandedTraces(prev => ({ ...prev, [requestId]: { ...cur, open: false } }))
      return
    }
    if (cur?.data) {
      setExpandedTraces(prev => ({ ...prev, [requestId]: { ...cur, open: true } }))
      return
    }
    setExpandedTraces(prev => ({ ...prev, [requestId]: { open: true, loading: true } }))
    try {
      const data = await api(`/tasks/${encodeURIComponent(task.id)}/cloud/traces/${encodeURIComponent(requestId)}`)
      setExpandedTraces(prev => ({ ...prev, [requestId]: { open: true, loading: false, data } }))
    } catch (err) {
      setExpandedTraces(prev => ({ ...prev, [requestId]: { open: true, loading: false, error: err.message } }))
    }
  }

  const curTask = liveTask ?? task
  const statusText = connState === 'live' ? '● 实时连接' : connState === 'reconnecting' ? '↻ 重连中…' : '连接中…'

  return h(
    'div',
    { className: 'rr-centeredOverlay', onClick: e => { if (e.target === e.currentTarget) onClose() } },
    h(
      'section',
      { className: 'rr-centeredDialog rr-cloudLiveDialog', role: 'dialog', 'aria-modal': true, 'aria-label': '云端实时执行会话' },
      h(
        'div',
        { className: 'rr-sectionHead', style: { marginBottom: 8 } },
        h(
          'div',
          { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0 } },
          h('h3', { style: { margin: 0 } }, `☁ 实时云端会话 · ${task.name}`),
          h('span', { className: `rr-cloudPill ${connState === 'live' ? 'is-running' : 'is-warn'}` }, statusText),
          curTask?.stage ? h('span', { className: 'rr-cloudPill' }, `阶段：${cloudStageLabel(curTask.stage)} · ${curTask.state}`) : null,
          cloudProgressLine(curTask) ? h('span', { className: 'rr-cloudPill is-ok' }, cloudProgressLine(curTask)) : null
        ),
        button('关闭', onClose, 'rr-buttonQuiet')
      ),
      curTask?.message ? h('p', { className: 'rr-pipelineNote', style: { margin: '0 0 8px' } }, curTask.message) : null,
      connError ? h('p', { className: 'rr-taskWarning', style: { margin: '0 0 8px' } }, connError) : null,
      h(
        'div',
        { className: 'rr-cloudLiveToolbar' },
        h(
          'div',
          { className: 'rr-cloudPillRow', style: { marginTop: 0 } },
          Object.entries(CLOUD_ROLE_LABELS).map(([roleKey, label]) =>
            h(
              'button',
              {
                key: roleKey,
                type: 'button',
                className: `rr-cloudRoleTab ${roleFilter === roleKey ? 'is-active' : ''}`,
                onClick: () => setRoleFilter(roleKey),
              },
              label
            )
          )
        ),
        h(
          'label',
          { className: 'rr-checkLabel', style: { margin: 0, fontSize: 12 } },
          h('input', { type: 'checkbox', checked: autoScroll, onChange: e => setAutoScroll(e.target.checked) }),
          '自动滚底'
        )
      ),
      h(
        'div',
        { className: 'rr-cloudLiveFeed', ref: listRef },
        filteredEvents.length
          ? filteredEvents.map(ev => {
              const traceState = ev.requestId ? expandedTraces[ev.requestId] : null
              return h(
                'div',
                { key: ev.id, className: `rr-cloudLogItem role-${ev.role || 'orchestrator'}` },
                h(
                  'div',
                  { className: 'rr-cloudLogMeta' },
                  h('span', { className: 'rr-cloudLogRole' }, CLOUD_ROLE_LABELS[ev.role] || ev.role || '系统'),
                  ev.stage ? h('span', { className: 'rr-cloudLogStage' }, ev.stage) : null,
                  h('span', { className: 'rr-cloudLogTime' }, new Date(ev.time).toLocaleTimeString('zh-CN', { hour12: false })),
                  ev.requestId
                    ? button(traceState?.open ? '收起模型请求详情' : '查看模型请求详情', () => toggleTrace(ev.requestId), 'rr-detailActionBtn', { style: { marginLeft: 'auto', padding: '1px 7px', fontSize: 11 } })
                    : null
                ),
                h('pre', { className: 'rr-cloudLogBody' }, ev.text),
                traceState?.open
                  ? h(
                      'div',
                      { className: 'rr-cloudTraceBox' },
                      traceState.loading
                        ? h('p', { className: 'rr-pipelineNote', style: { margin: 0 } }, '正在拉取云端请求证据…')
                        : traceState.error
                          ? h('p', { className: 'rr-taskWarning', style: { margin: 0 } }, traceState.error)
                          : h(
                              React.Fragment,
                              null,
                              h('p', { className: 'rr-pipelineNote', style: { margin: '0 0 6px' } }, `模型：${traceState.data.model} · 尝试 ${traceState.data.attempts?.length ?? 0} 次${traceState.data.usage ? ` · Tokens: ${traceState.data.usage.inputTokens ?? 0} / ${traceState.data.usage.outputTokens ?? 0}` : ''}`),
                              traceState.data.error ? h('p', { className: 'rr-taskWarning', style: { margin: '0 0 6px' } }, `${traceState.data.error.code || 'ERROR'}: ${traceState.data.error.message || ''}`) : null,
                              traceState.data.prompt || traceState.data.messages?.length
                                ? h(
                                    'details',
                                    null,
                                    h('summary', null, '输入提示 (Prompt / Messages)'),
                                    h('pre', { className: 'rr-cloudTracePre' }, traceState.data.prompt || traceState.data.messages.map(m => `[${m.role}${m.imageCount ? ` +${m.imageCount}图` : ''}]\n${m.text}`).join('\n---\n'))
                                  )
                                : null,
                              traceState.data.response
                                ? h(
                                    'details',
                                    { open: true },
                                    h('summary', null, '模型原始返回 (Response)'),
                                    h('pre', { className: 'rr-cloudTracePre' }, traceState.data.response)
                                  )
                                : null
                            )
                    )
                  : null
              )
            })
          : h('p', { className: 'rr-pipelineNote', style: { textAlign: 'center', padding: '28px 12px' } }, '等待云端流水线输出事件…')
      )
    )
  )
}
