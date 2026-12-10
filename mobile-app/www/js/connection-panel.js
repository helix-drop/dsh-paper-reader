import { escapeHtml } from './reading-core.js'

export function parsePairingInput(rawInput) {
  const text = String(rawInput ?? '').trim()
  if (!text) return null
  if (/^dsh:\/\/pair\b/i.test(text)) {
    try {
      const u = new URL(text.replace(/^dsh:/i, 'https:'))
      const url = u.searchParams.get('u') || ''
      const code = (u.searchParams.get('c') || '').replace(/\D+/g, '')
      const vault = u.searchParams.get('v') || ''
      if (code) return { serverUrl: url.trim(), code, vaultName: vault.trim() }
    } catch {}
  }
  const digits = text.replace(/[\s-]+/g, '')
  if (/^\d{6,8}$/.test(digits)) {
    return { code: digits, serverUrl: '', vaultName: '' }
  }
  return null
}

export function renderConnectionCardHtml(s, { syncing, syncAbortActive, syncStatusCardHtml } = {}) {
  const pairedLabel = s.token
    ? (s.vaultName ? `${s.vaultName} · 已授权` : '已授权')
    : '未配对'

  return `
    <div class="wr-card">
      <div class="wr-barRow" style="margin-bottom:10px;">
        <h3 class="wr-cardTitle" style="margin:0;">云端连接</h3>
        <span class="wr-badge ${s.token ? 'offline' : ''}">${escapeHtml(pairedLabel)}</span>
      </div>
      <label class="wr-field">服务器地址
        <input type="url" class="wr-input" id="set-url" placeholder="https://dsh-reader.duckdns.org" value="${escapeHtml(s.serverUrl || 'https://dsh-reader.duckdns.org')}" />
      </label>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
        <label class="wr-field">配对码
          <input type="text" class="wr-input" id="set-pair-code" placeholder="6 位码" autocomplete="off" />
        </label>
        <label class="wr-field">书库名
          <input type="text" class="wr-input" id="set-vault" placeholder="书库" value="${escapeHtml(s.vaultName || '')}" />
        </label>
      </div>
      <div class="wr-fxWrap8" style="display:flex;flex-wrap:wrap;margin-bottom:10px;">
        <button type="button" class="wr-btnPrimary" data-act="pair-connect" ${syncing ? 'disabled' : ''}>配对同步</button>
        <button type="button" class="wr-btnGhost" data-act="test-conn">测试</button>
        <button type="button" class="wr-btnGhost" data-act="sync-now" ${syncing ? 'disabled' : ''}>${syncing ? '同步中' : '同步'}</button>
      </div>
      <details style="margin:6px 0 10px;">
        <summary style="font-size:12px;color:var(--fg-muted);cursor:pointer;">高级</summary>
        <div style="margin-top:8px;">
          <label class="wr-field">密钥
            <input type="password" class="wr-input" id="set-token" placeholder="密钥" value="${escapeHtml(s.token)}" />
          </label>
          <label class="wr-field">设备名
            <input type="text" class="wr-input" id="set-devname" value="${escapeHtml(s.deviceName)}" />
          </label>
          <button type="button" class="wr-btnGhost" data-act="save-conn">保存</button>
        </div>
      </details>
      <div class="wr-field" style="margin-top:8px;margin-bottom:0;">默认同步范围
        <div class="wr-segGroup" style="width:100%;display:flex;">
          <button type="button" class="wr-segBtn ${!s.syncIncludePdfs ? 'active' : ''}" style="flex:1;" data-sync-scope="md">仅 MD</button>
          <button type="button" class="wr-segBtn ${s.syncIncludePdfs ? 'active' : ''}" style="flex:1;" data-sync-scope="all">含 PDF</button>
        </div>
      </div>
      <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border);">
        <div class="wr-barRow" style="margin-bottom:8px;">
          <strong style="font-size:13px;">局域网快传</strong>
          <span class="wr-badge ${s.lanPin ? 'offline' : ''}">${s.lanPin ? (s.lanUrl ? '已连接' : '已设码') : '未开启'}</span>
        </div>
        <div class="wr-barRow" style="margin-bottom:8px;">
          <input type="text" class="wr-input" id="set-lan-pin" placeholder="6 位快传码" inputmode="numeric" autocomplete="off" value="${escapeHtml(s.lanPin || '')}" style="flex:1;" />
          <button type="button" class="wr-btnPrimary" data-act="connect-lan" style="white-space:nowrap;">连接</button>
          ${s.lanPin || s.lanUrl ? '<button type="button" class="wr-btnGhost" data-act="clear-lan" style="white-space:nowrap;">断开</button>' : ''}
        </div>
        <details style="margin:2px 0 0;">
          <summary style="font-size:11.5px;color:var(--fg-muted);cursor:pointer;">手动地址</summary>
          <div style="margin-top:6px;">
            <input type="url" class="wr-input" id="set-lan-url" placeholder="http://192.168.x.x:4185" value="${escapeHtml(s.lanUrl || '')}" />
          </div>
        </details>
      </div>
      <div data-role="sync-card-host" style="margin-top:10px;">${syncStatusCardHtml || ''}</div>
    </div>
  `
}

