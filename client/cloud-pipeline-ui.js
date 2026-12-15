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
      pdf: Boolean(m.inputModalities?.some(x => x === 'pdf' || x === 'application/pdf')),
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
        pdf: Boolean((p.models ?? []).some(m => m.pdf || m.inputModalities?.some?.(x => x === 'pdf' || x === 'application/pdf'))),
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
        pdf: false,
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
      .map(id => ({ id, name: id, vision: true, ...(p.pdf ? { pdf: true } : {}) })),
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
                      h('label', null, '模型列表（逗号分隔）', h('input', { value: p.modelsText, onChange: e => updateProvider(idx, 'modelsText', e.target.value), placeholder: 'gpt-4.1, gemini-2.5-pro' })),
                      h('label', { style: { flexDirection: 'row', alignItems: 'center', gap: 8 } }, h('input', { type: 'checkbox', style: { width: 'auto' }, checked: Boolean(p.pdf), onChange: e => updateProvider(idx, 'pdf', e.target.checked) }), '支持 PDF 直传（application/pdf）')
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

