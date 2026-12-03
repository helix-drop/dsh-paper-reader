function cloudModelsFromStatus(cloudStatus) {
  const groups = cloudStatus?.modelCatalog?.groups ?? []
  return groups.flatMap(g =>
    (g.models ?? []).map(m => ({
      key: `${g.id}/${m.id}`,
      id: `${g.id}:${m.id}`,
      value: `${g.id}/${m.id}`,
      name: `${g.name || g.id} · ${m.name || m.id}`,
      providerId: g.id,
      providerName: g.name || g.id,
      modelId: m.id,
      modelName: m.name || m.id,
      inputModalities: m.inputModalities ?? ['text', 'image'],
      vision: !m.inputModalities || m.inputModalities.includes('image'),
    }))
  )
}

function cloudToSlash(v) {
  if (!v) return ''
  if (v.includes('/')) return v
  const i = v.indexOf(':')
  return i > 0 ? `${v.slice(0, i)}/${v.slice(i + 1)}` : v
}

function cloudToColon(v) {
  if (!v) return ''
  if (v.includes(':')) return v
  const i = v.indexOf('/')
  return i > 0 ? `${v.slice(0, i)}:${v.slice(i + 1)}` : v
}

function cloudQuotaBadge(cloudStatus) {
  const quotas = cloudStatus?.providerQuotas
  if (!quotas || typeof quotas !== 'object') return null
  const entries = Object.values(quotas).filter(q => q && q.supported)
  if (!entries.length) return null
  const q = entries[0]
  const parts = []
  if (q.rolling) parts.push(`5h ${Math.round(q.rolling.percent)}%`)
  if (q.weekly) parts.push(`周 ${Math.round(q.weekly.percent)}%`)
  if (q.monthly) parts.push(`月 ${Math.round(q.monthly.percent)}%`)
  const resetStr = q.exhausted && q.resetsAt
    ? ` · ${new Date(q.resetsAt).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })} 重置`
    : ''
  const maxPct = Math.max(q.rolling?.percent ?? 0, q.weekly?.percent ?? 0, q.monthly?.percent ?? 0)
  const cls = q.exhausted ? 'is-warn' : maxPct >= 85 ? 'is-warn' : 'is-ok'
  return h(
    'span',
    {
      className: `rr-cloudPill ${cls}`,
      title: `实时额度更新时间：${q.fetchedAt ? new Date(q.fetchedAt).toLocaleTimeString('zh-CN', { hour12: false }) : ''}`,
    },
    `${q.exhausted ? '⚠ ' : ''}${q.provider} 额度：${parts.join(' · ')}${resetStr}`
  )
}

function cloudDefaultModelKey(cloudStatus) {
  const d = cloudStatus?.modelCatalog?.default
  return d?.provider && d?.model ? `${d.provider}/${d.model}` : ''
}

function cloudDefaultTranscriptionModelKey(cloudStatus) {
  return cloudToSlash(cloudStatus?.config?.defaultTranscriptionModel) || cloudDefaultModelKey(cloudStatus)
}

function cloudDefaultTranslationModelKey(cloudStatus) {
  return cloudToSlash(cloudStatus?.config?.defaultTranslationModel) || cloudDefaultModelKey(cloudStatus)
}

async function dispatchCloudFromPanel({ api, task, cloudStatus, stage, options = {}, setTask, setMessage }) {
  if (!cloudStatus?.configured) throw new Error('尚未绑定云服务器，请先在首页「云同步」配置云服务器地址与密钥')
  if (!cloudStatus?.reachable) throw new Error('云服务器尚未升级或无法连接（请先在云主机更新并重启 sync-server）')
  if (!cloudStatus?.enabled || !cloudStatus?.modelsConfigured) {
    throw new Error('云服务器尚未启用云端流水线或未配置 LLM API 模型，请在左下角「服务设置」中完成配置')
  }
  const tx = cloudToSlash(task?.cloudExecution?.models?.workerId) || cloudDefaultTranscriptionModelKey(cloudStatus)
  const tr = cloudToSlash(task?.cloudExecution?.models?.translationModel) || cloudDefaultTranslationModelKey(cloudStatus)
  const rv = cloudToSlash(task?.cloudExecution?.models?.reviewModel) || tr || tx
  const models = {}
  if (tx) models.workerId = cloudToColon(tx)
  if (tr) models.translationModel = tr
  if (rv) {
    models.reviewModel = rv
    models.orchestratorModel = rv
  }
  const updated = await api(`/tasks/${task.id}/cloud/dispatch`, 'POST', {
    stage,
    options,
    models,
  })
  setTask(updated)
  setMessage('已派发至云服务端后台执行；可在「⚡ 实时查看云端会话」或手机端查看进度，关机不中断。')
  return updated
}

