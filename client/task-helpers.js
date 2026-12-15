const profileLabels={document_type:'文档类型',language:'原文语言',book_type:'注释体例',note_location:'注释位置',note_numbering:'编号方式',layout:'页面布局',start_page:'处理起始页',end_page:'处理结束页',note_start_page:'尾注起始页',note_end_page:'尾注结束页',cover_page:'封面页',regions:'逐页裁切与阅读顺序',title:'标题'}
const profileValues={book:'整本书',paper:'论文',chapter:'章节节选',collection:'文章合集',en:'英语',fr:'法语',de:'德语',zh:'中文',ja:'日语',es:'西班牙语',it:'意大利语',footnote_only:'页底脚注',endnote_only:'尾注',mixed:'混合体例',no_notes:'无注释',per_page:'每页重置',per_chapter:'每章重置',continuous:'全文连续',per_page_bottom:'所在页底',chapter_end_notes:'章节末尾',book_end_notes:'整书末尾',none:'无注释',single:'单页单栏',spread:'左右双页',columns:'多栏排版'}
function ProfileAnalysis({task,onAnalyze}){
  const report=task.profileAnalysis,pending=task.profile?.confirmed?[]:(task.profileReadiness?.missing??report?.unresolved??[]),running=task.state==='running',locked=task.stages.normalize?.state==='done'||task.stages.lgProject?.state==='done'
  return h('div',{className:'rr-profileAnalysis'},h('p',{className:'rr-pipelineNote',role:'status'},running?'正在分析文档，完成后自动填写。':!report?'尚未自动分析文档。':report.status==='model_failed'?'模型分析未完成，已保留程序检查结果。可重试分析，或展开配置核对。':report.preservedUserProfile&&task.profile?.confirmed?'分析完成，已有人工保存的配置继续保留。':pending.length?'模型已返回分析结果，仍有必填信息待核验，尚不能继续处理。':'已自动填写分析结果，处理范围默认保留全文。'),
    !locked?button(report?'重新分析文档':'自动分析文档',onAnalyze,'rr-buttonQuiet',{disabled:running}):null,
    report?h(React.Fragment,null,h('p',{className:'rr-pipelineNote'},['language','document_type','layout','book_type','note_numbering'].map(key=>profileValues[task.profile?.[key]]??'').filter(Boolean).join(' · ')),pending.length?h('p',{className:'rr-taskWarning'},'待核对：'+pending.map(key=>profileLabels[key]??key).join('、')):null,
      h('details',null,h('summary',null,'查看分析依据'),h('p',{className:'rr-pipelineNote'},'采样页：'+report.samplePages.join('、')),h('table',{className:'rr-taskTable'},h('tbody',null,Object.entries(report.fields).map(([key,field])=>h('tr',{key},h('th',null,profileLabels[key]??key),h('td',null,field.value===null&&key==='cover_page'?'无独立封面':(profileValues[field.value]??String(field.value))),h('td',null,(field.confidence==='high'?'较高置信度 · ':'中等置信度 · ')+field.reason+(field.pages.length?' · PDF页 '+field.pages.join('、'):'')))))))):null)
}
function isReadableTask(task) {
  return task.publication?.published === true || task.readingReady === true || Boolean(task.libraryProof)
}
function taskPageKey(page) { return JSON.stringify([page.query,page.offset,page.category,page.folderId,page.includeHidden]) }
function taskPageUrl(page) {
  return '/tasks?limit=40&offset='+page.offset+'&q='+encodeURIComponent(page.query)+'&category='+page.category+'&folderId='+encodeURIComponent(page.folderId)+'&includeHidden='+page.includeHidden
}
function shortSessionId(id) {
  return typeof id==='string'&&id?id.replace(/^session-/,'').slice(0,8):''
}
function normalizeModelOption(item) {
  if (!item) return null
  const value = String(item.value ?? item.key ?? item.id ?? '')
  if (!value) return null
  const rawName = String(item.name ?? item.label ?? value)
  let providerId = item.providerId ?? item.selection?.provider ?? ''
  let modelId = item.modelId ?? item.selection?.model ?? ''
  if (!providerId || !modelId) {
    const colon = value.indexOf(':')
    const slash = value.indexOf('/')
    const sep = colon > 0 ? colon : slash
    if (sep > 0 && sep < value.length - 1) {
      providerId = providerId || value.slice(0, sep)
      modelId = modelId || value.slice(sep + 1)
    } else {
      providerId = providerId || 'default'
      modelId = modelId || value
    }
  }
  const parts = rawName.split(' · ')
  const providerName = item.providerName || (parts.length > 1 ? parts[0].trim() : providerId)
  const modelName = item.modelName || (parts.length > 1 ? parts.slice(1).join(' · ').trim() : rawName)
  return {
    value,
    providerId,
    providerName,
    modelId,
    modelName,
    fullName: rawName,
    disabled: Boolean(item.disabled),
    reasoning: item.reasoning ?? null,
    vision: item.vision !== undefined ? Boolean(item.vision) : (!item.inputModalities || item.inputModalities.includes('image')),
  }
}
function ProviderModelSelect({
  options = [],
  value = '',
  onChange,
  emptyValue = '',
  emptyLabel = '请选择供应商',
  modelPlaceholder = '请先选供应商',
  disabled = false,
  ariaLabel = '选择模型',
  compact = false,
}) {
  const { items, providers } = useMemo(() => {
    const normalized = options.map(normalizeModelOption).filter(Boolean)
    if (value && value !== emptyValue && !normalized.some(x => x.value === value)) {
      const fallbackItem = normalizeModelOption({ value, name: value + '（当前记录）' })
      if (fallbackItem) normalized.unshift(fallbackItem)
    }
    const map = new Map()
    for (const item of normalized) {
      let group = map.get(item.providerId)
      if (!group) {
        group = { id: item.providerId, name: item.providerName, models: [] }
        map.set(item.providerId, group)
      }
      group.models.push(item)
    }
    return { items: normalized, providers: [...map.values()] }
  }, [options, value, emptyValue])

  const current = value && value !== emptyValue ? items.find(x => x.value === value) ?? null : null
  const activeProviderId = current ? current.providerId : emptyValue
  const activeGroup = current ? providers.find(p => p.id === current.providerId) ?? null : null

  const handleProviderChange = e => {
    const nextProv = e.target.value
    if (nextProv === emptyValue) {
      onChange?.(emptyValue)
      return
    }
    const group = providers.find(p => p.id === nextProv)
    const target = group?.models.find(m => !m.disabled) ?? group?.models[0]
    if (target) onChange?.(target.value)
  }

  return h(
    'div',
    { className: 'rr-cascadePicker' + (compact ? ' rr-cascadePickerCompact' : '') + (disabled ? ' rr-cascadePickerDisabled' : '') },
    h(
      'div',
      { className: 'rr-cascadeCol rr-cascadeColProvider' },
      h('span', { className: 'rr-cascadeSubLabel' }, '供应商'),
      h(
        'select',
        {
          'aria-label': ariaLabel + ' · 供应商',
          className: 'rr-cascadeSelect rr-cascadeProviderSelect',
          value: activeProviderId,
          disabled,
          onChange: handleProviderChange,
        },
        h('option', { value: emptyValue }, emptyLabel),
        providers.map(p =>
          h(
            'option',
            { key: p.id, value: p.id },
            `${p.name} (${p.models.length})`
          )
        )
      )
    ),
    h(
      'div',
      { className: 'rr-cascadeCol rr-cascadeColModel' },
      h('span', { className: 'rr-cascadeSubLabel' }, '具体模型'),
      current && activeGroup
        ? h(
            'select',
            {
              'aria-label': ariaLabel,
              className: 'rr-cascadeSelect rr-cascadeModelSelect',
              value: current.value,
              disabled,
              onChange: e => onChange?.(e.target.value),
            },
            activeGroup.models.map(m =>
              h(
                'option',
                { key: m.value, value: m.value, disabled: m.disabled },
                m.modelName
              )
            )
          )
        : h(
            'select',
            {
              'aria-label': ariaLabel,
              className: 'rr-cascadeSelect rr-cascadeModelSelect rr-cascadeModelEmpty',
              value: '',
              disabled: true,
            },
            h('option', { value: '' }, emptyValue !== '' && value === emptyValue ? emptyLabel : modelPlaceholder)
          )
    )
  )
}
function PhaseConfirmationDialog({
  phaseRequest,
  phaseGroups,
  task,
  revInfo,
  busy,
  workerLocked,
  models,
  dshModels,
  modelKey,
  setModelKey,
  orchestratorEffort,
  setOrchestratorEffort,
  workerChoice,
  setWorkerChoice,
  workerInputMode,
  setWorkerInputMode,
  fallback1,
  setFallback1,
  fallback2,
  setFallback2,
  transcriptionModels,
  fallbackOptions,
  translationProfile,
  setTranslationProfile,
  linguaSettings,
  config,
  domainChoices,
  setDomainChoices,
  reviewOrchestratorChoice,
  setReviewOrchestratorChoice,
  reviewWorkerChoice,
  setReviewWorkerChoice,
  reviewEffortChoice,
  setReviewEffortChoice,
  reviewFocus,
  setReviewFocus,
  confirmAndRun,
  onCancel,
  message,
}) {
  const [showFallbacks, setShowFallbacks] = useState(() => Boolean(fallback1 || fallback2))
  useEffect(() => {
    if (fallback1 || fallback2) setShowFallbacks(true)
  }, [fallback1, fallback2])

  if (!phaseRequest) return null
  const isDelivery = phaseRequest.phase === 'delivery'
  const isTranscription = phaseRequest.phase === 'transcription'
  const isTranslation = phaseRequest.phase === 'translation'
  const phaseBadge = isTranscription ? 'STAGE 01 · 视觉转写与装配' : isTranslation ? 'STAGE 02 · 术语分析与翻译' : 'STAGE 03 · 联合审校与交付'
  const title = isDelivery
    ? (phaseRequest.options?.supplemental ? '补充重审配置（开启新会话）' : phaseRequest.options?.newConversation ? '更换审校模型（开启新会话）' : '确认审校模型配置')
    : '确认' + (phaseGroups.find(g => g.id === phaseRequest.phase)?.name ?? '本阶段') + '模型'
  const subtitle = isDelivery
    ? (phaseRequest.options?.supplemental
        ? ((reviewOrchestratorChoice || '').startsWith('agy/')
            ? '基于当前最新原文与译文创建全新审校运行并启动新 Antigravity CLI 会话，全部重新分包审校。'
            : '基于当前最新原文与译文创建全新审校运行与 0 上下文 DSH 审校编排会话，全部重新分包审校。')
        : ((reviewOrchestratorChoice || '').startsWith('agy/')
            ? '启动新 Antigravity CLI 会话处理待审分包；已通过校验的分包全部保留，完成后等待确认发布。'
            : (phaseRequest.options?.newConversation || !revInfo.hasReviewOrchestrator
                ? '创建 0 上下文全新 DSH 审校编排会话（通过 subagent 并发审校剩余分包），已通过分包全部保留。'
                : `沿用当前 DSH 审校编排会话（${revInfo.shortOrchId}）处理剩余待审分包；已通过分包全部保留。`)))
    : (phaseRequest.options?.newConversation
        ? '确认后将开启新编排会话执行本阶段；已完成产物全部保留，本阶段结束后自动停止。'
        : '先选择供应商再选具体模型。本阶段完成后自动停止，下一阶段须再次在面板确认。')

  const orchEfforts = dshModels.find(m => m.key === modelKey)?.reasoning?.efforts ?? []
  const revEfforts = models.find(m => m.key === reviewOrchestratorChoice)?.reasoning?.efforts ?? []
  const activeLinguaModel = linguaSettings?.model?.model || task?.phaseApproval?.translationModel?.model || ''
  const effectiveTranslationValue = translationProfile || (dshModels.some(m => m.key === activeLinguaModel) ? activeLinguaModel : '')
  const fallbackCount = [fallback1, fallback2].filter(Boolean).length
  const canConfirm = !busy && (isDelivery ? Boolean(reviewOrchestratorChoice) : Boolean(modelKey) && (!(isTranscription && task?.input.type === 'pdf') || Boolean(workerChoice)))

  return h(
    'div',
    { className: 'rr-centeredOverlay' },
    h(
      'section',
      {
        className: 'rr-centeredDialog rr-phaseConfirmDialog',
        role: 'dialog',
        'aria-modal': true,
        'aria-label': '确认处理阶段',
      },
      h(
        'div',
        { className: 'rr-dialogHeadModern' },
        h('span', { className: 'rr-dialogPhaseBadge' }, phaseBadge),
        h('h3', { className: 'rr-dialogTitleModern' }, title),
        h('p', { className: 'rr-dialogSubtitleModern' }, subtitle)
      ),
      !isDelivery
        ? h(
            'div',
            { className: 'rr-dialogSection' },
            h(
              'div',
              { className: 'rr-dialogSectionHead' },
              h('strong', null, '编排会话 · DSH Orchestrator'),
              h('span', { className: 'rr-dialogSectionHint' }, '负责调度工具与核验门禁')
            ),
            h(
              'div',
              { className: 'rr-fieldBlock' },
              h('span', { className: 'rr-fieldTitle' }, '本阶段编排模型'),
              h(ProviderModelSelect, {
                ariaLabel: '本阶段编排模型',
                options: dshModels,
                value: modelKey,
                onChange: next => {
                  setModelKey(next)
                  setOrchestratorEffort('')
                },
                emptyLabel: '请选择供应商',
                modelPlaceholder: '请先选择供应商',
                disabled: busy,
              })
            ),
            h(
              'div',
              { className: 'rr-inlineFieldRow' },
              h(
                'div',
                { className: 'rr-inlineFieldMeta' },
                h('span', { className: 'rr-fieldTitle' }, '编排者思考强度'),
                h('small', null, orchEfforts.length ? '支持推理强度调节' : '当前模型使用默认档位')
              ),
              h(
                'select',
                {
                  'aria-label': '编排者思考强度',
                  className: 'rr-compactEffortSelect',
                  value: orchestratorEffort,
                  onChange: e => setOrchestratorEffort(e.target.value),
                  disabled: busy || task?.state === 'running' || !orchEfforts.length,
                },
                [{ id: '', name: '默认档位' }, ...orchEfforts].map(e => h('option', { key: e.id, value: e.id }, e.name ?? e.id))
              )
            )
          )
        : null,
      isTranscription && task?.input.type === 'pdf'
        ? h(
            'div',
            { className: 'rr-dialogSection' },
            h(
              'div',
              { className: 'rr-dialogSectionHead' },
              h('strong', null, '视觉转写引擎 · Vision Worker'),
              h('span', { className: 'rr-dialogCapabilityTag' }, task?.profile?.transcription_method === 'text_layer' ? '文本层模式' : workerInputMode === 'pdf' ? '直传 PDF 模式' : '仅展示支持图像输入模型')
            ),
            h(
              'div',
              { className: 'rr-fieldBlock' },
              h('span', { className: 'rr-fieldTitle' }, '主转写模型'),
              h(ProviderModelSelect, {
                ariaLabel: '阶段转写模型',
                options: transcriptionModels,
                value: workerChoice,
                onChange: val => {
                  setWorkerChoice(val)
                  setWorkerInputMode?.(/muse-ember/i.test(String(val || '')) ? 'pdf' : 'images')
                  if (val === fallback1) setFallback1('')
                  if (val === fallback2) setFallback2('')
                },
                emptyLabel: '请选择供应商',
                modelPlaceholder: '请先选择供应商',
                disabled: busy || workerLocked,
              })
            ),
            task?.profile?.transcription_method !== 'text_layer'
              ? h(
                  'div',
                  { className: 'rr-inlineFieldRow' },
                  h(
                    'div',
                    { className: 'rr-inlineFieldMeta' },
                    h('span', { className: 'rr-fieldTitle' }, '转写输入格式'),
                    h('small', null, /muse-ember/i.test(String(workerChoice || '')) ? 'Muse Ember 默认直传 PDF 分层分批（可切回单页 PNG）' : '仅 Muse Ember 模型启用 PDF 分批；当前模型固定传单页 PNG')
                  ),
                  h(
                    'select',
                    {
                      'aria-label': '阶段转写输入格式',
                      className: 'rr-compactEffortSelect',
                      value: /muse-ember/i.test(String(workerChoice || '')) ? (workerInputMode || 'pdf') : 'images',
                      onChange: e => setWorkerInputMode?.(e.target.value),
                      disabled: busy || workerLocked || !/muse-ember/i.test(String(workerChoice || '')),
                    },
                    h('option', { value: 'images' }, 'PNG 图像（单页）'),
                    h('option', { value: 'pdf', disabled: !/muse-ember/i.test(String(workerChoice || '')) }, 'PDF 直传（Muse Ember 分批）')
                  )
                )
              : null,
            h(
              'div',
              { className: 'rr-fallbackCollapseWrap' },
              h(
                'button',
                {
                  type: 'button',
                  className: 'rr-fallbackToggleBtn',
                  onClick: () => setShowFallbacks(v => !v),
                },
                h(
                  'span',
                  null,
                  '失败自动兜底链',
                  fallbackCount > 0
                    ? h('em', { className: 'rr-fallbackCountBadge' }, `已设 ${fallbackCount} 个`)
                    : h('em', { className: 'rr-fallbackMutedBadge' }, '可选 · 防限流与连接中断')
                ),
                h('span', { className: 'rr-fallbackChevron' }, showFallbacks ? '收起 ▴' : '展开配置 ▾')
              ),
              showFallbacks
                ? h(
                    'div',
                    { className: 'rr-fallbackBody' },
                    h(
                      'div',
                      { className: 'rr-fieldBlock' },
                      h('span', { className: 'rr-fieldTitle' }, '兜底模型 1（主模型失败后首选切换）'),
                      h(ProviderModelSelect, {
                        ariaLabel: '阶段兜底模型 1',
                        options: fallbackOptions(fallback1, fallback2),
                        value: fallback1,
                        onChange: setFallback1,
                        emptyLabel: '不使用兜底 1',
                        modelPlaceholder: '不使用',
                        disabled: busy || workerLocked,
                        compact: true,
                      })
                    ),
                    h(
                      'div',
                      { className: 'rr-fieldBlock' },
                      h('span', { className: 'rr-fieldTitle' }, '兜底模型 2（次级备选）'),
                      h(ProviderModelSelect, {
                        ariaLabel: '阶段兜底模型 2',
                        options: fallbackOptions(fallback2, fallback1),
                        value: fallback2,
                        onChange: setFallback2,
                        emptyLabel: '不使用兜底 2',
                        modelPlaceholder: '不使用',
                        disabled: busy || workerLocked,
                        compact: true,
                      })
                    )
                  )
                : null
            )
          )
        : null,
      isTranslation
        ? h(
            'div',
            { className: 'rr-dialogSection' },
            h(
              'div',
              { className: 'rr-dialogSectionHead' },
              h('strong', null, '翻译通道 · LinguaGacha'),
              h(
                'span',
                { className: 'rr-dialogCapabilityTag' },
                linguaSettings?.model
                  ? `并发 ${linguaSettings.model.threshold?.concurrency_limit ?? 16} 块 · DSH 凭证`
                  : '读取通道状态中'
              )
            ),
            linguaSettings?.model?.staleSelectionFallback
              ? h('p', { className: 'rr-taskWarning', style: { margin: '0 0 8px' } }, linguaSettings.message)
              : null,
            h(
              'div',
              { className: 'rr-fieldBlock' },
              h('span', { className: 'rr-fieldTitle' }, '术语分析与全文翻译模型'),
              h(ProviderModelSelect, {
                ariaLabel: '术语分析与翻译模型',
                options: dshModels,
                value: effectiveTranslationValue,
                onChange: val => setTranslationProfile(val === activeLinguaModel ? '' : val),
                emptyLabel: activeLinguaModel ? '保持当前：' + activeLinguaModel : '请选择供应商',
                modelPlaceholder: activeLinguaModel || '请先选择供应商',
                disabled: busy,
              })
            ),
            (config?.glossaryDomains ?? []).length
              ? h(
                  'div',
                  { className: 'rr-domainBox' },
                  h('span', { className: 'rr-fieldTitle' }, '领域术语库挂载（按需勾选，避免跨学科误匹配）'),
                  h(
                    'div',
                    { className: 'rr-domainChipGrid' },
                    (config?.glossaryDomains ?? []).map(dom => {
                      const checked = domainChoices.includes(dom.id)
                      return h(
                        'label',
                        { key: dom.id, className: 'rr-domainChip' + (checked ? ' rr-domainChipActive' : '') },
                        h('input', {
                          type: 'checkbox',
                          checked,
                          disabled: busy,
                          onChange: e => {
                            const on = e.target.checked
                            setDomainChoices(prev => (on ? [...new Set([...prev, dom.id])] : prev.filter(x => x !== dom.id)))
                          },
                        }),
                        h('span', null, dom.name)
                      )
                    })
                  )
                )
              : null
          )
        : null,
      isDelivery
        ? h(
            'div',
            { className: 'rr-dialogSection' },
            h(
              'div',
              { className: 'rr-dialogSectionHead' },
              h('strong', null, '审校模型与并发子代理'),
              h('span', { className: 'rr-dialogSectionHint' }, (reviewOrchestratorChoice || '').startsWith('agy/') ? 'Antigravity CLI 通道' : 'DSH 0 上下文审校会话')
            ),
            h(
              'div',
              { className: 'rr-fieldBlock' },
              h('span', { className: 'rr-fieldTitle' }, '审校编排模型'),
              h(ProviderModelSelect, {
                ariaLabel: '阶段审校模型',
                options: models,
                value: reviewOrchestratorChoice,
                onChange: val => {
                  setReviewOrchestratorChoice(val)
                  setReviewEffortChoice('')
                  const nextIsAgy = (val || '').startsWith('agy/')
                  if (!nextIsAgy) {
                    if (reviewWorkerChoice !== 'inherit') setReviewWorkerChoice('inherit')
                  } else if (!['inherit', 'agy/pro', 'agy/flash', 'agy/flash_lite'].includes(reviewWorkerChoice)) {
                    setReviewWorkerChoice('inherit')
                  }
                },
                emptyLabel: '请选择供应商',
                modelPlaceholder: '请先选择供应商',
                disabled: busy,
              })
            ),
            h(
              'div',
              { className: 'rr-inlineFieldRow' },
              h(
                'div',
                { className: 'rr-inlineFieldMeta' },
                h('span', { className: 'rr-fieldTitle' }, '审校思考档位'),
                h('small', null, revEfforts.length ? '控制审校深度推理强度' : '当前模型沿用默认档位')
              ),
              h(
                'select',
                {
                  'aria-label': '阶段审校思考档位',
                  className: 'rr-compactEffortSelect',
                  value: reviewEffortChoice,
                  onChange: e => setReviewEffortChoice(e.target.value),
                  disabled: busy || !revEfforts.length,
                },
                [{ id: '', name: '沿用默认' }, ...revEfforts].map(m => h('option', { key: m.id, value: m.id }, m.name ?? m.id))
              )
            ),
            (reviewOrchestratorChoice || '').startsWith('agy/')
              ? h(
                  'div',
                  { className: 'rr-inlineFieldRow' },
                  h(
                    'div',
                    { className: 'rr-inlineFieldMeta' },
                    h('span', { className: 'rr-fieldTitle' }, 'CLI 子代理档位'),
                    h('small', null, 'invoke_subagent 分包并发模型档位')
                  ),
                  h(
                    'select',
                    {
                      'aria-label': '阶段审校分包模型',
                      className: 'rr-compactEffortSelect',
                      value: ['inherit', 'agy/pro', 'agy/flash', 'agy/flash_lite'].includes(reviewWorkerChoice) ? reviewWorkerChoice : 'inherit',
                      onChange: e => setReviewWorkerChoice(e.target.value),
                      disabled: busy,
                    },
                    h('option', { value: 'inherit' }, '继承编排模型（推荐）'),
                    h('option', { value: 'agy/pro' }, 'Pro 高阶推理'),
                    h('option', { value: 'agy/flash' }, 'Flash 高速扫描'),
                    h('option', { value: 'agy/flash_lite' }, 'Flash-Lite 极轻')
                  )
                )
              : h(
                  'div',
                  { className: 'rr-inlineFieldRow' },
                  h(
                    'div',
                    { className: 'rr-inlineFieldMeta' },
                    h('span', { className: 'rr-fieldTitle' }, '分包并发子代理'),
                    h('small', null, 'DSH subagent 统一继承所选审校编排模型并发执行')
                  ),
                  h('span', { className: 'rr-dialogCapabilityTag' }, '继承编排模型')
                ),
            phaseRequest.options?.force
              ? h(
                  'label',
                  { className: 'rr-fieldBlock' },
                  h('span', { className: 'rr-fieldTitle' }, '补充重审重点说明（可选）'),
                  h('textarea', {
                    'aria-label': '补充重审重点说明',
                    rows: 3,
                    placeholder: '例如：核查跨页断词并提交 source_corrections；统一核心概念译名。',
                    value: reviewFocus,
                    onChange: e => setReviewFocus(e.target.value),
                    disabled: busy,
                  })
                )
              : null
          )
        : null,
      message ? h('p', { role: 'alert', className: 'rr-taskWarning', style: { margin: '4px 0 0' } }, message) : null,
      h(
        'div',
        { className: 'rr-dialogFooterModern' },
        button('取消', onCancel, 'rr-buttonQuiet', { disabled: busy }),
        button(
          isDelivery
            ? (phaseRequest.options?.supplemental
                ? '确认并开始补充重审'
                : phaseRequest.options?.newConversation || !revInfo.hasReviewOrchestrator || (reviewOrchestratorChoice || '').startsWith('agy/')
                  ? '确认并在新会话启动审校'
                  : '确认并在当前会话继续审校')
            : '确认模型并启动本阶段',
          confirmAndRun,
          'rr-buttonPrimary rr-dialogConfirmBtn',
          { disabled: !canConfirm }
        )
      )
    )
  )
}
function reviewSessionInfo(task) {
  const orchModel=task?.reviewConfig?.orchestratorModel??''
  const isAgyReview=orchModel.startsWith('agy/')
  const approvedForDelivery=task?.phaseApproval?.phase==='delivery'&&Boolean(orchModel)
  const orchSessionId=task?.executionSessions?.sessions?.orchestrator??''
  const authStage=task?.executionSessions?.authorizedStage??''
  const hasReviewOrchestrator=Boolean(!isAgyReview&&orchSessionId&&['review','publish'].includes(authStage))
  const shortOrchId=shortSessionId(orchSessionId)
  const agyConversationId=isAgyReview&&task?.reviewProgress?.engine==='agy-bridge'&&typeof task?.reviewProgress?.conversationId==='string'?task.reviewProgress.conversationId:''
  return {orchModel,isAgyReview,approvedForDelivery,orchSessionId,shortOrchId,authStage,hasReviewOrchestrator,agyConversationId}
}
function resolveNextAction(task,{stageName='当前阶段',transcriptionDone=false,translationDone=false,reviewDone=false,deliveryDone=false,needsBookObservation=false}={}) {
  if(!task)return null
  if(task.legacy){
    return {
      label:task.libraryProof?'开始阅读':task.legacy.artifacts.original?'接续处理':'查看旧进度',
      title:task.legacy.caption,
      note:task.legacy.resumeBlocked?'已有正文、审计和预算保留。旧底本尚需核验后才能接续，导入不会重新生成。':'已有装配原文和译文保留；可阅读成品，处理记录保留旧流程的检查结果。',
      kind:task.libraryProof?'read':task.legacy.artifacts.original?'adopt':'records'
    }
  }
  const rev=reviewSessionInfo(task)
  if(task.state==='running'){
    return {
      label:'停止当前任务',
      title:'正在'+stageName,
      note:task.stage==='glossary'?({analysis:'正在分析全文术语。',consolidation:'正在一次完成清洗、译名冲突处理与概念归并。'}[task.glossaryProgress?.phase]??'正在使用 LinguaGacha 分析全文术语。')+(task.glossaryProgress?.providerRetry?`请求失败后第 ${task.glossaryProgress.providerRetry}/${task.glossaryProgress.providerRetryLimit??10} 次重试。`:'')+'停止后保留已完成的结果与分析记录。':task.stage==='review'?(rev.isAgyReview?'Antigravity CLI 正在执行分包审校，停止后保留已保存的分包结果。':`DSH 编排会话${rev.shortOrchId?'（'+rev.shortOrchId+'）':''}正在并发执行分包审校，停止后保留已保存的分包结果。`):'停止后保留现有产物与处理记录。',
      kind:'stop'
    }
  }
  if(deliveryDone)return {label:'开始阅读',title:'处理完成',note:'原文、译文与来源映射已就绪，可在阅读器中对照查看。',kind:'read'}
  if(reviewDone)return {label:'核对发布清单',title:'审校已通过 · 待确认发布',note:'所有分包已通过审校并写入译文。发布将直接沿用现有成果，不再调用审校模型。',kind:'publication',stage:'publish'}
  if(task.state==='blocked'&&(task.profileAnalysis?.status==='model_failed'||task.profileReadiness?.ready===false)&&!task.profile?.confirmed){
    return {label:'核对文档范围与体例',title:'文档体例待核验',note:task.profileReadiness?.message||task.message||'请核对处理范围和分析结果后确认。',kind:'structure'}
  }
  if(task.state==='blocked'&&needsBookObservation){
    return {label:'核对章节结构',title:'章节结构待确认',note:task.message||'自动提取的章节存在冲突，请在面板核对确认章节。',kind:'chapters'}
  }
  if(task.state==='blocked'&&task.stage!=='review'){
    if(!transcriptionDone)return {label:'确认配置并继续转写',title:'转写受阻 · 待确认后继续',note:'确认模型配置后从断点接续转写，已完成的页面与章节全部保留。',kind:'run',stage:'transcribe',options:{}}
    if(!translationDone)return {label:'重试未完成翻译项',title:'术语或翻译受阻',note:'将仅重试失败或未完成的术语分片或段落块，已完成部分自动复用。',kind:'run',stage:'translate',options:{retryErrors:true}}
    return {label:'重试当前阶段',title:'处理遇到阻断',note:task.message||'请核对阻断原因后重试。',kind:'run',stage:task.stage||'review',options:{}}
  }
  if(!transcriptionDone){
    const paused=['paused','interrupted','stopped'].includes(task.state)
    return {label:paused?'确认配置并继续转写':'开始转写与装配',title:paused?'转写已暂停':'第一阶段：转写与装配',note:paused?'确认模型配置后从断点接续转写，已完成的页面与章节保留。':'依次完成体例与范围确认、章节划分、正文视觉转写和原文装配；完成后等待确认进入术语分析与翻译。',kind:'run',stage:'transcribe',options:{}}
  }
  if(!translationDone){
    const paused=['paused','interrupted','stopped'].includes(task.state)
    return {label:paused?'继续术语分析与翻译':'选择模型并开始翻译',title:paused?'翻译已暂停':'第二阶段：术语分析与翻译',note:paused?'从断点接续术语分析或段落翻译，已完成块自动复用。':'转写与原文装配已完成。确认模型后依次完成术语分析、翻译与译文校验，随后等待审校确认。',kind:'run',stage:'translate',options:paused?{retryErrors:true}:{}}
  }
  if(!rev.approvedForDelivery){
    return {label:'选择模型并开始审校',title:'第三阶段：确认审校模型',note:'双语映射与译文结构已检验通过。确认审校模型后将自动开启独立的 0 上下文审校会话，完成后单独核对发布清单。',kind:'run',stage:'review',options:{}}
  }
  const hasPriorReview=Boolean(task.reviewAudit||['blocked','paused','interrupted','stopped'].includes(task.state))
  if(rev.isAgyReview){
    if(rev.agyConversationId){
      const shortCli=rev.agyConversationId.slice(0,8)
      return {label:`在原 CLI 会话继续审校 (${shortCli})`,title:task.state==='blocked'?'审校中断 · 可接续原 CLI 会话':'审校已暂停 · 可接续原 CLI 会话',note:`沿用现有 Antigravity CLI 会话（${shortCli}）继续处理剩余待审分包，已通过的分包全部保留；如需全新上下文可点击右侧「新建 CLI 会话续审」。`,kind:'run',stage:'review',options:{resumeConversation:true}}
    }
    return {label:hasPriorReview?'开启新 CLI 会话续审':'启动 CLI 审校',title:'开启新 Antigravity CLI 会话审校',note:'开启新的 Antigravity CLI 会话处理待审分包，已通过校验的分包全部保留。',kind:'run',stage:'review',options:{newConversation:true}}
  }
  if(rev.hasReviewOrchestrator){
    return {
      label:`${hasPriorReview?'在当前会话继续审校':'在当前会话开始审校'} (${rev.shortOrchId})`,
      title:task.state==='blocked'?'审校中断 · 可沿用当前会话或新建会话':'接续当前审校编排会话',
      note:`将在当前绑定的 DSH 审校编排会话（${rev.shortOrchId}）中继续处理剩余待审分包，已通过的分包全部保留。若该会话上下文过长或无响应，请点击右侧「新建会话续审」。`,
      kind:'run',
      stage:'review',
      options:{}
    }
  }
  return {
    label:hasPriorReview?'开启新会话继续审校':'开启新会话开始审校',
    title:'将开启全新 0 上下文审校编排会话',
    note:'当前尚无审校专用会话（或仍绑定前置阶段会话）；点击后将自动归档旧会话、创建 0 上下文新编排会话接续待审分包，已通过的分包全部保留。',
    kind:'run',
    stage:'review',
    options:{resetOrchestrator:true}
  }
}
function executionSummary(task,role) {
  if(['review','publish'].includes(task.stage)&&role==='orchestrator'){
    const m=task.reviewConfig?.orchestratorModel??''
    return m&&!m.startsWith('agy/')?'当前审校编排会话（subagent 并发审校分包，可打开会话查看实时进度或人工干预）':'当前审校由 Antigravity CLI 执行；此处保留前置阶段的 DSH 编排会话。'
  }
  if(role==='orchestrator')return ({running:'后台正在处理，查看会话中的派发与实时反馈',blocked:'处理已停止：'+task.message,paused:'已暂停，现有进度保留',interrupted:'已中断，等待恢复'})[task.state]??task.message??'等待派发'
  if(role==='worker'){const p=task.transcriptionProgress;return [task.worker?.model,p?`${p.completed}/${p.total} 页`:null,p?.active?.length?'正在处理第 '+p.active.map(v=>v.page).join('、')+' 页':null,task.state==='blocked'?'处理受阻，查看验收原因':null].filter(Boolean).join(' · ')}
  const progress=task.stage==='glossary'?task.glossaryProgress:task.translationProgress
  return progress?`${task.stage==='glossary'?'术语处理':'翻译'} · ${progress.status??(task.state==='running'?'运行中':task.state)}`:'尚未启动术语或翻译，暂无 CLI 调用'
}
function AntigravityFeedback({task,onMonitor,onOpenSession}) {
  const p=task.reviewFeedback??task.reviewProgress??{},clock=value=>value?new Date(value).toLocaleString('zh-CN',{hour12:false}):'尚无记录'
  const rev=reviewSessionInfo(task)
  const running=task.stage==='review'&&task.state==='running',passed=p.passedPackets,received=p.receivedPackets??p.completedPackets??0
  const status=running?({starting:'正在启动','process-started':'进程已启动，等待会话',connected:'会话已建立，等待模型响应',running:'模型正在处理'}[p.status]??'运行中'):({done:'审校结束',blocked:'处理受阻',paused:'已暂停',interrupted:'已中断'}[p.status]??'等待审校')
  const stale=running&&p.lastActivityAt&&Date.now()-Date.parse(p.lastActivityAt)>120000
  return h('div',{className:'rr-agyFeedback','aria-label':'审校反馈',style:{margin:'16px 0',overflowWrap:'anywhere'}},
    h('strong',null,'审校 · '+(p.statusLabel??status)),
    onMonitor?button('打开审校监控',onMonitor,'rr-detailActionBtn',{disabled:!task.reviewFeedback,style:{marginLeft:12}}):null,
    onOpenSession?button(`打开当前审校会话${rev.shortOrchId?' ('+rev.shortOrchId+')':''} →`,onOpenSession,'rr-detailActionBtn',{style:{marginLeft:8}}):null,
    !task.reviewFeedback?h('p',{role:'alert',className:'rr-taskWarning'},'后端尚未载入审校反馈功能。仅刷新面板无法更新后端，当前无法确认会话与模型活动。'):null,
    h('p',{className:'rr-pipelineNote'},'模型：'+(p.model??task.reviewConfig?.orchestratorModel??'尚未记录')+' · 开始：'+clock(p.startedAt)),
    h('p',{className:'rr-pipelineNote'},'本次派发：'+(p.runId??'旧版调用')+' · '+(!rev.isAgyReview?`当前编排会话：${rev.orchSessionId||'待创建'}`:(p.identityLabel??(p.engine==='dsh-harness'?'DSH 模型服务':'CLI 会话：'+(p.conversationId??'尚未取得'))))),
    h('p',{className:'rr-pipelineNote'},'本轮耗时 '+(p.elapsedSeconds??0)+' 秒 · 当前请求耗时 '+(p.requestSeconds??0)+' 秒 · 距最近有效响应 '+(p.idleSeconds??0)+' 秒'+(running?'；连续 '+Math.round((p.idleTimeoutMs??600000)/60000)+' 分钟无有效响应将暂停。':'。')),
    h('div',{className:'rr-transcriptionProgress'},
      h('div',{className:'rr-transcriptionProgressLabel'},h('span',null,'已有分包结果（含此前轮次）'),h('span',null,`${received} / ${p.totalPackets??'?'} 包已收到 · 本轮完成 ${p.attemptCompletedPackets??0}/${p.attemptTotalPackets??0} 包`)),
      h('progress',{'aria-label':'已收到审校结果',max:p.totalPackets||1,value:received}),
      h('p',{className:'rr-pipelineNote'},passed!==undefined?`通过且无未决问题 ${passed} 包 · 待校验 ${p.awaitingValidationPackets??0} 包 · 校验未通过 ${p.invalidPackets??0} 包 · 有未决问题 ${p.unresolvedPackets??0} 包 · 未返回 ${p.missingPackets??Math.max(0,(p.totalPackets??0)-received)} 包`:'已收到不等于审校通过；完整校验状态尚未载入。')
    ),
    h('p',{className:'rr-pipelineNote'},'最近活动：'+clock(p.lastActivityAt)+(stale?' · 已超过两分钟没有新记录，尚不能据此判断任务失败。':'')),
    p.error?h('p',{role:'alert',className:'rr-taskWarning'},p.error):null,
    p.findings?.length?h('p',{className:'rr-taskWarning'},'待处理问题 '+p.findings.length+' 项；具体原因见下方分包状态。'):null,
    p.lastError?h('p',{className:'rr-taskWarning'},'最近错误（'+clock(p.lastError.time)+'）：'+p.lastError.text+(running?'；调用仍在运行。':'')):null,
    p.events?.length?h('div',{style:{maxHeight:220,overflow:'auto',borderTop:'1px solid var(--dsw-alias-border-l1)'}},...p.events.slice(-6).reverse().map(e=>h('div',{key:e.id,style:{padding:'8px 0',whiteSpace:'pre-wrap',fontSize:12}},h('small',null,clock(e.time)+' · '+({retry:'自动重试',evidence:'原页核证',request:'请求发起',response:'模型响应',validation:'结果校验',reply:'模型反馈',tool:'工具活动',error:'调用错误'}[e.kind]??'活动')),h('div',null,e.text)))):h('p',{className:'rr-pipelineNote'},running?'已发起调用，尚未读取到模型反馈。':'暂无可显示的模型反馈。'),
    h('details',null,h('summary',null,'分包状态与会话信息'),
      h('p',{className:'rr-pipelineNote'},'这里读取本次运行的请求记录与分包结果，查看与刷新不调用模型。'),
      !rev.isAgyReview&&rev.orchSessionId?h('p',{className:'rr-pipelineNote'},'DSH 编排会话：'+rev.orchSessionId):null,
      rev.isAgyReview&&p.conversationId?h('p',{className:'rr-pipelineNote'},'CLI 会话：'+p.conversationId):null,
      h('p',{className:'rr-pipelineNote'},'最近结果文件：'+clock(p.latestResultAt)),
      p.packets?.length?h('table',{className:'rr-taskTable'},h('thead',null,h('tr',null,h('th',null,'分包'),h('th',null,'状态'))),
        h('tbody',null,...p.packets.map(packet=>h('tr',{key:packet.id},h('td',null,packet.id),h('td',null,({'locating-source':'定位原页','rendering-source':'渲染原页','validating-evidence':'核证结果校验','awaiting-evidence':'等待补充证据',queued:'等待派发',requesting:'等待模型响应',receiving:'正在接收',validating:'正在校验','request-failed':'模型请求失败','invalid-result':'返回结果无法采用',passed:'通过且无未决问题',received:'已收到，待校验',invalid:'校验未通过',unresolved:'有未决问题',missing:'未返回'})[packet.status]+(packet.findings?.length?'：'+packet.findings.map(f=>f.text).join('；'):'')))))):null
    )
  )
}
