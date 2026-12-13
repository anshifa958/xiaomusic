let lxSourceState = null;
let lxPoll = null;

async function lxRequest(path, options = {}) {
  const response = await fetch(path, { credentials: 'same-origin', ...options });
  if (!response.ok) throw new Error(`请求失败（${response.status}）`);
  return response.json();
}

function lxMessage(text) {
  document.getElementById('lx-message').textContent = text || '';
}

function openLXSources() {
  openDialog('lx-sources-component');
  loadLXSources();
}

async function loadLXSources() {
  clearTimeout(lxPoll);
  try {
    const state = await lxRequest('/api/lx-sources');
    lxSourceState = state;
    document.getElementById('lx-enabled').checked = state.settings.enabled;
    document.getElementById('lx-auto-update').checked = state.settings.auto_update;
    const refresh = document.getElementById('lx-refresh');
    refresh.disabled = state.refreshing;
    refresh.textContent = state.refreshing ? '更新中…' : '立即更新';
    const testButton = document.getElementById('lx-test-all');
    testButton.disabled = state.testing || !state.sources.some(source => source.loaded);
    testButton.textContent = state.testing ? '测试中…' : '全部测试';
    const last = document.getElementById('lx-checked');
    const checked = state.checked_at ? new Date(state.checked_at) : null;
    last.textContent = checked && !Number.isNaN(checked.valueOf()) ? `本机上次检查：${checked.toLocaleString('zh-CN')}` : '本机检查记录尚未生成';
    const next = state.next_update_at ? new Date(state.next_update_at) : null;
    document.getElementById('lx-next').textContent = next && !Number.isNaN(next.valueOf()) ? `下次自动检查：${next.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })}（北京时间）` : '自动更新已关闭';
    lxMessage(state.last_error || '');
    const list = document.getElementById('lx-source-list');
    list.replaceChildren();
    if (!state.sources.length) {
      const empty = document.createElement('p');
      empty.className = 'lx-empty';
      empty.textContent = '暂无音源记录，可点击“立即更新”。';
      list.append(empty);
    }
    for (const source of state.sources) {
      const row = document.createElement('label');
      row.className = 'lx-source-row';
      const detail = document.createElement('span');
      detail.className = 'lx-source-detail';
      const name = document.createElement('strong');
      name.textContent = source.name;
      const sub = document.createElement('small');
      sub.textContent = (source.loaded ? '已加入播放候选' : '当前未加入播放候选') + (source.last_result ? ` · 播放取链：${source.last_result}` : ' · 播放取链：暂无记录');
      const test = document.createElement('small');
      if (source.testing) {
        test.textContent = `实测：${source.testing}`;
      } else if (source.test?.stale) {
        test.textContent = '脚本已更新，需要重新测试';
      } else if (source.test?.platforms) {
        const parts = Object.entries(source.test.platforms).map(([platform, result]) => `${platform}${result}`);
        const results = Object.values(source.test.platforms).filter(value => value !== '不支持');
        test.className = results.length && results.every(value => value === '成功') ? 'lx-test-ok' : results.includes('成功') ? '' : 'lx-test-failed';
        const time = source.test.checked_at ? new Date(source.test.checked_at) : null;
        test.textContent = `${source.loaded ? '实测' : '历史实测'}：${parts.join(' · ')}${time && !Number.isNaN(time.valueOf()) ? ' · ' + time.toLocaleString('zh-CN') : ''}`;
      } else {
        test.textContent = source.loaded ? '尚未实测' : '不在候选中，暂不测试';
      }
      detail.append(name, sub, test);
      const badge = document.createElement('span');
      const upstream = ['可用', '异常', '失效'].includes(source.upstream_status) ? source.upstream_status : '未知';
      badge.className = 'lx-badge ' + (upstream === '可用' ? 'ok' : upstream === '未知' ? 'unknown' : 'warn');
      badge.textContent = `上游${upstream}`;
      const toggle = document.createElement('input');
      toggle.type = 'checkbox';
      toggle.checked = source.enabled;
      toggle.disabled = !source.loaded;
      toggle.setAttribute('aria-label', `${source.name} 音源开关`);
      toggle.addEventListener('change', () => setLXSource(source.name, toggle.checked));
      row.append(detail, badge, toggle);
      list.append(row);
    }
    if (state.refreshing || state.testing) lxPoll = setTimeout(loadLXSources, 2500);
  } catch (error) {
    lxMessage(`无法获取音源状态：${error.message}`);
  }
}

async function testAllLXSources() {
  const button = document.getElementById('lx-test-all');
  button.disabled = true;
  button.textContent = '测试中…';
  try {
    const result = await lxRequest('/api/lx-sources/test', { method: 'POST' });
    if (!result.started) lxMessage('测试已在进行，或没有已加载的音源。');
    lxPoll = setTimeout(loadLXSources, 500);
  } catch (error) {
    button.disabled = false;
    button.textContent = '全部测试';
    lxMessage(`测试启动失败：${error.message}`);
  }
}

async function saveLXSetting(key, value) {
  try {
    await lxRequest('/api/lx-sources/settings', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [key]: value }),
    });
    await loadLXSources();
  } catch (error) {
    await loadLXSources();
    lxMessage(`保存失败：${error.message}`);
  }
}

function setLXSource(name, enabled) {
  if (!lxSourceState) return;
  const disabled = new Set(lxSourceState.settings.disabled_sources);
  if (enabled) disabled.delete(name); else disabled.add(name);
  saveLXSetting('disabled_sources', [...disabled]);
}

async function refreshLXSources() {
  const button = document.getElementById('lx-refresh');
  button.disabled = true;
  button.textContent = '更新中…';
  try {
    await lxRequest('/api/lx-sources/refresh', { method: 'POST' });
    lxPoll = setTimeout(loadLXSources, 500);
  } catch (error) {
    button.disabled = false;
    button.textContent = '立即更新';
    lxMessage(`更新失败：${error.message}`);
  }
}
