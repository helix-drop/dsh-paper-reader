/* Zotero 文献库联动组件：选文器、服务设置卡片、任务回标状态栏 */

function flattenZoteroCollections(list) {
  const byParent = new Map()
  for (const c of list ?? []) {
    const p = c.parent || ''
    const arr = byParent.get(p) ?? []
    arr.push(c)
    byParent.set(p, arr)
  }
  const out = []
  const visited = new Set()
  const walk = (parentKey, depth) => {
    const kids = (byParent.get(parentKey) ?? []).sort((a, b) =>
      String(a.name || '').localeCompare(String(b.name || ''), 'zh-Hans-CN')
    )
    for (const c of kids) {
      if (visited.has(c.key)) continue
      visited.add(c.key)
      out.push({ ...c, depth })
      walk(c.key, depth + 1)
    }
  }
  walk('', 0)
  for (const c of list ?? []) {
    if (!visited.has(c.key)) out.push({ ...c, depth: 0 })
  }
  return out
}

function zoteroStatusLabel(status) {
  if (status === 'translated') return '已翻译'
  if (status === 'transcribed') return '已转写'
  return '处理中'
}

function ZoteroPickerModal({ mode = 'import', api, onSelectImport, onSelectLink, onClose, initialQuery = '' }) {
  const [collections, setCollections] = useState([])
  const [selectedCol, setSelectedCol] = useState('')
  const [query, setQuery] = useState(initialQuery)
  const [onlyPdf, setOnlyPdf] = useState(mode === 'import')
  const [items, setItems] = useState([])
  const [loadingCols, setLoadingCols] = useState(true)
  const [loadingItems, setLoadingItems] = useState(true)
  const [importingKey, setImportingKey] = useState('')
  const [error, setError] = useState('')

  const loadCollections = useCallback(async () => {
    setLoadingCols(true)
    try {
      const res = await api('/zotero/collections')
      setCollections(res.collections ?? [])
    } catch (e) {
      setError(e.message)
    } finally {
      setLoadingCols(false)
    }
  }, [api])

  const loadItems = useCallback(async (col, q, pdfOnly) => {
    setLoadingItems(true)
    setError('')
    try {
      const qs = new URLSearchParams()
      if (col) qs.set('collection', col)
      if (q.trim()) qs.set('q', q.trim())
      qs.set('onlyPdf', pdfOnly ? '1' : '0')
      qs.set('limit', '60')
      const res = await api('/zotero/items?' + qs.toString())
      setItems(res.items ?? [])
    } catch (e) {
      setItems([])
      setError(e.message)
    } finally {
      setLoadingItems(false)
    }
  }, [api])

  useEffect(() => {
    loadCollections()
  }, [loadCollections])

  useEffect(() => {
    const timer = setTimeout(() => {
      loadItems(selectedCol, query, onlyPdf)
    }, query ? 240 : 0)
    return () => clearTimeout(timer)
  }, [selectedCol, query, onlyPdf, loadItems])

  const flatCols = useMemo(() => flattenZoteroCollections(collections), [collections])

  const handleImportAttachment = async (item, att) => {
    const token = `${item.key}:${att.key}`
    setImportingKey(token)
    setError('')
    try {
      const res = await api('/zotero/import', 'POST', { itemKey: item.key, attachmentKey: att.key })
      await onSelectImport?.(res)
    } catch (e) {
      setError(e.message)
    } finally {
      setImportingKey('')
    }
  }

  const handleLinkItem = async item => {
    setImportingKey(item.key)
    setError('')
    try {
      await onSelectLink?.(item)
    } catch (e) {
      setError(e.message)
    } finally {
      setImportingKey('')
    }
  }

  return h(
    'div',
    {
      className: 'rr-centeredOverlay',
      onClick: e => {
        if (e.target === e.currentTarget && !importingKey) onClose?.()
      },
    },
    h(
      'section',
      {
        className: 'rr-centeredDialog rr-zotPickerDialog',
        role: 'dialog',
        'aria-modal': true,
        'aria-label': mode === 'import' ? '从 Zotero 文献库选取文件' : '关联 Zotero 条目',
      },
      h(
        'div',
        { className: 'rr-sectionHead' },
        h(
          'div',
          { style: { display: 'flex', alignItems: 'center', gap: 8 } },
          h('h3', { style: { margin: 0 } }, mode === 'import' ? '从 Zotero 文献库选取文件' : '关联 Zotero 文献条目'),
          h('span', { className: 'rr-zotBadge' }, 'Zotero 本地库')
        ),
        button('关闭', () => onClose?.(), 'rr-buttonQuiet', { disabled: Boolean(importingKey) })
      ),
      h(
        'div',
        { className: 'rr-zotPickerSearchRow' },
        h('input', {
          type: 'search',
          value: query,
          placeholder: '搜索标题、作者、年份…（留空显示最近修改）',
          autoFocus: true,
          onChange: e => setQuery(e.target.value),
        }),
        h(
          'label',
          { className: 'rr-checkLabel', style: { margin: 0, fontSize: 12 } },
          h('input', {
            type: 'checkbox',
            checked: onlyPdf,
            onChange: e => setOnlyPdf(e.target.checked),
          }),
          '仅显示含 PDF/MD 附件'
        ),
        button('刷新', () => { loadCollections(); loadItems(selectedCol, query, onlyPdf) }, 'rr-buttonQuiet', {
          disabled: loadingItems || Boolean(importingKey),
        })
      ),
      error
        ? h('div', { className: 'rr-taskWarning', style: { margin: 0, borderColor: '#ef4444', color: '#b91c1c' } }, error)
        : null,
      h(
        'div',
        { className: 'rr-zotPickerBody' },
        h(
          'aside',
          { className: 'rr-zotColList', 'aria-label': 'Zotero 分类集合' },
          h(
            'button',
            {
              type: 'button',
              className: `rr-zotColBtn ${selectedCol === '' ? 'rr-zotColBtnActive' : ''}`,
              onClick: () => setSelectedCol(''),
            },
            h('span', null, '全部文献'),
            h('span', { className: 'rr-zotColCount' }, '最近')
          ),
          loadingCols
            ? h('p', { className: 'rr-pipelineNote', style: { padding: 8, margin: 0 } }, '正在读取分类…')
            : flatCols.map(c =>
                h(
                  'button',
                  {
                    key: c.key,
                    type: 'button',
                    className: `rr-zotColBtn ${selectedCol === c.key ? 'rr-zotColBtnActive' : ''}`,
                    style: { paddingLeft: 8 + Math.min(c.depth, 4) * 12 },
                    onClick: () => setSelectedCol(c.key),
                    title: c.name,
                  },
                  h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, c.name),
                  h('span', { className: 'rr-zotColCount' }, c.numItems)
                )
              )
        ),
        h(
          'div',
          { className: 'rr-zotItemList' },
          loadingItems
            ? h('p', { className: 'rr-pipelineNote', style: { textAlign: 'center', padding: 24 } }, '正在查询 Zotero 文献库…')
            : !items.length
              ? h('p', { className: 'rr-pipelineNote', style: { textAlign: 'center', padding: 24 } }, '当前筛选下没有匹配文献。')
              : items.map(item =>
                  h(
                    'div',
                    { key: item.key, className: 'rr-zotItemCard' },
                    h('div', { className: 'rr-zotItemTitle' }, item.title),
                    h(
                      'div',
                      { className: 'rr-zotItemMeta' },
                      item.creators ? h('span', null, item.creators) : null,
                      item.year ? h('span', null, `(${item.year})`) : null,
                      item.publication ? h('span', null, `· ${item.publication}`) : null,
                      item.citekey ? h('code', null, `@${item.citekey}`) : h('code', null, item.key),
                      (item.dshTasks ?? []).map(dt =>
                        h(
                          'span',
                          { key: dt.taskId, className: 'rr-zotBadge rr-zotBadgeOk' },
                          `已在 DSH · ${dt.published ? '已发布' : zoteroStatusLabel(dt.status)}`
                        )
                      )
                    ),
                    item.tags?.length
                      ? h(
                          'div',
                          { className: 'rr-zotItemTags' },
                          item.tags.slice(0, 8).map(tag =>
                            h(
                              'span',
                              {
                                key: tag,
                                className: `rr-zotTagPill ${/^DSH\//i.test(tag) ? 'rr-zotTagPillDsh' : ''}`,
                              },
                              tag
                            )
                          )
                        )
                      : null,
                    mode === 'import'
                      ? h(
                          'div',
                          { className: 'rr-zotAttRow' },
                          item.attachments?.length
                            ? item.attachments.map(att => {
                                const token = `${item.key}:${att.key}`
                                const isBusy = importingKey === token
                                return h(
                                  'button',
                                  {
                                    key: att.key,
                                    type: 'button',
                                    className: 'rr-zotAttBtn',
                                    disabled: Boolean(importingKey),
                                    onClick: () => handleImportAttachment(item, att),
                                    title: att.filename,
                                  },
                                  h('span', null, isBusy ? '正在导入 PDF…' : `导入 ${att.type.toUpperCase()}：${att.filename}`)
                                )
                              })
                            : h('span', { className: 'rr-pipelineNote', style: { margin: 0 } }, '此条目无本地 PDF/MD 附件')
                        )
                      : h(
                          'div',
                          { className: 'rr-zotAttRow' },
                          button(
                            importingKey === item.key ? '正在关联并回标…' : '关联此 Zotero 条目',
                            () => handleLinkItem(item),
                            'rr-buttonPrimary',
                            { disabled: Boolean(importingKey) }
                          )
                        )
                  )
                )
        )
      )
    )
  )
}