export function bindConnectionCard(root, {
  state,
  readerApi,
  updateSettings,
  performSync,
  showToast,
  render,
  bindDownloadActions,
  onLanConnected,
}) {
  const readConnFields = () => {
    let lanUrl = document.getElementById('set-lan-url')?.value.trim() || ''
    let lanPin = document.getElementById('set-lan-pin')?.value.trim() || ''
    if (lanUrl) {
      try {
        const u = new URL(lanUrl)
        const qPin = u.searchParams.get('pin')
        if (qPin) {
          lanPin = qPin.trim()
          u.searchParams.delete('pin')
        }
        lanUrl = u.toString().replace(/\/+$/, '')
      } catch {
        lanUrl = lanUrl.replace(/\/+$/, '')
      }
    }
    return {
      serverUrl: document.getElementById('set-url')?.value.trim().replace(/\/+$/, '') || '',
      lanUrl,
      lanPin,
      vaultName: document.getElementById('set-vault')?.value.trim() || '',
      token: document.getElementById('set-token')?.value.trim() || '',
      deviceName: document.getElementById('set-devname')?.value.trim() || '我的移动设备',
    }
  }

  const pairBtn = root.querySelector('[data-act="pair-connect"]')
  if (pairBtn) {
    pairBtn.onclick = async () => {
      const pairInput = document.getElementById('set-pair-code')?.value.trim() || ''
      const parsed = parsePairingInput(pairInput)
      if (!parsed?.code) {
        showToast('请输入 6 位配对码')
        return
      }
      const fields = readConnFields()
      const targetUrl = parsed.serverUrl || fields.serverUrl
      const targetVault = parsed.vaultName || fields.vaultName
      if (!targetUrl) {
        showToast('请填写服务器地址')
        return
      }
      pairBtn.disabled = true
      try {
        const res = await readerApi.pairWithCode(state.settings, {
          serverUrl: targetUrl,
          code: parsed.code,
          vaultName: targetVault,
          deviceId: state.settings.deviceId,
          deviceName: fields.deviceName,
        })
        await updateSettings({
          serverUrl: res.serverUrl || targetUrl,
          token: res.token,
          vaultName: res.vaultName || targetVault,
          authMode: 'device',
          deviceId: res.deviceId || state.settings.deviceId,
          deviceName: fields.deviceName,
        })
        showToast('配对成功')
        await performSync(false)
      } catch (err) {
        showToast(`配对失败：${err.message}`)
      } finally {
        pairBtn.disabled = false
      }
    }
  }

  const saveBtn = root.querySelector('[data-act="save-conn"]')
  if (saveBtn) {
    saveBtn.onclick = async () => {
      const f = readConnFields()
      await updateSettings({ ...f, ...(f.token && !f.token.startsWith('dsh_dev_') ? { authMode: 'root' } : {}) })
      showToast('已保存')
      render()
    }
  }

  const testBtn = root.querySelector('[data-act="test-conn"]')
  if (testBtn) {
    testBtn.onclick = async () => {
      const f = readConnFields()
      await updateSettings(f)
      try {
        const res = await readerApi.testConnection(state.settings)
        showToast(`连接成功 · ${res.documents} 本`)
      } catch (err) {
        showToast(`连接失败：${err.message}`)
      }
    }
  }

  const connectLanBtn = root.querySelector('[data-act="connect-lan"]')
  if (connectLanBtn) {
    connectLanBtn.onclick = async () => {
      const f = readConnFields()
      if (!f.lanPin && !f.lanUrl) {
        showToast('请输入 6 位快传码')
        return
      }
      connectLanBtn.disabled = true
      try {
        const res = await readerApi.connectLanWithPin(
          { ...state.settings, serverUrl: f.serverUrl || state.settings.serverUrl, lanUrl: f.lanUrl, lanPin: f.lanPin },
          f.lanPin,
          f.lanUrl,
        )
        await updateSettings({ lanUrl: res.lanUrl, lanPin: res.lanPin })
        showToast(`局域网已连接 · ${res.books ?? 0} 本`)
        render()
        if (onLanConnected) void onLanConnected()
      } catch (err) {
        showToast(`快传失败：${err.message}`)
      } finally {
        connectLanBtn.disabled = false
      }
    }
  }

  const clearLanBtn = root.querySelector('[data-act="clear-lan"]')
  if (clearLanBtn) {
    clearLanBtn.onclick = async () => {
      await updateSettings({ lanUrl: '', lanPin: '' })
      showToast('已断开')
      render()
    }
  }

  root.querySelectorAll('[data-sync-scope]').forEach(btn => {
    btn.onclick = async () => {
      await updateSettings({ syncIncludePdfs: btn.dataset.syncScope === 'all' })
      render()
    }
  })

  bindDownloadActions(async () => {
    await updateSettings(readConnFields())
  })

  const syncNowBtn = root.querySelector('[data-act="sync-now"]')
  if (syncNowBtn) {
    syncNowBtn.onclick = async () => {
      await updateSettings(readConnFields())
      await performSync(false)
    }
  }
}