function CloudPipelineConfigCard({ api, cloudStatus, setCloudStatus, setMessage }) {
  const [enabled, setEnabled] = useState(false)
  const [defaultTranscriptionModel, setDefaultTranscriptionModel] = useState('')
  const [defaultTranslationModel, setDefaultTranslationModel] = useState('')
  const [concurrency, setConcurrency] = useState(16)
  const [providers, setProviders] = useState([])
  const [ocrKeys, setOcrKeys] = useState({ paddle: '', mineru: '' })
  const [saving, setSaving] = useState(false)
  const [testingId, setTestingId] = useState('')
  const [statusNote, setStatusNote] = useState('')
  const [errorNote, setErrorNote] = useState('')

  const hydrate = useCallback(st => {
    const cfg = st?.config
    setEnabled(Boolean(cfg?.enabled ?? st?.enabled))
    setDefaultTranscriptionModel(cfg?.defaultTranscriptionModel || cfg?.defaultModel || cloudDefaultModelKey(st) || '')
    setDefaultTranslationModel(cfg?.defaultTranslationModel || cfg?.defaultModel || cloudDefaultModelKey(st) || '')
    setConcurrency(cfg?.translationConcurrency ?? 16)
    setProviders(
      (cfg?.providers ?? []).map(p => ({
        id: p.id,
        name: p.name || p.id,
        protocol: p.protocol || 'openai',
        baseUrl: p.baseUrl || '',
        apiKey: '',
        hasApiKey: Boolean(p.hasApiKey),
        apiKeyHint: p.apiKeyHint || '',
        enabled: p.enabled !== false,
        source: p.source || 'config',
        modelsText: (p.models ?? []).map(m => m.id).join(', '),
      }))
    )
  }, [])

  useEffect(() => {
    if (cloudStatus) hydrate(cloudStatus)
  }, [cloudStatus, hydrate])

  const reload = async () => {
    setSaving(true)
    setErrorNote('')
    try {
      const next = await api('/cloud-execution/status')
      setCloudStatus(next)
      hydrate(next)
      setStatusNote('已刷新云服务器流水线状态')
    } catch (e) {
      setErrorNote(e.message)
    } finally {
      setSaving(false)
    }
  }

  const addProvider = () => {
    const idx = providers.length + 1
    setProviders(prev => [
      ...prev,
      {
        id: `provider-${idx}`,
        name: `云端接口 ${idx}`,
        protocol: 'openai',
        baseUrl: 'https://api.openai.com/v1',
        apiKey: '',
        hasApiKey: false,
        apiKeyHint: '',
        enabled: true,
        source: 'config',
        modelsText: 'gpt-4.1, gpt-4o',
      },
    ])
  }

  const updateProvider = (index, field, value) => {
    setProviders(prev => prev.map((p, i) => (i === index ? { ...p, [field]: value } : p)))
  }

  const removeProvider = index => {
    setProviders(prev => prev.filter((_, i) => i !== index))
  }

  const buildProviderPayload = p => ({
    id: String(p.id || '').trim(),
    name: String(p.name || p.id || '').trim(),
    protocol: p.protocol || 'openai',
    baseUrl: String(p.baseUrl || '').trim(),
    ...(p.apiKey?.trim() ? { apiKey: p.apiKey.trim() } : {}),
    enabled: p.enabled !== false,
    models: String(p.modelsText || '')
      .split(/[\n,]+/)
      .map(s => s.trim())
      .filter(Boolean)
      .map(id => ({ id, name: id, vision: true })),
  })

  const handleSave = async () => {
    setSaving(true)
    setErrorNote('')
    setStatusNote('')
    try {
      const payload = {
        enabled,
        defaultModel: defaultTranscriptionModel.trim(),
        defaultTranscriptionModel: defaultTranscriptionModel.trim(),
        defaultTranslationModel: defaultTranslationModel.trim(),
        translationConcurrency: Number(concurrency) || 16,
        providers: providers.filter(p => p.source !== 'env' || p.apiKey?.trim()).map(buildProviderPayload),
        ocr: {
          ...(ocrKeys.paddle.trim() ? { paddle: { apiKey: ocrKeys.paddle.trim() } } : {}),
          ...(ocrKeys.mineru.trim() ? { mineru: { apiKey: ocrKeys.mineru.trim() } } : {}),
        },
      }
      const next = await api('/cloud-execution/config', 'POST', payload)
      setCloudStatus(next)
      hydrate(next)
      setOcrKeys({ paddle: '', mineru: '' })
      setStatusNote('云端流水线配置已保存至云服务器（密钥以 0600 加密权限持久化）')
      setMessage?.('云端流水线配置已更新')
    } catch (e) {
      setErrorNote(e.message)
    } finally {
      setSaving(false)
    }
  }

  const handleTest = async p => {
    setTestingId(p.id)
    setErrorNote('')
    setStatusNote('')
    try {
      const res = await api('/cloud-execution/test-provider', 'POST', buildProviderPayload(p))
      setStatusNote(`✓ 供应商 ${res.provider} (${res.model}) 连通成功，耗时 ${res.latencyMs} ms`)
    } catch (e) {
      setErrorNote(`测试失败（${p.id}）：${e.message}`)
    } finally {
      setTestingId('')
    }
  }

  const configured = Boolean(cloudStatus?.configured)
  const reachable = Boolean(cloudStatus?.reachable)
  const allModelKeys = providers.flatMap(p =>
    String(p.modelsText || '')
      .split(/[\n,]+/)
      .map(s => s.trim())
      .filter(Boolean)
      .map(m => `${p.id}/${m}`)
  )

  return h(
    'div',
    { className: 'rr-cloudConfigBox' },
    h(
      'div',
      { className: 'rr-sectionHead' },
      h('h3', null, '☁ 云端流水线执行引擎（方案 A）'),
      button(saving ? '刷新中…' : '刷新状态', reload, 'rr-buttonQuiet', { disabled: saving })
    ),
    !configured
      ? h('p', { className: 'rr-taskWarning' }, '尚未配置云服务器地址与同步密钥，请先在首页右上角「云同步」中绑定云服务器。')
      : !reachable
        ? h('p', { className: 'rr-taskWarning' }, `无法连接云服务器流水线接口：${cloudStatus?.error || '请确认云服务器已升级并运行'}`)
        : h(
            React.Fragment,
            null,
            h(
              'div',
              { className: 'rr-cloudPillRow' },
              h('span', { className: `rr-cloudPill ${cloudStatus.enabled ? 'is-ok' : ''}` }, cloudStatus.enabled ? '✓ 云端流水线已启用' : '未启用'),
              h('span', { className: `rr-cloudPill ${cloudStatus.modelsConfigured ? 'is-ok' : ''}` }, `可用云端模型 ${cloudStatus.modelsCount ?? 0} 个`),
              h('span', { className: `rr-cloudPill ${cloudStatus.markdownPipelineReady ? 'is-ok' : ''}` }, 'Markdown / 翻译 / 审校就绪'),
              h('span', { className: `rr-cloudPill ${cloudStatus.pdfPipelineReady ? 'is-ok' : 'is-warn'}` }, cloudStatus.pdfPipelineReady ? 'PDF 转写脚本就绪' : 'PDF 转写脚本未挂载'),
              cloudQuotaBadge(cloudStatus)
            ),
            !cloudStatus.pdfPipelineReady && cloudStatus.missingPdfScripts?.length
              ? h('p', { className: 'rr-pipelineNote', style: { marginTop: 6 } }, `提示：Markdown 任务及翻译/审校阶段可直接在云端执行；如需云端直接转写 PDF，请在云服务器挂载 CLOUD_PIPELINE_SCRIPTS_DIR（缺少：${cloudStatus.missingPdfScripts.join('、')}）。`)
              : null,
            h(
              'div',
              { className: 'rr-pipelineFields', style: { marginTop: 10 } },
              h(
                'label',
                { style: { flexDirection: 'row', alignItems: 'center', gap: 8 } },
                h('input', { type: 'checkbox', style: { width: 'auto' }, checked: enabled, onChange: e => setEnabled(e.target.checked) }),
                '允许任务在云服务端后台执行'
              ),
              h(
                'label',
                null,
                '默认转写模型（Stage 1 视觉）',
                h(
                  'select',
                  { value: defaultTranscriptionModel, onChange: e => setDefaultTranscriptionModel(e.target.value) },
                  h('option', { value: '' }, '自动选第一个可用模型'),
                  allModelKeys.map(k => h('option', { key: k, value: k }, k))
                )
              ),
              h(
                'label',
                null,
                '默认翻译模型（Stage 2 术语 + 翻译）',
                h(
                  'select',
                  { value: defaultTranslationModel, onChange: e => setDefaultTranslationModel(e.target.value) },
                  h('option', { value: '' }, '自动选第一个可用模型'),
                  allModelKeys.map(k => h('option', { key: k, value: k }, k))
                )
              ),
              h(
                'label',
                null,
                '云端翻译并发度',
                h(
                  'select',
                  { value: concurrency, onChange: e => setConcurrency(Number(e.target.value)) },
                  [1, 2, 4, 6, 8, 12, 16].map(n => h('option', { key: n, value: n }, `${n} 块并行`))
                )
              )
            ),
            h(
              'div',
              { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', margin: '12px 0 8px' } },
              h('strong', { style: { fontSize: 13 } }, '云端 LLM API 供应商（直连官方或兼容中转站）'),
              button('+ 添加供应商', addProvider, 'rr-buttonQuiet')
            ),
            providers.length
              ? providers.map((p, idx) =>
                  h(
                    'div',
                    { key: idx, className: 'rr-cloudProviderCard' },
                    h(
                      'div',
                      { className: 'rr-pipelineFields' },
                      h('label', null, '标识 ID', h('input', { value: p.id, onChange: e => updateProvider(idx, 'id', e.target.value), placeholder: '如 openai / deepseek / relay' })),
                      h('label', null, '显示名称', h('input', { value: p.name, onChange: e => updateProvider(idx, 'name', e.target.value), placeholder: '供应商名称' })),
                      h(
                        'label',
                        null,
                        '接口协议',
                        h(
                          'select',
                          { value: p.protocol, onChange: e => updateProvider(idx, 'protocol', e.target.value) },
                          h('option', { value: 'openai' }, 'OpenAI 兼容 (/chat/completions)'),
                          h('option', { value: 'anthropic' }, 'Anthropic Messages'),
                          h('option', { value: 'gemini' }, 'Google Gemini')
                        )
                      ),
                      h('label', null, 'Base URL', h('input', { value: p.baseUrl, onChange: e => updateProvider(idx, 'baseUrl', e.target.value), placeholder: 'https://api.openai.com/v1' })),
                      h(
                        'label',
                        null,
                        `API Key${p.hasApiKey ? `（已存 ${p.apiKeyHint}）` : ''}`,
                        h('input', {
                          type: 'password',
                          autoComplete: 'new-password',
                          value: p.apiKey,
                          onChange: e => updateProvider(idx, 'apiKey', e.target.value),
                          placeholder: p.hasApiKey ? '留空保留已存密钥' : '粘贴 API Key',
                        })
                      ),
                      h('label', null, '模型列表（逗号分隔）', h('input', { value: p.modelsText, onChange: e => updateProvider(idx, 'modelsText', e.target.value), placeholder: 'gpt-4.1, gemini-2.5-pro' }))
                    ),
                    h(
                      'div',
                      { className: 'rr-rowActions', style: { marginTop: 8 } },
                      button(testingId === p.id ? '测试中…' : '测试连通', () => handleTest(p), 'rr-buttonQuiet', { disabled: saving || Boolean(testingId) }),
                      p.source !== 'env' ? button('删除', () => removeProvider(idx), 'rr-buttonQuiet', { disabled: saving }) : h('span', { className: 'rr-pipelineNote', style: { margin: 0 } }, '来自环境变量')
                    )
                  )
                )
              : h('p', { className: 'rr-pipelineNote' }, '尚未配置云端 LLM 供应商；点击「+ 添加供应商」或在云服务器设置 CLOUD_OPENAI_API_KEY 等环境变量。'),
            h(
              'details',
              { style: { marginTop: 10 } },
              h('summary', null, '云端 OCR 密钥（可选，仅扫描件兜底时使用）'),
              h(
                'div',
                { className: 'rr-pipelineFields', style: { marginTop: 8 } },
                h(
                  'label',
                  null,
                  `PaddleOCR${cloudStatus.config?.ocr?.paddle?.configured ? '（已配置）' : '（未配置）'}`,
                  h('input', { type: 'password', autoComplete: 'new-password', value: ocrKeys.paddle, onChange: e => setOcrKeys({ ...ocrKeys, paddle: e.target.value }), placeholder: '留空保持不变' })
                ),
                h(
                  'label',
                  null,
                  `MinerU${cloudStatus.config?.ocr?.mineru?.configured ? '（已配置）' : '（未配置）'}`,
                  h('input', { type: 'password', autoComplete: 'new-password', value: ocrKeys.mineru, onChange: e => setOcrKeys({ ...ocrKeys, mineru: e.target.value }), placeholder: '留空保持不变' })
                )
              )
            ),
            errorNote ? h('p', { role: 'alert', className: 'rr-taskWarning', style: { marginTop: 8 } }, errorNote) : null,
            statusNote ? h('p', { role: 'status', className: 'rr-pipelineNote', style: { color: '#15803d', marginTop: 8 } }, statusNote) : null,
            h(
              'div',
              { className: 'rr-rowActions', style: { marginTop: 10 } },
              button(saving ? '保存中…' : '保存云端流水线配置', handleSave, 'rr-buttonPrimary', { disabled: saving })
            )
          )
  )
}

function NewTaskExecutionTargetSection({ form, setForm, cloudStatus, onOpenCloudConfig }) {
  const isCloud = form.executionTarget === 'cloud'
  const cloudModels = useMemo(() => cloudModelsFromStatus(cloudStatus), [cloudStatus])
  const cloudReady = Boolean(cloudStatus?.enabled && cloudStatus?.modelsConfigured)
  const reviewMode = form.cloudReviewMode || 'local-agy'

  return h(
    'div',
    { className: 'rr-execTargetSection' },
    h(
      'div',
      { className: 'rr-execTargetRow' },
      h('span', { className: 'rr-fieldTitle' }, '执行位置'),
      h(
        'div',
        { className: 'rr-execToggle', role: 'radiogroup', 'aria-label': '流水线执行位置' },
        h(
          'button',
          {
            type: 'button',
            className: `rr-execToggleBtn ${!isCloud ? 'is-active' : ''}`,
            onClick: () => setForm(prev => ({ ...prev, executionTarget: 'local' })),
          },
          '本地 DSH'
        ),
        h(
          'button',
          {
            type: 'button',
            className: `rr-execToggleBtn ${isCloud ? 'is-active' : ''}`,
            onClick: () => setForm(prev => ({
              ...prev,
              executionTarget: 'cloud',
              cloudTranscriptionModel: prev.cloudTranscriptionModel || prev.cloudModel || cloudDefaultTranscriptionModelKey(cloudStatus),
              cloudTranslationModel: prev.cloudTranslationModel || cloudDefaultTranslationModelKey(cloudStatus),
              cloudReviewMode: prev.cloudReviewMode || 'local-agy',
            })),
          },
          '☁ 云服务端'
        )
      )
    ),
    isCloud
      ? h(
          'div',
          { style: { marginTop: 8 } },
          cloudReady
            ? h(
                React.Fragment,
                null,
                h(
                  'div',
                  { className: 'rr-fieldBlock', style: { marginBottom: 6 } },
                  h('span', { className: 'rr-fieldTitle' }, '云端转写模型（Stage 1 视觉识别）'),
                  h(ProviderModelSelect, {
                    ariaLabel: '新任务云端转写模型',
                    options: cloudModels,
                    value: form.cloudTranscriptionModel || form.cloudModel || cloudDefaultTranscriptionModelKey(cloudStatus),
                    onChange: val => setForm(prev => ({ ...prev, cloudTranscriptionModel: val })),
                    emptyLabel: '使用云端默认转写模型',
                    modelPlaceholder: '选择转写模型',
                    compact: true,
                  })
                ),
                h(
                  'div',
                  { className: 'rr-fieldBlock', style: { marginBottom: 6 } },
                  h('span', { className: 'rr-fieldTitle' }, '云端翻译模型（Stage 2 术语 + 翻译）'),
                  h(ProviderModelSelect, {
                    ariaLabel: '新任务云端翻译模型',
                    options: cloudModels,
                    value: form.cloudTranslationModel || cloudDefaultTranslationModelKey(cloudStatus),
                    onChange: val => setForm(prev => ({ ...prev, cloudTranslationModel: val })),
                    emptyLabel: '使用云端默认翻译模型',
                    modelPlaceholder: '选择翻译模型',
                    compact: true,
                  })
                ),
                reviewMode === 'cloud'
                  ? h(
                      'div',
                      { className: 'rr-fieldBlock', style: { marginBottom: 6 } },
                      h('span', { className: 'rr-fieldTitle' }, '云端审校模型（Stage 3 云端直连审校）'),
                      h(ProviderModelSelect, {
                        ariaLabel: '新任务云端审校模型',
                        options: cloudModels,
                        value: form.cloudReviewModel || form.cloudTranslationModel || cloudDefaultTranslationModelKey(cloudStatus),
                        onChange: val => setForm(prev => ({ ...prev, cloudReviewModel: val })),
                        emptyLabel: '沿用翻译模型',
                        modelPlaceholder: '选择审校模型',
                        compact: true,
                      })
                    )
                  : null,
                h(
                  'div',
                  { className: 'rr-execTargetRow', style: { marginBottom: 6 } },
                  h('span', { className: 'rr-fieldTitle' }, '审校方式'),
                  h(
                    'div',
                    { className: 'rr-execToggle', role: 'radiogroup', 'aria-label': '审校方式' },
                    h(
                      'button',
                      {
                        type: 'button',
                        className: `rr-execToggleBtn ${reviewMode === 'local-agy' ? 'is-active' : ''}`,
                        onClick: () => setForm(prev => ({ ...prev, cloudReviewMode: 'local-agy' })),
                      },
                      '本地 agy 审校'
                    ),
                    h(
                      'button',
                      {
                        type: 'button',
                        className: `rr-execToggleBtn ${reviewMode === 'cloud' ? 'is-active' : ''}`,
                        onClick: () => setForm(prev => ({ ...prev, cloudReviewMode: 'cloud' })),
                      },
                      '☁ 云端直连审校'
                    )
                  )
                ),
                h(
                  'label',
                  { className: 'rr-checkLabel' },
                  h('input', {
                    type: 'checkbox',
                    checked: Boolean(form.cloudAutoChain),
                    onChange: e => setForm(prev => ({ ...prev, cloudAutoChain: e.target.checked })),
                  }),
                  reviewMode === 'local-agy'
                    ? '创建后云端自动跑到译检完成（转写 → 术语 → 翻译 → 译检，完成后回本地 agy 审校）'
                    : '创建后云端全自动链式托管（转写 → 翻译 → 云端审校 → 发布到云书库）'
                ),
                h('p', { className: 'rr-pipelineNote', style: { margin: '4px 0 0' } }, '源文件将自动上传至云服务器，关闭电脑后云端继续后台执行。')
              )
            : h(
                'div',
                { className: 'rr-taskWarning', style: { margin: '4px 0 0', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 } },
                h('span', null, cloudStatus?.configured ? '云端流水线尚未启用或未配置 API 模型。' : '尚未绑定云服务器，请先配置云同步与云端模型。'),
                button('去配置', onOpenCloudConfig, 'rr-detailActionBtn')
              )
        )
      : null
  )
}

function CloudTaskExecutionBar({ task, cloudStatus, api, act, setTask, setMessage, setServices, busy, nextAction }) {
  const [transcriptionModel, setTranscriptionModel] = useState('')
  const [translationModel, setTranslationModel] = useState('')
  const [reviewModel, setReviewModel] = useState('')
  const [reviewMode, setReviewMode] = useState('local-agy')
  const [liveOpen, setLiveOpen] = useState(false)
  const cloudModels = useMemo(() => cloudModelsFromStatus(cloudStatus), [cloudStatus])
  const isCloud = task?.executionTarget === 'cloud'
  const ce = task?.cloudExecution
  const isCloudRunning = isCloud && (task.state === 'running' || ce?.state === 'running' || ce?.autoChaining)
  const cloudReady = Boolean(cloudStatus?.enabled && cloudStatus?.modelsConfigured)

  useEffect(() => {
    setLiveOpen(false)
  }, [task?.id])

  useEffect(() => {
    const savedTx = cloudToSlash(ce?.models?.workerId) || cloudDefaultTranscriptionModelKey(cloudStatus)
    const savedTr = cloudToSlash(ce?.models?.translationModel) || cloudDefaultTranslationModelKey(cloudStatus)
    const savedRv = cloudToSlash(ce?.models?.reviewModel) || savedTr
    setTranscriptionModel(savedTx || '')
    setTranslationModel(savedTr || '')
    setReviewModel(savedRv || '')
  }, [task?.id, ce?.models?.workerId, ce?.models?.translationModel, ce?.models?.reviewModel, cloudStatus])

  if (!task || task.legacy) return null

  const effectiveTx = transcriptionModel || cloudDefaultTranscriptionModelKey(cloudStatus)
  const effectiveTr = translationModel || cloudDefaultTranslationModelKey(cloudStatus)
  const effectiveRv = reviewModel || effectiveTr || effectiveTx

  const switchTarget = target => {
    if (target === (isCloud ? 'cloud' : 'local')) return
    act(async () => {
      const updated = await api(`/tasks/${task.id}/execution-target`, 'POST', { executionTarget: target })
      setTask(updated)
      setMessage(target === 'cloud' ? '已切换为云服务端执行模式' : '已切换为本地 DSH 执行模式')
    })
  }

  const dispatchCloud = ({ autoChainAll = false } = {}) => {
    const stage = autoChainAll ? undefined : (nextAction?.stage || undefined)
    const stopBeforeReview = reviewMode === 'local-agy'
    const retryInspect = ce?.state === 'blocked' && ce?.stage === 'inspect'
    const models = {}
    if (effectiveTx) models.workerId = cloudToColon(effectiveTx)
    if (effectiveTr) models.translationModel = effectiveTr
    if (effectiveRv) {
      models.reviewModel = effectiveRv
      models.orchestratorModel = effectiveRv
    }
    act(async () => {
      const updated = await api(`/tasks/${task.id}/cloud/dispatch`, 'POST', {
        stage,
        autoChainAll,
        options: {
          ...(autoChainAll ? { reviewMode, stopBeforeReview } : {}),
          ...(retryInspect ? { reanalyze: true } : {}),
        },
        models,
      })
      setTask(updated)
      setMessage(
        autoChainAll
          ? (stopBeforeReview
              ? '已派发至云端后台执行（转写 → 翻译 → 译检），完成后自动停在审校前待拉回本地 agy 审校。'
              : '已派发至云端全自动后台托管，关闭电脑后任务仍会继续运行。')
          : '已派发当前阶段至云端执行。'
      )
    })
  }

  const syncCloud = () => act(async () => {
    const updated = await api(`/tasks/${task.id}/cloud/sync`, 'POST', { autoPull: true })
    setTask(updated)
    setMessage('已刷新云端任务状态')
  })

  const stopCloud = () => act(async () => {
    const updated = await api(`/tasks/${task.id}/cloud/stop`, 'POST', {})
    setTask(updated)
    setMessage('已发送云端停止指令')
  })

  const pullCloud = ({ switchToLocal = false } = {}) => act(async () => {
    const updated = await api(`/tasks/${task.id}/cloud/pull`, 'POST', { switchToLocal })
    setTask(updated)
    setMessage(
      switchToLocal
        ? '已拉回云端全部产物并切换回「本地 DSH」，现在可以直接启动本地 agy 审校与发布'
        : '已将云端成果拉回本地工作区'
    )
  })

  return h(
    'section',
    { className: `rr-execTargetCard ${isCloud ? 'is-cloud' : ''}` },
    h(
      'div',
      { className: 'rr-execTargetCardHead' },
      h(
        'div',
        { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } },
        h('strong', { style: { fontSize: 13 } }, '执行位置'),
        h(
          'div',
          { className: 'rr-execToggle', role: 'radiogroup', 'aria-label': '切换任务执行位置' },
          h('button', { type: 'button', className: `rr-execToggleBtn ${!isCloud ? 'is-active' : ''}`, disabled: busy || task.state === 'running', onClick: () => switchTarget('local') }, '本地 DSH'),
          h('button', { type: 'button', className: `rr-execToggleBtn ${isCloud ? 'is-active' : ''}`, disabled: busy || task.state === 'running', onClick: () => switchTarget('cloud') }, '☁ 云服务端')
        ),
        isCloud && ce?.state
          ? h('span', { className: `rr-cloudPill ${ce.state === 'running' ? 'is-running' : ce.publishedOnCloud ? 'is-ok' : ''}` }, ce.state === 'running' ? '☁ 云端运行中' : ce.publishedOnCloud ? '☁ 云端已发布' : `☁ ${ce.state}`)
          : null,
        isCloud ? cloudQuotaBadge(cloudStatus) : null
      ),
      button('云端引擎设置', () => setServices(true), 'rr-detailActionBtn')
    ),
    isCloud
      ? h(
          'div',
          { style: { marginTop: 10 } },
          !cloudReady
            ? h('p', { className: 'rr-taskWarning', style: { margin: '0 0 8px' } }, '云服务器流水线尚未启用或未配置模型，请点击右上角「云端引擎设置」完成配置。')
            : h(
                'div',
                { className: 'rr-fieldBlock', style: { marginBottom: 8 } },
                h('span', { className: 'rr-fieldTitle' }, '云端转写模型（Stage 1 视觉识别）'),
                h(ProviderModelSelect, {
                  ariaLabel: '任务云端转写模型',
                  options: cloudModels,
                  value: effectiveTx,
                  onChange: setTranscriptionModel,
                  emptyLabel: '请选择云端供应商',
                  modelPlaceholder: '请选择转写模型',
                  disabled: busy || isCloudRunning,
                  compact: true,
                }),
                h('span', { className: 'rr-fieldTitle', style: { marginTop: 8, display: 'block' } }, '云端翻译模型（Stage 2 术语 + 翻译）'),
                h(ProviderModelSelect, {
                  ariaLabel: '任务云端翻译模型',
                  options: cloudModels,
                  value: effectiveTr,
                  onChange: setTranslationModel,
                  emptyLabel: '请选择云端供应商',
                  modelPlaceholder: '请选择翻译模型',
                  disabled: busy || isCloudRunning,
                  compact: true,
                }),
                h(
                  'div',
                  { className: 'rr-execTargetRow', style: { marginTop: 8 } },
                  h('span', { className: 'rr-fieldTitle' }, '审校方式'),
                  h(
                    'div',
                    { className: 'rr-execToggle', role: 'radiogroup', 'aria-label': '云端任务审校方式' },
                    h('button', { type: 'button', className: `rr-execToggleBtn ${reviewMode === 'local-agy' ? 'is-active' : ''}`, disabled: busy || isCloudRunning, onClick: () => setReviewMode('local-agy') }, '本地 agy 审校'),
                    h('button', { type: 'button', className: `rr-execToggleBtn ${reviewMode === 'cloud' ? 'is-active' : ''}`, disabled: busy || isCloudRunning, onClick: () => setReviewMode('cloud') }, '☁ 云端直连审校')
                  )
                ),
                reviewMode === 'cloud'
                  ? h(
                      React.Fragment,
                      null,
                      h('span', { className: 'rr-fieldTitle', style: { marginTop: 8, display: 'block' } }, '云端审校模型（Stage 3 云端直连审校）'),
                      h(ProviderModelSelect, {
                        ariaLabel: '任务云端审校模型',
                        options: cloudModels,
                        value: effectiveRv,
                        onChange: setReviewModel,
                        emptyLabel: '沿用翻译模型',
                        modelPlaceholder: '请选择审校模型',
                        disabled: busy || isCloudRunning,
                        compact: true,
                      })
                    )
                  : null
              ),
          ce?.lastSyncedAt
            ? h('p', { className: 'rr-pipelineNote', style: { margin: '0 0 8px' } }, `阶段：${cloudStageLabel(ce.stage)}${cloudProgressLine(ce) ? ` · ${cloudProgressLine(ce)}` : ''} · 上次同步：${new Date(ce.lastSyncedAt).toLocaleTimeString('zh-CN', { hour12: false })}${ce.lastPulledAt ? ` · 已于 ${new Date(ce.lastPulledAt).toLocaleTimeString('zh-CN', { hour12: false })} 拉回本地` : ''}`)
            : h('p', { className: 'rr-pipelineNote', style: { margin: '0 0 8px' } }, '任务将上传至云服务器后台运行（不占用本地 DSH 会话，关机不中断），完成后可一键拉回本地或直接在手机/墨水屏阅读。'),
          h(
            'div',
            { className: 'rr-rowActions', style: { flexWrap: 'wrap', gap: 8 } },
            isCloudRunning
              ? h(
                  React.Fragment,
                  null,
                  button('⚡ 实时查看云端会话', () => setLiveOpen(true), 'rr-buttonPrimary'),
                  button('停止云端任务', stopCloud, 'rr-detailActionBtn', { disabled: busy, style: { borderColor: '#fecaca', color: '#dc2626' } }),
                  button('刷新云端进度', syncCloud, 'rr-detailActionBtn', { disabled: busy })
                )
              : h(
                  React.Fragment,
                  null,
                  button(
                    ce?.state === 'blocked'
                      ? (reviewMode === 'local-agy' ? '☁ 重新派发并跑到译检（回本地 agy 审校）' : '☁ 重新派发云端全自动托管')
                      : (reviewMode === 'local-agy' ? '☁ 云端跑到译检（回本地 agy 审校）' : '☁ 云端全自动托管'),
                    () => dispatchCloud({ autoChainAll: true }),
                    'rr-buttonPrimary',
                    { disabled: busy || !cloudReady }
                  ),
                  button(ce?.state === 'blocked' ? '重新派发当前阶段到云端' : '仅派发当前阶段到云端', () => dispatchCloud({ autoChainAll: false }), 'rr-detailActionBtn', { disabled: busy || !cloudReady }),
                  ce?.cloudTaskId ? button('⚡ 查看云端会话记录', () => setLiveOpen(true), 'rr-detailActionBtn') : null,
                  ce?.cloudTaskId ? button('刷新云端状态', syncCloud, 'rr-detailActionBtn', { disabled: busy }) : null,
                  ce?.cloudTaskId && ce?.translationPassed && !ce?.publishedOnCloud
                    ? button('📥 拉回本地并切换本地 agy 审校', () => pullCloud({ switchToLocal: true }), 'rr-buttonPrimary', { disabled: busy })
                    : null,
                  ce?.cloudTaskId ? button('拉回成果到本地', () => pullCloud({ switchToLocal: false }), ce.publishedOnCloud ? 'rr-buttonPrimary' : 'rr-detailActionBtn', { disabled: busy }) : null
                )
          ),
          liveOpen ? h(CloudSessionViewerModal, { task, api, onClose: () => setLiveOpen(false) }) : null
        )
      : null
  )
}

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