function ZoteroConfigCard({ api, setMessage }) {
  const [status, setStatus] = useState(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [apiKeyInput, setApiKeyInput] = useState('')
  const [autoSync, setAutoSync] = useState(true)
  const [writeExtraPointer, setWriteExtraPointer] = useState(true)
  const [tagProcessing, setTagProcessing] = useState('DSH/处理中')
  const [tagTranscribed, setTagTranscribed] = useState('DSH/已转写')
  const [tagTranslated, setTagTranslated] = useState('DSH/已翻译')
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')

  const hydrate = useCallback(st => {
    setStatus(st)
    const s = st?.settings ?? {}
    setAutoSync(s.autoSync !== false)
    setWriteExtraPointer(s.writeExtraPointer !== false)
    setTagProcessing(s.tagProcessing || 'DSH/处理中')
    setTagTranscribed(s.tagTranscribed || 'DSH/已转写')
    setTagTranslated(s.tagTranslated || 'DSH/已翻译')
  }, [])

  const reload = useCallback(async () => {
    setLoading(true)
    setErr('')
    try {
      const st = await api('/zotero/status')
      hydrate(st)
    } catch (e) {
      setErr(e.message)
    } finally {
      setLoading(false)
    }
  }, [api, hydrate])

  useEffect(() => {
    reload()
  }, [reload])

  const saveConfig = async () => {
    setSaving(true)
    setErr('')
    setNote('')
    try {
      const body = {
        autoSync,
        writeExtraPointer,
        tagProcessing: tagProcessing.trim() || 'DSH/处理中',
        tagTranscribed: tagTranscribed.trim() || 'DSH/已转写',
        tagTranslated: tagTranslated.trim() || 'DSH/已翻译',
        ...(apiKeyInput.trim() ? { apiKey: apiKeyInput.trim() } : {}),
      }
      const next = await api('/zotero/config', 'POST', body)
      hydrate(next)
      setApiKeyInput('')
      const msg = next.webSaved
        ? `已保存并校验 Zotero Web API Key（${next.webSaved.username || next.webSaved.userId}，与 zot.py 共用配置）`
        : 'Zotero 联动配置已保存'
      setNote(msg)
      setMessage?.(msg)
    } catch (e) {
      setErr(e.message)
    } finally {
      setSaving(false)
    }
  }

  const syncPending = async () => {
    setSaving(true)
    setErr('')
    setNote('')
    try {
      const res = await api('/zotero/sync-pending', 'POST', {})
      const msg = `待回标任务同步完成：成功 ${res.synced} 篇${res.failed ? `，失败 ${res.failed} 篇` : ''}`
      setNote(msg)
      setMessage?.(msg)
      await reload()
    } catch (e) {
      setErr(e.message)
    } finally {
      setSaving(false)
    }
  }

  return h(
    'section',
    { className: 'rr-zotConfigCard' },
    h(
      'div',
      { className: 'rr-sectionHead' },
      h('h3', { style: { margin: 0 } }, 'Zotero 文献库联动（双通道，与 zot.py 互通）'),
      button(loading ? '检测中…' : '刷新状态', reload, 'rr-buttonQuiet', { disabled: loading || saving })
    ),
    h(
      'div',
      { className: 'rr-zotStatusGrid' },
      h(
        'div',
        { className: 'rr-zotStatusTile' },
        h('strong', null, '1. 本地官方 API（读文献与 PDF）'),
        status?.local?.ok
          ? h('span', { className: 'rr-zotStatusOk' }, `已连接 · ${status.local.collectionsCount} 个分类`)
          : h('span', { className: 'rr-zotStatusErr' }, status?.local?.error || '未连接 (127.0.0.1:23119)')
      ),
      h(
        'div',
        { className: 'rr-zotStatusTile' },
        h('strong', null, '2. Better BibTeX（citekey）'),
        status?.bbt?.ok
          ? h('span', { className: 'rr-zotStatusOk' }, '已连接 · citekey 可用')
          : h('span', { className: 'rr-zotStatusWarn' }, '未响应（回退读 Extra）')
      ),
      h(
        'div',
        { className: 'rr-zotStatusTile' },
        h('strong', null, '3. 官方 Web API v3（写标签与 Extra）'),
        status?.web?.ok && status?.web?.write
          ? h('span', { className: 'rr-zotStatusOk' }, `已授权写权限 · ${status.web.username || status.web.userId} (${status.web.keyHint})`)
          : status?.web?.configured
            ? h('span', { className: 'rr-zotStatusErr' }, status.web.error || '密钥缺少写权限')
            : h('span', { className: 'rr-zotStatusWarn' }, '尚未配置 API Key（写入需配置，与 zot.py 共用 ~/.config/zotero/api.json）')
      )
    ),
    h(
      'div',
      { className: 'rr-pipelineFields' },
      h(
        'label',
        { style: { gridColumn: '1 / -1' } },
        'Zotero Web API Key（留空保持不变；保存后同时生效于 zot.py）',
        h('input', {
          type: 'password',
          autoComplete: 'new-password',
          value: apiKeyInput,
          placeholder: status?.web?.configured ? `已配置 (${status.web.keyHint})，输入新 Key 可覆盖` : '在 zotero.org/settings/keys/new 创建（勾选 library & write）',
          onChange: e => setApiKeyInput(e.target.value),
        })
      ),
      h('label', null, '处理中标签', h('input', { value: tagProcessing, onChange: e => setTagProcessing(e.target.value) })),
      h('label', null, '转写完成标签', h('input', { value: tagTranscribed, onChange: e => setTagTranscribed(e.target.value) })),
      h('label', null, '翻译完成标签', h('input', { value: tagTranslated, onChange: e => setTagTranslated(e.target.value) }))
    ),
    h(
      'div',
      { style: { display: 'flex', flexWrap: 'wrap', gap: 14, alignItems: 'center' } },
      h(
        'label',
        { className: 'rr-checkLabel', style: { margin: 0 } },
        h('input', { type: 'checkbox', checked: autoSync, onChange: e => setAutoSync(e.target.checked) }),
        '随流水线阶段自动更新 Zotero 标签（互斥推进）'
      ),
      h(
        'label',
        { className: 'rr-checkLabel', style: { margin: 0 } },
        h('input', { type: 'checkbox', checked: writeExtraPointer, onChange: e => setWriteExtraPointer(e.target.checked) }),
        '同步在 Extra 字段写入 DSH 指针（保留原有内容）'
      )
    ),
    note ? h('p', { className: 'rr-pipelineNote', style: { margin: 0, color: '#047857' } }, note) : null,
    err ? h('p', { className: 'rr-pipelineNote', style: { margin: 0, color: '#dc2626' } }, err) : null,
    h(
      'div',
      { className: 'rr-rowActions' },
      button(saving ? '保存中…' : '保存 Zotero 配置', saveConfig, 'rr-buttonPrimary', { disabled: saving }),
      status?.pendingCount > 0
        ? button(`补同步待回标任务 (${status.pendingCount})`, syncPending, 'rr-buttonQuiet', { disabled: saving })
        : null,
      h(
        'a',
        {
          className: 'rr-button rr-buttonQuiet',
          href: 'https://www.zotero.org/settings/keys/new',
          target: '_blank',
          rel: 'noopener noreferrer',
        },
        '获取 Zotero API Key ↗'
      )
    )
  )
}

function ZoteroTaskBar({ task, api, setTask, setMessage, setServices, onOpenLinkPicker }) {
  const [syncing, setSyncing] = useState(false)
  if (!task) return null
  const z = task.zotero

  if (!z?.itemKey) {
    return h(
      'div',
      { className: 'rr-zotTaskBar' },
      h(
        'div',
        { className: 'rr-zotTaskBarMain' },
        h('span', { className: 'rr-zotBadge' }, 'Zotero 未关联'),
        h('span', { className: 'rr-pipelineNote', style: { margin: 0 } }, '关联后可一键跳回 Zotero，并在转写/翻译完成时自动打标签与写 Extra 指针')
      ),
      h(
        'div',
        { className: 'rr-zotTaskBarActions' },
        button('关联 Zotero 条目', () => onOpenLinkPicker?.(task), 'rr-detailActionBtn')
      )
    )
  }

  const doSync = async () => {
    setSyncing(true)
    try {
      const res = await api(`/zotero/tasks/${encodeURIComponent(task.id)}/sync`, 'POST', {})
      if (res.task) setTask?.(res.task)
      setMessage?.(
        res.updated
          ? `已同步到 Zotero：标签「${res.tag}」${res.extraWritten ? ' + Extra 指针' : ''}`
          : `Zotero 标记已是最新（${res.tag}）`
      )
    } catch (e) {
      setMessage?.(`Zotero 同步失败：${e.message}`)
    } finally {
      setSyncing(false)
    }
  }

  const doUnlink = async () => {
    if (!window.confirm('取消此任务与 Zotero 条目的关联？（不会删除 Zotero 中已有标签）')) return
    setSyncing(true)
    try {
      const res = await api(`/zotero/tasks/${encodeURIComponent(task.id)}/link`, 'POST', { itemKey: null })
      if (res.task) setTask?.(res.task)
      setMessage?.('已取消 Zotero 关联')
    } catch (e) {
      setMessage?.(e.message)
    } finally {
      setSyncing(false)
    }
  }

  return h(
    'div',
    { className: 'rr-zotTaskBar' },
    h(
      'div',
      { className: 'rr-zotTaskBarMain' },
      h('span', { className: 'rr-zotBadge' }, z.citekey ? `Zotero @${z.citekey}` : `Zotero ${z.itemKey}`),
      z.lastSyncedTag
        ? h('span', { className: 'rr-zotBadge rr-zotBadgeOk' }, `✓ ${z.lastSyncedTag}`)
        : null,
      z.pendingSync
        ? h(
            'span',
            {
              className: 'rr-zotBadge rr-zotBadgePending',
              title: z.lastError || '待回标到 Zotero',
            },
            '待同步标记'
          )
        : null,
      z.lastError && z.pendingSync
        ? h('span', { className: 'rr-pipelineNote', style: { margin: 0, color: '#b45309' } }, z.lastError)
        : null
    ),
    h(
      'div',
      { className: 'rr-zotTaskBarActions' },
      h('a', { className: 'rr-zotTaskBarLink', href: `zotero://select/library/items/${encodeURIComponent(z.itemKey)}` }, '在 Zotero 中打开 ↗'),
      button(syncing ? '同步中…' : '同步标记', doSync, 'rr-detailActionBtn', { disabled: syncing }),
      z.pendingSync && String(z.lastError || '').includes('API Key')
        ? button('配置 API Key', () => setServices?.(true), 'rr-detailActionBtn')
        : null,
      button('更换', () => onOpenLinkPicker?.(task), 'rr-detailActionBtn', { disabled: syncing }),
      button('解绑', doUnlink, 'rr-detailActionBtn', { disabled: syncing })
    )
  )
}
