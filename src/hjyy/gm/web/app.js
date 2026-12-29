(() => {
  'use strict';

  const state = {
    csrf: null,
    csrfHeader: 'x-gm-csrf',
    live: false,
    mode: 'offline',
    view: 'overview',
    overview: null,
    players: [],
    playerScenes: [],
    consoleFlags: {},
    selectedGuid: null,
    selectionNotice: '',
    playerTab: 'stats',
    playerDump: null,
    playerDumpGuid: null,
    sceneId: 74,
    sceneData: null,
    sceneSubtab: 'live',
    npcQuery: '',
    npcOnlySpawnable: true,
    npcOffset: 0,
    npcData: null,
    mobQuery: '',
    mobOffset: 0,
    mobData: null,
    dbKey: '',
    dbData: null,
    categories: [],
    catId: 'stuff_items',
    catQuery: '',
    catOffset: 0,
    catData: null,
    auditItems: [],
    auditQuery: '',
    auditAction: '',
    lastCmdResult: null,
    autoTimer: null,
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k.startsWith('on') && typeof v === 'function') {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (v === true) {
          node.setAttribute(k, '');
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.appendChild(typeof child === 'string' || typeof child === 'number'
        ? document.createTextNode(String(child))
        : child);
    }
    return node;
  }

  function clearAndAppend(container, ...nodes) {
    container.replaceChildren(...nodes.flat().filter(Boolean));
  }

  function fmtTime(secOrMs, isMs = false) {
    if (!secOrMs) return '-';
    const d = new Date(isMs ? secOrMs : secOrMs * 1000);
    return d.toLocaleString('zh-CN', { hour12: false });
  }

  function fmtBytes(n) {
    if (typeof n !== 'number') return '-';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1024 / 1024).toFixed(2)} MB`;
  }

  function fmtPos(pos) {
    if (!Array.isArray(pos) || pos.length < 3) return '-';
    return pos.map((v) => Number(v).toFixed(2)).join(', ');
  }

  function fmtNum(v) {
    if (v === null || v === undefined || v === '') return '-';
    if (typeof v === 'number') {
      if (!Number.isFinite(v)) return String(v);
      return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(2)));
    }
    return String(v);
  }

  function toast(msg, kind = 'info') {
    const host = document.getElementById('toastHost');
    const cls = kind === 'ok' ? 'toast toast-ok' : kind === 'err' ? 'toast toast-err' : 'toast';
    const node = el('div', { class: cls, text: msg });
    host.appendChild(node);
    setTimeout(() => node.remove(), 3600);
  }

  function openDrawer(title, meta, bodyNodes, extraActions = null) {
    document.getElementById('drawerTitle').textContent = title;
    document.getElementById('drawerMeta').textContent = meta || '';
    clearAndAppend(document.getElementById('drawerBody'), bodyNodes);
    clearAndAppend(document.getElementById('drawerExtraActions'), extraActions);
    document.getElementById('drawerBackdrop').hidden = false;
    document.getElementById('detailDrawer').hidden = false;
  }

  function closeDrawer() {
    document.getElementById('drawerBackdrop').hidden = true;
    document.getElementById('detailDrawer').hidden = true;
  }

  async function api(path, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (opts.method === 'POST') {
      headers['Content-Type'] = 'application/json';
      if (state.csrf) headers[state.csrfHeader] = state.csrf;
    }
    const resp = await fetch(path, {
      credentials: 'same-origin',
      ...opts,
      headers,
    });
    const data = await resp.json().catch(() => ({ ok: false, error: `HTTP ${resp.status}` }));
    if (resp.status === 401 && path !== '/api/login') {
      showAuthGate();
      throw new Error(data.error || '未登录');
    }
    if (opts.method === 'POST' && path !== '/api/login') {
      state.lastCmdResult = data;
      if (data.audit_warning) {
        toast((data.committed ? '已提交的操作无需重发。' : '') + data.audit_warning, 'err');
      }
    }
    if (!resp.ok || data.ok === false) {
      if (selectionExpired(data)) {
        clearSelection(data.error + (data.committed ? ' 批次已有部分提交，重新确认后可按原批次继续。' : ''));
        state.players = [];
        setView('players', false);
        renderPlayers();
        try {
          await loadPlayers();
        } catch {
          state.selectionNotice += ' 列表刷新失败，请点击刷新。';
          renderPlayers();
        }
      }
      const error = new Error(data.error || `请求失败 (${resp.status})`);
      error.result = data;
      throw error;
    }
    return data;
  }

  function selectionExpired(data) {
    return ['player_session_expired', 'player_offline'].includes(data?.code);
  }

  function clearSelection(message) {
    closeDrawer();
    state.selectionNotice = message;
    state.selectedGuid = null;
    state.playerDump = null;
    state.playerDumpGuid = null;
  }

  const pendingBatches = new Set();

  function showBatch(payload, data, okLabel) {
    const rows = (data.steps || []).map((step) => {
      const status = step.replayed ? '此前已提交' : step.ok ? '已提交' : '未完成';
      return el('div', { text: [status, step.summary, step.error].filter(Boolean).join(' · ') });
    });
    for (const item of data.skipped || []) {
      rows.push(el('div', { text: `已跳过 · ${item.no} · ${item.reason}` }));
    }
    const retry = data.ok ? null : el('button', {
      type: 'button', class: 'btn btn-primary', text: '仅重试未完成项',
      onclick: async () => {
        try {
          await postAction(payload, okLabel);
          if (state.view === 'players') await loadPlayers();
        } catch (e) { toast(e.message, 'err'); }
      },
    });
    const title = data.ok ? '批次已完成' : data.committed ? '部分操作已提交'
      : data.committed === false ? '批次未完成' : '尚未确认批次结果';
    openDrawer(title,
      `角色 ${payload.guid} · 批次 ${payload.batch_id}`, [
        data.audit_warning && el('div', { class: 'banner', text: data.audit_warning }),
        data.error && el('div', { class: 'banner', text: data.error }),
        ...rows,
        el('details', {}, el('summary', { text: '完整返回结果' }),
          el('pre', { class: 'json-box', text: JSON.stringify(data, null, 2) })),
      ], retry);
  }

  async function postAction(payload, okLabel) {
    const batch = ['preset_growth_lab', 'outfit_grant_suit'].includes(payload.action);
    const player = state.players.find((p) => p.guid === payload.guid);
    if (payload.guid && state.selectionNotice) throw new Error(state.selectionNotice);
    if (player && !payload.char_id_hex) payload = { ...payload, char_id_hex: player.char_id_hex };
    const key = `gm.batch:${player?.char_id_hex || payload.guid}:${payload.action}:${payload.suit_id || ''}`;
    if (batch) {
      if (pendingBatches.has(key)) throw new Error('这批操作正在执行，请稍候');
      // Save before fetch so a lost response or a reload can resume the same grant.
      const id = payload.batch_id || sessionStorage.getItem(key) || crypto.randomUUID();
      sessionStorage.setItem(key, id);
      payload = { ...payload, batch_id: id };
      pendingBatches.add(key);
    }
    let res;
    try {
      res = await api('/api/action', { method: 'POST', body: JSON.stringify(payload) });
    } catch (e) {
      if (batch && !selectionExpired(e.result)) {
        showBatch(payload, e.result || { error: '尚未收到结果，请按原批次重试。' }, okLabel);
      }
      throw e;
    } finally {
      if (batch) pendingBatches.delete(key);
    }
    if (batch) {
      sessionStorage.removeItem(key);
      showBatch(payload, res, okLabel);
    }
    if (!res.audit_warning) toast(okLabel || '操作已执行', 'ok');
    return res;
  }

  function showAuthGate() {
    document.getElementById('appShell').hidden = true;
    document.getElementById('authGate').hidden = false;
  }

  function showShell() {
    document.getElementById('authGate').hidden = true;
    document.getElementById('appShell').hidden = false;
  }

  function updateHeader() {
    const badge = document.getElementById('modeBadge');
    const ep = document.getElementById('endpointText');
    const autoWrap = document.getElementById('autoRefreshWrap');
    if (state.live) {
      badge.className = 'pill pill-jade';
      badge.textContent = `联调可操控 · ${state.mode}`;
      const ov = state.overview;
      ep.textContent = ov ? `游戏 ${ov.server_host}:${ov.server_port} · GM 127.0.0.1:${ov.gm_port}` : '';
      autoWrap.hidden = false;
    } else {
      badge.className = 'pill pill-amber';
      badge.textContent = '离线只读模式';
      const ov = state.overview;
      ep.textContent = ov ? `GM 127.0.0.1:${ov.gm_port} · 仅查表与看库` : '';
      autoWrap.hidden = true;
    }
    const online = state.overview?.counts?.online ?? state.players.length ?? 0;
    document.getElementById('onlineBadge').textContent = String(state.live ? online : '-');
  }

  function setView(viewName, refresh = true) {
    state.view = viewName;
    document.querySelectorAll('.nav-item').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.view === viewName);
    });
    document.querySelectorAll('.view').forEach((sec) => {
      const match = sec.id === `view-${viewName}`;
      sec.hidden = !match;
      sec.classList.toggle('active', match);
    });
    if (refresh) refreshCurrentView().catch((err) => toast(err.message, 'err'));
  }

  async function loadOverview() {
    const res = await api('/api/overview');
    state.overview = res.data;
    state.live = Boolean(res.data.live);
    state.mode = res.data.mode;
    if (res.data.home_scene && !state.sceneData) {
      state.sceneId = res.data.home_scene.id;
    }
    updateHeader();
    renderOverview();
  }

  function renderOverview() {
    const root = document.getElementById('view-overview');
    const ov = state.overview;
    if (!ov) return;

    const head = el('div', { class: 'view-head' },
      el('div', {},
        el('h1', { text: '总览与运维' }),
        el('p', { text: ov.live ? '当前直连本机隔离游戏服务端，所有操控复用 Console 安全事务。' : '未挂载运行中的游戏服务端；可正常使用台服 63.1.1.79 查表器与只读存档浏览。' })
      )
    );

    const banner = ov.live
      ? el('div', { class: 'banner banner-jade' },
          '联调服务监听 ', el('code', { text: `${ov.server_host}:${ov.server_port}` }),
          '，当前存档 ', el('code', { text: ov.db?.path || '未创建' }),
          '。未经过真实台服客户端实测的玩法均视为 ', el('strong', { text: 'server-only draft' }), '。')
      : el('div', { class: 'banner' },
          '要操控在线角色或刷怪，请在本机终端运行 ',
          el('code', { text: 'python3 -B scripts/serve_lab.py --catalog-copy --gm-port 19080' }),
          '（或 ', el('code', { text: 'python3 -B scripts/serve_gm.py --live --catalog-copy' }), '）。');

    const metrics = el('div', { class: 'metrics' },
      el('div', { class: 'metric' },
        el('div', { class: 'metric-label', text: '在线角色' }),
        el('div', { class: 'metric-value', text: ov.live ? ov.counts.online : '-' }),
        el('div', { class: 'metric-sub', text: ov.live ? `TCP 会话 ${ov.counts.sessions}` : '离线模式' })
      ),
      el('div', { class: 'metric' },
        el('div', { class: 'metric-label', text: '场景 NPC / 怪物' }),
        el('div', { class: 'metric-value', text: ov.live ? `${ov.counts.npcs} / ${ov.counts.monsters}` : '-' }),
        el('div', { class: 'metric-sub', text: ov.home_scene ? `主图 ${ov.home_scene.id} ${ov.home_scene.name || ''}` : '主图 74 玄沙舵' })
      ),
      el('div', { class: 'metric' },
        el('div', { class: 'metric-label', text: '已加载台服实表' }),
        el('div', { class: 'metric-value', text: ov.catalog_table_count }),
        el('div', { class: 'metric-sub', text: `基准 ${ov.build} · RPC ${ov.rpc_count}` })
      ),
      el('div', { class: 'metric' },
        el('div', { class: 'metric-label', text: '运行时长' }),
        el('div', { class: 'metric-value', text: `${ov.uptime_sec}s` }),
        el('div', { class: 'metric-sub', text: ov.db?.exists ? `存档 ${fmtBytes(ov.db.size_bytes)}` : '未连接存档' })
      )
    );

    const flagsPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' }, el('h2', { text: '运行参数与热重载' })),
      ov.live
        ? el('div', {},
            el('div', { class: 'chips' },
              ...Object.entries(ov.flags || {}).map(([k, v]) =>
                el('span', { class: v ? 'pill pill-jade' : 'pill pill-neutral', text: `${k}: ${v ? '开' : '关'}` })
              ),
              ...Object.entries(ov.console_flags || {}).map(([k, v]) =>
                el('span', { class: v ? 'pill pill-amber' : 'pill pill-neutral', text: `${k}: ${v ? '开' : '关'}` })
              )
            ),
            el('div', { class: 'form-row mt-14' },
              el('button', {
                type: 'button', class: 'btn', text: '重载策划表',
                onclick: async () => {
                  try {
                    await postAction({ action: 'reload', target: 'tables' }, '已重载策划表');
                    await loadOverview();
                  } catch (e) { toast(e.message, 'err'); }
                },
              }),
              el('button', {
                type: 'button', class: 'btn', text: '重载训练逻辑',
                onclick: async () => {
                  try {
                    await postAction({ action: 'reload', target: 'training' }, '已重载训练逻辑');
                    await loadOverview();
                  } catch (e) { toast(e.message, 'err'); }
                },
              })
            ),
            el('div', { class: 'mt-12' },
              el('div', { class: 'meta-text', text: `Avatar 路由模块（当前代次 ${ov.avatar_members.generation}）` }),
              el('div', { class: 'chips mt-6' },
                ...ov.avatar_members.modules.map((mod) =>
                  el('button', {
                    type: 'button', class: 'chip', text: `重载 ${mod}`,
                    onclick: async () => {
                      try {
                        await postAction({ action: 'reload', target: mod }, `已重载 ${mod}`);
                        await loadOverview();
                      } catch (e) { toast(e.message, 'err'); }
                    },
                  })
                )
              )
            )
          )
        : el('div', { class: 'kv-grid' },
            el('div', { class: 'kv' },
              el('div', { class: 'kv-k', text: '已发现本地存档库' }),
              el('div', { class: 'kv-v', text: `${ov.databases.length} 个` })
            ),
            el('div', { class: 'kv' },
              el('div', { class: 'kv-k', text: '快捷入口' }),
              el('div', { class: 'kv-v' },
                el('button', { type: 'button', class: 'btn btn-sm', text: '打开查表器', onclick: () => setView('catalog') }),
                ' ',
                el('button', { type: 'button', class: 'btn btn-sm', text: '浏览存档', onclick: () => setView('db') })
              )
            )
          )
    );

    const gapsList = ov.gaps || [];
    const gapsPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' },
        el('h2', { text: '运行缺口汇总' }),
        el('span', { class: 'meta-text', text: ov.live ? `Top ${gapsList.length}` : '离线不可用' })
      ),
      !ov.live
        ? el('div', { class: 'empty-state', text: '连接运行中的游戏服后，此处实时汇总未知 RPC、缺表与属性校验异常。' })
        : gapsList.length === 0
          ? el('div', { class: 'empty-state', text: '本次运行暂无缺口记录。' })
          : el('div', { class: 'table-wrap' },
              el('table', { class: 'grid' },
                el('thead', {}, el('tr', {},
                  el('th', { text: '类别' }),
                  el('th', { text: '对象' }),
                  el('th', { text: '原因 / 名称' }),
                  el('th', { text: '次数' })
                )),
                el('tbody', {}, ...gapsList.map((g) => el('tr', {},
                  el('td', {}, el('span', { class: g.category === 'rpc' ? 'pill pill-amber' : 'pill pill-neutral', text: g.category })),
                  el('td', { class: 'mono wrap-break', text: g.subject }),
                  el('td', { class: 'mono wrap-break', text: g.reason }),
                  el('td', { text: g.count })
                )))
              )
            )
    );

    const auditPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' },
        el('h2', { text: '最近 GM 操作' }),
        el('button', { type: 'button', class: 'btn btn-sm btn-ghost', text: '查看全部', onclick: () => setView('console') })
      ),
      renderAuditTable(ov.recent_audit || [])
    );

    clearAndAppend(root, head, banner, metrics, el('div', { class: 'two-col' }, flagsPanel, gapsPanel), auditPanel);
  }

  function renderAuditTable(items) {
    if (!items.length) {
      return el('div', { class: 'empty-state', text: '尚无 GM 操作记录。' });
    }
    return el('div', { class: 'table-wrap' },
      el('table', { class: 'grid' },
        el('thead', {}, el('tr', {},
          el('th', { text: '时间' }),
          el('th', { text: '操作' }),
          el('th', { text: '目标' }),
          el('th', { text: '摘要' }),
          el('th', { text: '状态' }),
          el('th', { text: '耗时' })
        )),
        el('tbody', {}, ...items.map((a) => el('tr', {},
          el('td', { class: 'mono', text: fmtTime(a.ts, true) }),
          el('td', { class: 'mono', text: a.action }),
          el('td', { class: 'mono', text: a.target_guid ?? '-' }),
          el('td', { class: 'wrap-break', text: [a.summary, a.error, a.audit_warning, a.batch_id].filter(Boolean).join(' · ') }),
          el('td', {}, el('span', { class: a.ok ? 'pill pill-jade' : 'pill pill-crimson', text: a.ok ? (a.revision !== null ? `成功 r${a.revision}` : '成功') : '失败' })),
          el('td', { class: 'mono', text: `${a.elapsed_ms}ms` })
        )))
      )
    );
  }

  let playerRequest = 0;
  async function loadPlayers() {
    if (!state.live) {
      renderPlayersOffline();
      return;
    }
    const request = ++playerRequest;
    const res = await api('/api/players');
    if (request !== playerRequest) return;
    const old = state.players.find((p) => p.guid === state.selectedGuid);
    state.players = res.data.players || [];
    state.playerScenes = res.data.scenes || [];
    state.consoleFlags = res.data.console_flags || {};
    if (old && !state.players.some((p) => p.guid === old.guid && p.char_id_hex === old.char_id_hex)) {
      clearSelection('所选角色已离线或重新登录，请重新确认在线角色。');
    }
    if (state.overview?.counts) state.overview.counts.online = state.players.length;
    if (state.players.length && !state.selectedGuid && !state.selectionNotice) {
      state.selectedGuid = state.players[0].guid;
    }
    if (!state.players.length) state.selectedGuid = null;
    if (state.selectedGuid) {
      try {
        const dumpRes = await api(`/api/player/dump?guid=${state.selectedGuid}`);
        if (request !== playerRequest) return;
        state.playerDump = dumpRes.data;
        state.playerDumpGuid = state.selectedGuid;
      } catch (e) {
        if (state.playerDumpGuid !== state.selectedGuid) state.playerDump = null;
      }
    } else {
      state.playerDump = null;
      state.playerDumpGuid = null;
    }
    if (request !== playerRequest) return;
    updateHeader();
    renderPlayers();
  }

  function renderPlayersOffline() {
    const root = document.getElementById('view-players');
    clearAndAppend(root,
      el('div', { class: 'view-head' },
        el('div', {}, el('h1', { text: '在线玩家操控' }), el('p', { text: '实时操控需要挂载运行中的游戏服务端。' }))
      ),
      el('div', { class: 'empty-state' },
        el('strong', { text: '当前为离线只读模式' }),
        '请通过 ', el('code', { class: 'code-inline', text: 'python3 -B scripts/serve_lab.py --catalog-copy --gm-port 19080' }),
        ' 启动联调模式后操控在线角色。离线时你可以先去「存档浏览器」查看历史角色数据。'
      )
    );
  }

  function buildCatalogPicker(category, placeholder, onPick) {
    const input = el('input', { type: 'search', class: 'input grow', placeholder, autocomplete: 'off' });
    const box = el('div', { class: 'picker-results', hidden: true });
    let timer = null;
    async function runSearch() {
      const q = input.value.trim();
      if (!q) { box.hidden = true; return; }
      try {
        const res = await api(`/api/catalog/search?category=${encodeURIComponent(category)}&q=${encodeURIComponent(q)}&limit=12`);
        const items = res.data.items || [];
        if (!items.length) {
          clearAndAppend(box, el('div', { class: 'picker-item' }, el('span', { class: 'picker-sub', text: '没有匹配记录' })));
        } else {
          clearAndAppend(box, ...items.map((it) => el('button', {
            type: 'button',
            class: 'picker-item',
            onclick: () => {
              onPick(it);
              box.hidden = true;
            },
          },
          el('div', {},
            el('div', { class: 'picker-name', text: `${it.name || '(无名)'} · #${it.key}` }),
            el('div', { class: 'picker-sub', text: it.subtitle || it.meta })
          ),
          el('span', { class: 'picker-sub', text: it.meta })
          )));
        }
        box.hidden = false;
      } catch (e) { toast(e.message, 'err'); }
    }
    input.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(runSearch, 180);
    });
    return el('div', { class: 'stack-6' }, input, box);
  }

  function renderPlayers() {
    const root = document.getElementById('view-players');
    const head = el('div', { class: 'view-head' },
      el('div', {},
        el('h1', { text: '在线玩家操控' }),
        el('p', { text: '选中角色后通过现有 Console 接口执行，变更自动触发属性差量同步与 SQLite 事务。' }),
        state.selectionNotice && el('div', { class: 'banner', role: 'alert', text: state.selectionNotice })
      )
    );
    if (!state.players.length) {
      clearAndAppend(root, head, el('div', { class: 'empty-state' },
        el('strong', { text: '目前没有在线角色' }),
        '用离线安卓模拟器或 Python 模拟客户端登录进入场景后，角色会实时出现在这里。'
      ));
      return;
    }

    const list = el('div', { class: 'player-list' }, ...state.players.map((p) =>
      el('button', {
        type: 'button',
        class: `player-card${p.guid === state.selectedGuid ? ' selected' : ''}`,
        onclick: () => {
          state.selectionNotice = '';
          state.selectedGuid = p.guid;
          state.playerDump = null;
          state.playerDumpGuid = null;
          renderPlayers();
          loadPlayers().catch((e) => toast(e.message, 'err'));
        },
      },
      el('div', { class: 'player-card-top' },
        el('strong', { text: p.nickname || `角色 ${p.guid}` }),
        el('span', { class: 'pill pill-jade', text: `Lv.${p.level ?? '-'}` })
      ),
      el('div', { class: 'player-card-meta' },
        el('span', { text: `GUID ${p.guid}` }),
        el('span', { text: p.school_name || `门派 ${p.school}` }),
        el('span', { text: `${p.scene_name || '图' + p.map} (${p.map})` })
      ),
      el('div', { class: 'player-card-meta' },
        el('span', { text: `HP ${p.hp ?? '-'}/${p.hp_max ?? '-'}` }),
        el('span', { text: `r${p.revision}` }),
        p.muted ? el('span', { class: 'pill pill-crimson', text: '禁言' }) : null,
        p.chat_gm ? el('span', { class: 'pill pill-amber', text: '聊天GM' }) : null
      )
      )
    ));

    const player = state.players.find((p) => p.guid === state.selectedGuid);
    const detail = el('div', { class: 'panel' });
    if (player) {
      const top = el('div', { class: 'panel-head' },
        el('div', {},
          el('h2', { text: `${player.nickname} (GUID ${player.guid})` }),
          el('div', { class: 'meta-text', text: `${player.school_name || '门派 ' + player.school} · 体型编码 ${player.body_type} · ${player.scene_name || ''} (${player.map}) · 坐标 ${fmtPos(player.position)} · 朝向 ${player.yaw}` })
        ),
        el('div', { class: 'gap-6' },
          teamStatusNode(currentPlayerDump(player)),
          el('span', { class: 'pill pill-neutral', text: `版本 r${player.revision}` })
        )
      );
      const summary = el('div', { class: 'kv-grid mb-14' },
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '等级 / 经验' }), el('div', { class: 'kv-v', text: `Lv.${player.level ?? '-'} · ${player.exp ?? '-'}` })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: 'HP / MP / GP' }), el('div', { class: 'kv-v', text: `${player.hp ?? '-'}/${player.hp_max ?? '-'} · ${player.mp ?? '-'}/${player.mp_max ?? '-'} · ${player.gp ?? '-'}/${player.gp_max ?? '-'}` })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '铜钱 / 银两' }), el('div', { class: 'kv-v', text: `${player.gold} / ${player.silver}` })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '背包 / 任务包' }), el('div', { class: 'kv-v', text: `${player.normal_stacks} 叠 / ${player.task_stacks} 叠` })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '装备包 / 宝石包' }), el('div', { class: 'kv-v', text: `${player.equipment_count} 件 / ${player.gem_stacks} 叠` })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '坐骑 / 队伍' }), el('div', { class: 'kv-v', text: `${player.riding ? '骑乘中' : '未骑乘'} / ${player.team_size ? player.team_size + ' 人' : '未组队'}` })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '可见实体 GUID' }), el('div', { class: 'kv-v mono', text: player.visible.length ? player.visible.join(', ') : '无' }))
      );

      const tabs = el('div', { class: 'tabs' },
        ...[
          ['stats', '属性与状态'],
          ['items', '发放物品与装备'],
          ['travel', '传送与序章'],
          ['social', '社交与快照'],
        ].map(([id, label]) => el('button', {
          type: 'button',
          class: `tab${state.playerTab === id ? ' active' : ''}`,
          text: label,
          onclick: () => {
            state.playerTab = id;
            renderPlayers();
          },
        }))
      );

      let pane = null;
      if (state.playerTab === 'stats') pane = renderPlayerStatsTab(player);
      else if (state.playerTab === 'items') pane = renderPlayerItemsTab(player);
      else if (state.playerTab === 'travel') pane = renderPlayerTravelTab(player);
      else pane = renderPlayerSocialTab(player);

      clearAndAppend(detail, top, summary, tabs, pane);
    }

    clearAndAppend(root, head, el('div', { class: 'players-grid' }, list, detail));
  }

  const MONEY_SHORTCUTS = [
    ['10,000', 10000],
    ['50,000', 50000],
    ['100,000', 100000],
  ];

  const ATTR_SUMMARY_ROWS = [
    ['XIUWEI', '修为'],
    ['max_xiuwei', '最高修为'],
    ['HP', '气血'],
    ['HP_MAX', '气血上限'],
    ['MP', '内力'],
    ['MP_MAX', '内力上限'],
    ['QINGGONG_VALUE', '轻功值'],
    ['P_ATK_MIN', '外攻下限'],
    ['P_ATK_MAX', '外攻上限'],
    ['M_ATK_MIN', '内攻下限'],
    ['M_ATK_MAX', '内攻上限'],
    ['P_DEF', '外防'],
    ['M_DEF', '内防'],
    ['CRI', '暴击'],
    ['HIT', '命中'],
  ];

  function currentPlayerDump(p) {
    return state.playerDumpGuid === p.guid ? state.playerDump : null;
  }

  function teamStatusNode(dump) {
    const social = dump && dump.social_summary ? dump.social_summary : null;
    if (!social) return null;
    if (!social.in_team) return el('span', { class: 'pill pill-neutral', text: '队伍状态：未组队' });
    const role = social.is_leader ? '队长' : '队员';
    const target = social.target !== undefined && social.target !== null ? ` · 目标 ${social.target}` : '';
    return el('span', { class: 'pill pill-jade', text: `队伍状态：${role} ${social.member_count}/${social.capacity}${target}` });
  }

  function obsCard(title, badge, open, ...children) {
    return el('details', { class: 'obs-card', open: open ? true : null },
      el('summary', { class: 'obs-summary' },
        el('span', { class: 'obs-title', text: title }),
        badge ? el('span', { class: `pill ${badge.class || 'pill-neutral'}`, text: badge.text }) : null
      ),
      el('div', { class: 'obs-body' }, ...children)
    );
  }

  function renderEquipmentDetailCard(dump) {
    const items = Array.isArray(dump.equipment_detail) ? dump.equipment_detail : [];
    const wornCount = items.filter((it) => it.worn).length;
    const body = items.length
      ? el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
          el('thead', {}, el('tr', {},
            el('th', { text: '装备' }),
            el('th', { text: '状态' }),
            el('th', { text: '部位 / 格位' }),
            el('th', { text: '强化等级' }),
            el('th', { text: '洗炼条数' }),
            el('th', { text: '镶嵌宝石' }),
            el('th', { text: '战力' })
          )),
          el('tbody', {}, ...items.map((it) => {
            const gemNames = Array.isArray(it.diamonds)
              ? it.diamonds.map((gem) => gem.name || `#${gem.no}`).join('、')
              : '';
            const slotText = it.worn
              ? (it.slot_name || `部位 ${it.slot ?? '-'}`)
              : `格位 ${it.slot ?? '-'}`;
            const enhance = Number.isFinite(Number(it.enhance_level)) ? Number(it.enhance_level) : 0;
            return el('tr', {},
              el('td', {},
                el('strong', { text: it.name || `#${it.no ?? '-'}` }),
                el('span', { class: 'meta-text', text: ` #${it.no ?? '-'}` })
              ),
              el('td', {}, el('span', { class: `pill ${it.worn ? 'pill-jade' : 'pill-neutral'}`, text: it.worn ? '穿戴中' : '装备包' })),
              el('td', { class: 'mono', text: slotText }),
              el('td', { class: 'mono', text: `+${enhance}` }),
              el('td', { class: 'mono', text: fmtNum(it.refine_count ?? 0) }),
              el('td', { text: gemNames || '无' }),
              el('td', { class: 'mono', text: fmtNum(it.power ?? 0) })
            );
          }))
        ))
      : el('span', { class: 'meta-text', text: '当前角色没有穿戴或装备包中的装备。' });
    return obsCard('穿戴与装备养成',
      { text: `${wornCount} 穿戴 / ${items.length - wornCount} 包内`, class: items.length ? 'pill-jade' : 'pill-neutral' },
      true, body);
  }

  function renderSkillsDetailCard(dump) {
    const skills = Array.isArray(dump.skills_detail) ? dump.skills_detail : [];
    const expSkills = skills.filter((s) => s.exp !== null && s.exp !== undefined);
    const body = skills.length
      ? el('div', { class: 'stack-10' },
          expSkills.length
            ? el('div', { class: 'chips' }, ...expSkills.map((s) =>
                el('span', { class: 'chip', text: `${s.name || `#${s.no}`} · 绝学心得 ${fmtNum(s.exp)}` })))
            : el('span', { class: 'meta-text', text: '当前没有绝学心得进度；使用绝学心得丹后此处显示累计心得。' }),
          el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
            el('thead', {}, el('tr', {},
              el('th', { text: '武学' }),
              el('th', { text: '等级' }),
              el('th', { text: '绝学心得' }),
              el('th', { text: '出战' })
            )),
            el('tbody', {}, ...skills.map((s) =>
              el('tr', {},
                el('td', {},
                  el('strong', { text: s.name || `#${s.no}` }),
                  el('span', { class: 'meta-text', text: ` #${s.no}` })
                ),
                el('td', { class: 'mono', text: fmtNum(s.level) }),
                el('td', { class: 'mono', text: s.exp !== null && s.exp !== undefined ? fmtNum(s.exp) : '—' }),
                el('td', {}, el('span', { class: `pill ${s.in_slot ? 'pill-jade' : 'pill-neutral'}`, text: s.in_slot ? '已出战' : '未出战' }))
              ))
            )
          ))
        )
      : el('span', { class: 'meta-text', text: '当前角色没有已学武学。' });
    return obsCard('武学与绝学心得',
      { text: `${skills.length} 项 · 出战 ${skills.filter((s) => s.in_slot).length}`, class: skills.length ? 'pill-jade' : 'pill-neutral' },
      true, body);
  }

  function renderPotentialCard(dump) {
    const pot = dump.potential_summary || { available: false };
    if (!pot.available) {
      return obsCard('潜能加点面板', { text: '未启用', class: 'pill-neutral' }, false,
        el('span', { class: 'meta-text', text: '当前角色存档未包含潜能加点字段；合并潜能分支后将自动展示总点、方案余点与洗点次数。' }));
    }
    const plans = pot.potential_plan && typeof pot.potential_plan === 'object' ? pot.potential_plan : {};
    const points = pot.potential_point && typeof pot.potential_point === 'object' ? pot.potential_point : {};
    const opened = pot.open_potential_plan && typeof pot.open_potential_plan === 'object' ? pot.open_potential_plan : {};
    const keys = Array.from(new Set([
      '0', ...Object.keys(plans), ...Object.keys(points), ...Object.keys(opened),
      String(pot.used_potential_plan ?? 0),
    ])).sort((a, b) => Number(a) - Number(b));
    const planRows = keys.map((key) => {
      const alloc = plans[key] && typeof plans[key] === 'object' ? plans[key] : {};
      const allocated = Object.values(alloc).reduce((sum, value) => sum + (Number(value) || 0), 0);
      const isOpen = key === '0' || opened[key] === true;
      const active = Number(key) === Number(pot.used_potential_plan);
      const attrs = Object.entries(alloc)
        .filter(([, value]) => Number(value))
        .map(([name, value]) => `${name} ${value}`)
        .join(' · ') || '未分配';
      return el('tr', {},
        el('td', {},
          el('strong', { text: `方案 ${key}` }),
          active ? el('span', { class: 'pill pill-jade ml-6', text: '当前' }) : null
        ),
        el('td', { text: `${isOpen ? '已开放' : '未开放'} · ${attrs}` }),
        el('td', { class: 'mono', text: fmtNum(allocated) }),
        el('td', { class: 'mono', text: fmtNum(points[key] ?? '-') })
      );
    });
    const body = el('div', { class: 'stack-10' },
      el('div', { class: 'kv-grid' },
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '总潜能点' }), el('div', { class: 'kv-v mono', text: fmtNum(pot.total_potential_point) })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '当前方案' }), el('div', { class: 'kv-v mono', text: fmtNum(pot.used_potential_plan) })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '上次方案' }), el('div', { class: 'kv-v mono', text: fmtNum(pot.last_potential_plan) })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '洗点次数' }), el('div', { class: 'kv-v mono', text: fmtNum(pot.wash_time) })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '经验兑换潜能' }), el('div', { class: 'kv-v mono', text: fmtNum(pot.exp_potential) })),
        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '钻石 / 免费钻石' }), el('div', { class: 'kv-v mono', text: `${fmtNum(pot.diamond)} / ${fmtNum(pot.free_diamond)}` }))
      ),
      el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
        el('thead', {}, el('tr', {},
          el('th', { text: '方案' }),
          el('th', { text: '属性分配' }),
          el('th', { text: '已分配' }),
          el('th', { text: '剩余点' })
        )),
        el('tbody', {}, ...planRows)
      ))
    );
    return obsCard('潜能加点面板', { text: `总点 ${fmtNum(pot.total_potential_point)} · 洗点 ${fmtNum(pot.wash_time)}`, class: 'pill-jade' }, true, body);
  }

  function renderSocialSummaryCard(dump) {
    const social = dump.social_summary || { in_team: false };
    if (!social.in_team) {
      return obsCard('队伍状态', { text: '未组队', class: 'pill-neutral' }, false,
        el('span', { class: 'meta-text', text: '当前角色未加入队伍。' }));
    }
    const target = social.target !== undefined && social.target !== null ? social.target : '无';
    const body = el('div', { class: 'kv-grid' },
      el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '队伍身份' }), el('div', { class: 'kv-v', text: social.is_leader ? '队长' : '队员' })),
      el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '队伍成员' }), el('div', { class: 'kv-v mono', text: `${social.member_count} / ${social.capacity}` })),
      el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '队伍目标' }), el('div', { class: 'kv-v mono', text: fmtNum(target) }))
    );
    return obsCard('队伍状态', { text: `${social.member_count}/${social.capacity} · ${social.is_leader ? '队长' : '队员'}`, class: 'pill-jade' }, true, body);
  }

  function renderPlayerDumpCards(p) {
    const dump = currentPlayerDump(p);
    const refreshBtn = el('button', {
      type: 'button', class: 'btn btn-sm', text: '刷新快照 (@dump)',
      onclick: async () => {
        try {
          const res = await api(`/api/player/dump?guid=${p.guid}`);
          state.playerDump = res.data;
          state.playerDumpGuid = p.guid;
          renderPlayers();
        } catch (e) { toast(e.message, 'err'); }
      },
    });
    const attrCard = el('div', { class: 'action-box' },
      el('div', { class: 'row-between' },
        el('h3', { text: '修为与战斗属性' }),
        el('div', { class: 'gap-6' },
          el('span', { class: 'pill pill-neutral', text: dump ? `快照 r${dump.revision ?? p.revision}` : '未读取' }),
          refreshBtn
        )
      )
    );
    if (!dump) {
      attrCard.appendChild(el('div', { class: 'meta-text', text: '正在读取实时 @dump 快照…若内容为空请点击刷新。' }));
      return el('div', { class: 'stack-14' }, attrCard);
    }
    const summary = dump.attr_summary || {};
    const attr = dump.attr || {};
    const statValue = (key) => {
      if (key === 'max_xiuwei') {
        return summary.max_xiuwei !== undefined ? summary.max_xiuwei : dump.max_xiuwei;
      }
      return summary[key] !== undefined ? summary[key] : attr[key];
    };
    attrCard.appendChild(el('div', { class: 'stat-grid' }, ...ATTR_SUMMARY_ROWS.map(([key, label]) =>
      el('div', { class: 'stat' },
        el('div', { class: 'stat-k', text: `${label} · ${key}` }),
        el('div', { class: 'stat-v mono', text: fmtNum(statValue(key)) })
      )
    )));

    const bonuses = dump.equipment && typeof dump.equipment === 'object' ? dump.equipment : {};
    const bonusEntries = Object.entries(bonuses).filter(([, v]) => Number(v) !== 0);
    const equipCard = el('div', { class: 'action-box' },
      el('div', { class: 'row-between' },
        el('h3', { text: '装备加成' }),
        el('span', { class: 'pill pill-neutral', text: bonusEntries.length ? `${bonusEntries.length} 项` : '无加成' })
      ),
      bonusEntries.length
        ? el('div', { class: 'chips' }, ...bonusEntries.map(([k, v]) =>
            el('span', { class: 'chip mono', text: `${k} ${Number(v) >= 0 ? '+' : ''}${fmtNum(v)}` })))
        : el('span', { class: 'meta-text', text: '当前未穿戴装备，或装备未提供属性加成。' })
    );

    const gems = dump.diamond_items_named || [];
    const gemRows = [...gems].sort((a, b) => (Number(a.index) || 0) - (Number(b.index) || 0));
    const gemCard = el('div', { class: 'action-box' },
      el('div', { class: 'row-between' },
        el('h3', { text: '宝石袋' }),
        el('span', { class: 'pill pill-neutral', text: `${gems.length} 叠` })
      ),
      gemRows.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
            el('thead', {}, el('tr', {},
              el('th', { text: '格位' }),
              el('th', { text: '宝石' }),
              el('th', { text: '数量' })
            )),
            el('tbody', {}, ...gemRows.map((g) => el('tr', {},
              el('td', { class: 'mono', text: Number.isInteger(g.index) ? g.index : '-' }),
              el('td', {},
                el('strong', { text: g.name || `#${g.no}` }),
                el('span', { class: 'meta-text', text: ` #${g.no}${g.source ? ' · ' + g.source : ''}` })
              ),
              el('td', { class: 'mono', text: `× ${g.count}` })
            )))
          ))
        : el('div', { class: 'empty-state', text: '宝石袋为空。' })
    );

    return el('div', { class: 'stack-14' },
      attrCard,
      el('div', { class: 'form-grid' }, equipCard, gemCard),
      el('div', { class: 'obs-list' },
        renderEquipmentDetailCard(dump),
        renderSkillsDetailCard(dump),
        renderPotentialCard(dump),
        renderSocialSummaryCard(dump)
      )
    );
  }

  function renderPlayerStatsTab(p) {
    const lvInput = el('input', { type: 'number', min: 1, max: 255, value: p.level ?? 1, class: 'input' });
    const expInput = el('input', { type: 'number', min: 1, value: 1000, class: 'input' });
    const hpInput = el('input', { type: 'number', min: 1, value: p.hp ?? 1, class: 'input' });
    const curSel = el('select', { class: 'select' },
      el('option', { value: 'gold', text: '铜钱 (gold)' }),
      el('option', { value: 'silver', text: '银两 (silver)' })
    );
    const curAmt = el('input', { type: 'number', min: 0, max: 100000, value: p.gold ?? 0, class: 'input' });

    const run = async (payload, okMsg) => {
      try {
        await postAction({ guid: p.guid, ...payload }, okMsg);
        await loadPlayers();
      } catch (e) { toast(e.message, 'err'); }
    };

    return el('div', { class: 'stack-14' },
      renderPlayerDumpCards(p),
      el('div', { class: 'form-grid' },
        el('div', { class: 'action-box' },
          el('h3', { text: '调整等级 (@lv)' }),
          el('div', { class: 'form-row' }, lvInput,
            el('button', { type: 'button', class: 'btn btn-primary', text: '设置等级', onclick: () => run({ action: 'lv', level: Number(lvInput.value) }, '已设置等级') })
          )
        ),
        el('div', { class: 'action-box' },
          el('h3', { text: '发放经验 (@exp)' }),
          el('div', { class: 'form-row' }, expInput,
            el('button', { type: 'button', class: 'btn btn-primary', text: '发放经验', disabled: !state.consoleFlags.catalog_items, onclick: () => run({ action: 'exp', amount: Number(expInput.value) }, '已发放经验') })
          ),
          !state.consoleFlags.catalog_items ? el('span', { class: 'meta-text', text: '需要 catalog_items 模式' }) : null
        ),
        el('div', { class: 'action-box' },
          el('h3', { text: '调整当前生命值 (@hp)' }),
          el('div', { class: 'form-row' }, hpInput,
            el('button', { type: 'button', class: 'btn btn-primary', text: '设置生命值', onclick: () => run({ action: 'hp', hp: Number(hpInput.value) }, '已设置生命值') })
          )
        ),
        el('div', { class: 'action-box' },
          el('h3', { text: '武器显隐 (@weapon)' }),
          el('div', { class: 'form-row' },
            el('button', { type: 'button', class: 'btn', text: '显示武器', onclick: () => run({ action: 'weapon', hidden: 0 }, '已显示武器') }),
            el('button', { type: 'button', class: 'btn', text: '隐藏武器', onclick: () => run({ action: 'weapon', hidden: 1 }, '已隐藏武器') })
          )
        ),
        el('div', { class: 'action-box action-box-amber' },
          el('div', { class: 'row-between' },
            el('h3', { text: '调试余额覆写 (@fixture)' }),
            el('span', { class: 'pill pill-amber', text: '调试覆写' })
          ),
          el('div', { class: 'form-row' }, curSel, curAmt,
            el('button', { type: 'button', class: 'btn', disabled: !state.consoleFlags.test_balances, text: '覆写余额', onclick: () => run({ action: 'fixture', currency: curSel.value, amount: Number(curAmt.value) }, '已覆写调试余额') })
          ),
          !state.consoleFlags.test_balances ? el('span', { class: 'meta-text', text: '当前模式未启用 test_balances' }) : null
        )
      ),
      el('div', { class: 'action-box action-box-amber' },
        el('div', { class: 'row-between' },
          el('h3', { text: '安全测试预设' }),
          el('span', { class: 'pill pill-amber', text: '复用 Console 命令' })
        ),
        el('div', { class: 'form-row' },
          el('button', {
            type: 'button', class: 'btn btn-primary',
            disabled: !(state.consoleFlags.test_balances && state.consoleFlags.catalog_items),
            text: '备齐 68 级测试环境',
            onclick: () => {
              if (!window.confirm('确认执行「备齐 68 级测试环境」？将把等级设为 68、铜钱覆写为 100000，并发放玉珀 ×5 与绝学心得丹 ×10。')) return;
              run({ action: 'preset_growth_lab' }, '已备齐 68 级测试环境');
            },
          })
        ),
        !(state.consoleFlags.test_balances && state.consoleFlags.catalog_items)
          ? el('span', { class: 'meta-text', text: '需要同时开启 test_balances 与 catalog_items 模式' }) : null,
        el('div', { class: 'stack-6' },
          el('div', { class: 'meta-text', text: '测试铜钱快捷按钮' }),
          el('div', { class: 'form-row' }, ...MONEY_SHORTCUTS.map(([label, amount]) =>
            el('button', {
              type: 'button', class: 'btn btn-sm', disabled: !state.consoleFlags.test_balances,
              text: `铜钱 ${label}`,
              onclick: () => run({ action: 'grant_money_cap', currency: 'gold', amount }, `已设置测试铜钱 ${label}`),
            })
          ))
        ),
        el('div', { class: 'stack-6' },
          el('div', { class: 'meta-text', text: '测试银两快捷按钮' }),
          el('div', { class: 'form-row' }, ...MONEY_SHORTCUTS.map(([label, amount]) =>
            el('button', {
              type: 'button', class: 'btn btn-sm', disabled: !state.consoleFlags.test_balances,
              text: `银两 ${label}`,
              onclick: () => run({ action: 'grant_money_cap', currency: 'silver', amount }, `已设置测试银两 ${label}`),
            })
          ))
        ),
        !state.consoleFlags.test_balances ? el('span', { class: 'meta-text', text: '当前模式未启用 test_balances' }) : null
      )
    );
  }

  function renderPlayerItemsTab(p) {
    const itemId = el('input', { type: 'number', min: 1, placeholder: '物品编号，如 313001', class: 'input grow' });
    const itemQty = el('input', { type: 'number', min: 1, max: 99999, value: 1, class: 'input w-qty' });
    const itemNameHint = el('div', { class: 'meta-text', text: '时装和坐骑用激活道具编号发放，在背包中使用。宝石自动进宝石包。' });

    const equipId = el('input', { type: 'number', min: 1, placeholder: '装备编号，如 101172', class: 'input grow' });
    const equipNameHint = el('div', { class: 'meta-text', text: '仅支持无强化基础装备模板。' });

    const run = async (payload, okMsg) => {
      try {
        await postAction({ guid: p.guid, ...payload }, okMsg);
        await loadPlayers();
      } catch (e) { toast(e.message, 'err'); }
    };

    const itemQuick = el('div', { class: 'gap-6' }, ...[1, 10, 50].map((n) =>
      el('button', { type: 'button', class: 'btn btn-sm', text: `+${n}`, onclick: () => { itemQty.value = String(n); } })
    ));

    const dump = currentPlayerDump(p);
    const sourceInput = el('input', { type: 'number', min: 1, class: 'input w-qty', placeholder: '来源格位' });
    const targetInput = el('input', { type: 'number', min: 1, class: 'input w-qty', placeholder: '目标格位' });
    const splitInput = el('input', { type: 'number', min: 1, class: 'input w-qty', value: 1, placeholder: '拆分数量' });
    const readSlot = (input, label) => {
      const n = Number(input.value);
      if (!Number.isInteger(n) || n < 1) {
        toast(`请填写有效的${label}（从 1 起）`, 'err');
        return null;
      }
      return n;
    };
    const runSplit = () => {
      const source = readSlot(sourceInput, '来源格位');
      const target = readSlot(targetInput, '目标格位');
      const split = readSlot(splitInput, '拆分数量');
      if (source === null || target === null || split === null) return;
      run({ action: 'stack_split', source, split, target }, '已拆分背包物品');
    };
    const runMove = () => {
      const source = readSlot(sourceInput, '来源格位');
      const target = readSlot(targetInput, '目标格位');
      if (source === null || target === null) return;
      run({ action: 'stack_move', source, target }, '已移动/交换背包物品');
    };
    const runMerge = () => {
      const source = readSlot(sourceInput, '来源格位');
      const target = readSlot(targetInput, '目标格位');
      if (source === null || target === null) return;
      run({ action: 'stack_merge', source, target }, '已合并背包物品');
    };

    const normalItems = [...(dump?.normal_items_named || [])]
      .sort((a, b) => (Number(a.index) || 0) - (Number(b.index) || 0));
    const bagRows = normalItems.length
      ? el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
          el('thead', {}, el('tr', {},
            el('th', { text: '格位' }),
            el('th', { text: '物品' }),
            el('th', { text: '数量' }),
            el('th', { text: '快捷填入' })
          )),
          el('tbody', {}, ...normalItems.map((it) => {
            const slot = Number.isInteger(it.index) ? it.index : null;
            return el('tr', {},
              el('td', { class: 'mono', text: slot ?? '-' }),
              el('td', {},
                el('strong', { text: it.name || `#${it.no}` }),
                el('span', { class: 'meta-text', text: ` #${it.no}` })
              ),
              el('td', { class: 'mono', text: `× ${it.count}` }),
              el('td', {}, slot === null
                ? '-'
                : el('div', { class: 'gap-6' },
                    el('button', { type: 'button', class: 'btn btn-sm', text: '设为来源', onclick: () => { sourceInput.value = String(slot); } }),
                    el('button', { type: 'button', class: 'btn btn-sm', text: '设为目标', onclick: () => { targetInput.value = String(slot); } })
                  ))
            );
          }))
        ))
      : el('span', { class: 'meta-text', text: dump ? '普通背包当前为空。' : '正在读取实时快照，稍候即可填入格位。' });

    const bagBox = el('div', { class: 'action-box' },
      el('div', { class: 'row-between' },
        el('h3', { text: '背包快捷移位 / 拆分 / 合并 (@split @move @merge)' }),
        el('span', { class: 'pill pill-amber', text: '格位从 1 起' })
      ),
      el('div', { class: 'form-row' }, sourceInput, targetInput, splitInput,
        el('button', { type: 'button', class: 'btn btn-primary', disabled: !state.consoleFlags.catalog_items, text: '拆分 (@split)', onclick: runSplit }),
        el('button', { type: 'button', class: 'btn', disabled: !state.consoleFlags.catalog_items, text: '移动/交换 (@move)', onclick: runMove }),
        el('button', { type: 'button', class: 'btn', disabled: !state.consoleFlags.catalog_items, text: '合并 (@merge)', onclick: runMerge })
      ),
      el('div', { class: 'meta-text', text: '服务端格位从 1 起，下方快照 index 即服务端格位。拆分要求目标格为空且数量小于原叠；合并要求同种物品且不超过堆叠上限。' }),
      bagRows
    );

    return el('div', { class: 'stack-14' },
      el('div', { class: 'action-box' },
        el('h3', { text: '发放物品、时装、坐骑与宝石 (@add)' }),
        buildCatalogPicker('stuff_items', '搜普通物品（中文名或 ID）', (it) => {
          itemId.value = it.key;
          itemNameHint.textContent = `已选普通物品：${it.name} (#${it.key}) · ${it.meta}`;
        }),
        buildCatalogPicker('task_stuffs', '搜任务物品（中文名或 ID）', (it) => {
          itemId.value = it.key;
          itemNameHint.textContent = `已选任务物品：${it.name} (#${it.key}) · ${it.meta}`;
        }),
        itemNameHint,
        el('div', { class: 'form-row' }, itemId, itemQty, itemQuick,
          el('button', { type: 'button', class: 'btn btn-primary', text: '发放物品', onclick: () => run({ action: 'add', item_no: Number(itemId.value), qty: Number(itemQty.value) }, '已发放物品') })
        )
      ),
      el('div', { class: 'action-box' },
        el('h3', { text: '发放装备 (@equip)' }),
        buildCatalogPicker('equips', '搜装备（中文名或 ID）', (it) => {
          equipId.value = it.key;
          equipNameHint.textContent = `已选装备：${it.name} (#${it.key}) · ${it.meta}`;
        }),
        equipNameHint,
        el('div', { class: 'form-row' }, equipId,
          el('button', { type: 'button', class: 'btn btn-primary', text: '发放装备', disabled: !state.consoleFlags.catalog_items, onclick: () => run({ action: 'equip', equip_no: Number(equipId.value) }, '已发放装备') })
        )
      ),
      bagBox
    );
  }

  function renderPlayerTravelTab(p) {
    const markerInput = el('input', { type: 'text', value: 'home', placeholder: 'home 或标记点名', class: 'input grow' });
    const maps = state.playerScenes.filter((s) => !(p.missing_maps || []).includes(s.id));
    const mapSel = el('select', { class: 'select grow', 'aria-label': '传送目的地' });
    const travel = el('button', { type: 'button', class: 'btn btn-primary', text: '切换场景',
      onclick: () => run({ action: 'map', dest: mapSel.value }, '已发起跨图传送') });
    const filterMaps = (query) => {
      const current = mapSel.value;
      const options = maps.map((s) => el('option', {
        value: s.is_home ? 'home' : String(s.id),
        text: (s.is_home ? 'home（返回主场景）' : '') + s.id + ' · ' + (s.name || '未知场景')
      })).filter((option) => option.textContent.toLowerCase().includes(query.trim().toLowerCase()));
      mapSel.replaceChildren(...options);
      if (options.some((option) => option.value === current)) mapSel.value = current;
      travel.disabled = !!p.pending || !options.length;
    };
    const search = el('input', { type: 'search', class: 'input grow', placeholder: '搜索场景名或编号',
      oninput: (e) => filterMaps(e.target.value) });
    filterMaps('');
    const btnSel = el('select', { class: 'select' },
      el('option', { value: 'dress', text: 'dress (外观入口 → 15229)' }),
      el('option', { value: 'bag', text: 'bag (背包入口 → 15229)' })
    );

    const run = async (payload, okMsg) => {
      try {
        const res = await postAction({ guid: p.guid, ...payload }, okMsg);
        await loadPlayers();
        return res;
      } catch (e) { toast(e.message, 'err'); return null; }
    };

    return el('div', { class: 'stack-14' },
      el('div', { class: 'form-grid' },
        el('div', { class: 'action-box' },
          el('h3', { text: '同图传送 (@tp)' }),
          el('div', { class: 'form-row' }, markerInput,
            el('button', { type: 'button', class: 'btn btn-primary', text: '传送到标记点', onclick: () => run({ action: 'tp', target: markerInput.value.trim() }, '已传送到标记点') })
          )
        ),
        el('div', { class: 'action-box' },
          el('h3', { text: '跨图传送 (@map)' }),
          search,
          el('div', { class: 'form-row' }, mapSel, travel)
        ),
        el('div', { class: 'action-box action-box-amber' },
          el('div', { class: 'row-between' },
            el('h3', { text: '序章任务快捷调试' }),
            el('span', { class: 'pill pill-amber', text: '调试指令' })
          ),
          btnSel,
          el('div', { class: 'form-row' },
            el('button', { type: 'button', class: 'btn', text: '提供 (@offer)', disabled: !state.consoleFlags.catalog_items, onclick: () => run({ action: 'offer', button: btnSel.value }, '已提供序章任务') }),
            el('button', { type: 'button', class: 'btn', text: '接取 (@accept)', disabled: !state.consoleFlags.catalog_items, onclick: () => run({ action: 'accept', button: btnSel.value }, '已设为进行中') }),
            el('button', { type: 'button', class: 'btn', text: '追踪 (@track)', disabled: !state.consoleFlags.catalog_items, onclick: () => run({ action: 'track', button: btnSel.value }, '已设置追踪') })
          )
        )
      ),
      el('div', { class: 'action-box action-box-amber' },
        el('div', { class: 'row-between' },
          el('h3', { text: '章节快捷控制 (@chapter)' }),
          el('span', { class: 'pill pill-amber', text: '调试指令' })
        ),
        el('div', { class: 'form-row' },
          el('button', {
            type: 'button', class: 'btn', disabled: !state.consoleFlags.catalog_items,
            text: '查看章节状态 (@chapter)',
            onclick: async () => {
              const res = await run({ action: 'chapter_status' }, '已读取章节状态');
              if (res) {
                const r = res.result || {};
                toast(`已完成 ${(r.completed || []).length} 项 · 进行中 ${(r.active || []).length} 项 · 追踪 ${r.tracking ? '开' : '关'}`);
              }
            },
          }),
          el('button', {
            type: 'button', class: 'btn', disabled: !state.consoleFlags.catalog_items,
            text: '提供支线 19080 (@chapter offer 19080)',
            onclick: () => run({ action: 'chapter_side_19080' }, '已提供支线任务 19080'),
          }),
          el('button', {
            type: 'button', class: 'btn btn-danger', disabled: !state.consoleFlags.catalog_items,
            text: '回放任务通知 (@chapter replay)',
            onclick: async () => {
              if (!window.confirm('确认回放当前角色的任务通知？这会重新向客户端推送当前任务通知，不改动任务状态。')) return;
              await run({ action: 'chapter_replay' }, '已回放任务通知');
            },
          })
        ),
        el('div', { class: 'meta-text', text: '@chapter offer 19080 需角色位于江南(5)且支线可用；@chapter replay 需角色有进行中的任务。' })
      )
    );
  }

  function renderPlayerSocialTab(p) {
    const others = state.players.filter((x) => x.guid !== p.guid);
    const targetSel = el('select', { class: 'select grow' },
      ...others.map((o) => el('option', { value: String(o.guid), text: `${o.nickname} (GUID ${o.guid})` }))
    );

    const run = async (payload, okMsg) => {
      try {
        await postAction({ guid: p.guid, ...payload }, okMsg);
        await loadPlayers();
      } catch (e) { toast(e.message, 'err'); }
    };

    const dumpBtn = el('button', {
      type: 'button', class: 'btn btn-primary', text: '读取实时快照 (@dump)',
      onclick: async () => {
        try {
          const res = await api(`/api/player/dump?guid=${p.guid}`);
          state.playerDump = res.data;
          state.playerDumpGuid = p.guid;
          renderPlayers();
        } catch (e) { toast(e.message, 'err'); }
      },
    });

    return el('div', { class: 'stack-14' },
      el('div', { class: 'form-grid' },
        el('div', { class: 'action-box' },
          el('h3', { text: '禁言与聊天指令权限' }),
          el('div', { class: 'form-row' },
            el('button', { type: 'button', class: 'btn', text: p.muted ? '解除禁言' : '开启禁言', onclick: () => run({ action: 'mute', enabled: p.muted ? 0 : 1 }, p.muted ? '已解除禁言' : '已开启禁言') }),
            el('button', { type: 'button', class: 'btn', disabled: !state.consoleFlags.chat_controls, text: p.chat_gm ? '收回聊天GM' : '授予聊天GM', onclick: () => run({ action: 'gm', enabled: p.chat_gm ? 0 : 1 }, p.chat_gm ? '已收回聊天GM权限' : '已授予聊天GM权限') })
          )
        ),
        el('div', { class: 'action-box' },
          el('h3', { text: '黑名单 (@block)' }),
          others.length
            ? el('div', { class: 'form-row' }, targetSel,
                el('button', { type: 'button', class: 'btn', text: '屏蔽', onclick: () => run({ action: 'block', target_guid: Number(targetSel.value), enabled: 1 }, '已屏蔽目标') }),
                el('button', { type: 'button', class: 'btn', text: '取消屏蔽', onclick: () => run({ action: 'block', target_guid: Number(targetSel.value), enabled: 0 }, '已取消屏蔽') })
              )
            : el('span', { class: 'meta-text', text: '需至少两名在线玩家。' })
        )
      ),
      el('div', { class: 'action-box' },
        el('div', { class: 'panel-head mb-4' }, el('h3', { text: '实时属性与背包快照' }), dumpBtn),
        state.playerDump
          ? el('div', { class: 'stack-10' },
              el('div', { class: 'kv-grid' },
                el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '普通背包物品' }), el('div', { class: 'kv-v', text: (state.playerDump.normal_items_named || []).length ? `${state.playerDump.normal_items_named.length} 叠` : '空' })),
                el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '任务背包物品' }), el('div', { class: 'kv-v', text: (state.playerDump.task_items_named || []).length ? `${state.playerDump.task_items_named.length} 叠` : '空' })),
                el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '当前任务' }), el('div', { class: 'kv-v', text: (state.playerDump.tasks_named || []).map((t) => `${t.no} ${t.name || ''}(s=${t.state})`).join('；') || '无' }))
              ),
              el('pre', { class: 'json-box', text: JSON.stringify(state.playerDump, null, 2) })
            )
          : el('span', { class: 'meta-text', text: '点击上方按钮读取该角色当前 @dump（含实表中文名匹配）。' })
      )
    );
  }

  async function loadScenes() {
    const res = await api(`/api/scene?scene_id=${state.sceneId}`);
    state.sceneData = res.data;
    if (state.sceneSubtab === 'npcs') {
      const nres = await api(`/api/scene/npcs?scene_id=${state.sceneId}&q=${encodeURIComponent(state.npcQuery)}&offset=${state.npcOffset}&limit=30&spawnable=${state.npcOnlySpawnable ? 1 : 0}`);
      state.npcData = nres.data;
    } else if (state.sceneSubtab === 'monsters') {
      const mres = await api(`/api/scene/monsters?scene_id=${state.sceneId}&q=${encodeURIComponent(state.mobQuery)}&offset=${state.mobOffset}&limit=30`);
      state.mobData = mres.data;
    }
    renderScenes();
  }

  function renderScenes() {
    const root = document.getElementById('view-scenes');
    const sd = state.sceneData;
    if (!sd) return;

    const sceneSel = el('select', {
      class: 'select',
      onchange: () => {
        state.sceneId = Number(sceneSel.value);
        state.npcOffset = 0;
        state.mobOffset = 0;
        loadScenes().catch((e) => toast(e.message, 'err'));
      },
    }, ...(sd.scenes || []).map((s) =>
      el('option', {
        value: String(s.id),
        selected: s.id === state.sceneId,
        text: `${s.id} · ${s.name || '未知'}${s.is_home ? ' (主图)' : ''}`,
      })
    ));

    const head = el('div', { class: 'view-head' },
      el('div', {},
        el('h1', { text: '场景与刷怪' }),
        el('p', { text: '仅展示台服 spaces.s*.npc 与 spaces.s*.monster 实表点位；带阻断原因的点位不绕过校验。' })
      ),
      sceneSel
    );

    const tabs = el('div', { class: 'tabs' },
      ...[
        ['live', `当前实体 (${sd.npcs.length} NPC / ${sd.monsters.length} 怪)`],
        ['npcs', '实表 NPC 点位'],
        ['monsters', '实表怪物点位'],
      ].map(([id, label]) => el('button', {
        type: 'button',
        class: `tab${state.sceneSubtab === id ? ' active' : ''}`,
        text: label,
        onclick: () => {
          state.sceneSubtab = id;
          loadScenes().catch((e) => toast(e.message, 'err'));
        },
      }))
    );

    const body = el('div', { class: 'panel' });
    if (state.sceneSubtab === 'live') {
      if (!sd.live) {
        clearAndAppend(body, el('div', { class: 'empty-state', text: '当前为离线只读模式；切换上方「实表 NPC 点位」或「实表怪物点位」可浏览台服点位数据。' }));
      } else {
        const npcTbl = sd.npcs.length
          ? el('table', { class: 'grid' },
              el('thead', {}, el('tr', {}, el('th', { text: '点位' }), el('th', { text: 'GUID' }), el('th', { text: '模板 / 名称' }), el('th', { text: '坐标' }), el('th', { text: '操作' }))),
              el('tbody', {}, ...sd.npcs.map((n) => el('tr', {},
                el('td', { class: 'mono', text: n.placement }),
                el('td', { class: 'mono', text: n.guid }),
                el('td', { text: `${n.name || '(无名)'} #${n.template}${n.title ? ' · ' + n.title : ''}` }),
                el('td', { class: 'mono', text: fmtPos(n.position) }),
                el('td', {}, el('button', {
                  type: 'button', class: 'btn btn-sm btn-danger', text: '移除',
                  onclick: async () => {
                    try {
                      await postAction({ action: 'despawn', placement: n.placement }, `已移除 NPC 点位 ${n.placement}`);
                      await loadScenes();
                    } catch (e) { toast(e.message, 'err'); }
                  },
                }))
              )))
            )
          : el('div', { class: 'empty-state', text: '当前主图没有已生成的服务端 NPC。' });

        const mobTbl = sd.monsters.length
          ? el('table', { class: 'grid' },
              el('thead', {}, el('tr', {}, el('th', { text: '场景:点位' }), el('th', { text: 'GUID' }), el('th', { text: '模板 / 名称' }), el('th', { text: '坐标' }), el('th', { text: '操作' }))),
              el('tbody', {}, ...sd.monsters.map((m) => el('tr', {},
                el('td', { class: 'mono', text: `${m.scene}:${m.serial}` }),
                el('td', { class: 'mono', text: m.guid }),
                el('td', { text: `${m.name || '(无名)'} #${m.template}` }),
                el('td', { class: 'mono', text: fmtPos(m.position) }),
                el('td', {}, el('button', {
                  type: 'button', class: 'btn btn-sm btn-danger', text: '移除',
                  onclick: async () => {
                    try {
                      await postAction({ action: 'unmonster', scene: m.scene, serial: m.serial }, `已移除怪物 ${m.scene}:${m.serial}`);
                      await loadScenes();
                    } catch (e) { toast(e.message, 'err'); }
                  },
                }))
              )))
            )
          : el('div', { class: 'empty-state', text: '当前没有已生成的怪物。' });

        const reserveScene = el('input', { type: 'number', min: 1, class: 'input w-qty', value: state.sceneId, placeholder: '场景编号' });
        const reserveSerial = el('input', { type: 'number', min: 1, class: 'input w-qty', placeholder: '预留 serial' });
        const runReserve = async (action, okLabel) => {
          const scene = Number(reserveScene.value);
          const serial = Number(reserveSerial.value);
          if (!Number.isInteger(scene) || scene < 1 || !Number.isInteger(serial) || serial < 1) {
            toast('请填写正整数场景与 serial', 'err');
            return;
          }
          try {
            await postAction({ action, scene, serial }, okLabel);
            await loadScenes();
          } catch (e) { toast(e.message, 'err'); }
        };
        const reserveBox = el('div', { class: 'action-box mt-18' },
          el('div', { class: 'row-between' },
            el('h3', { text: '预留怪控制 (@reservation / @unreservation)' }),
            el('span', { class: 'pill pill-amber', text: '世界级' })
          ),
          el('div', { class: 'form-row' }, reserveScene, reserveSerial,
            el('button', { type: 'button', class: 'btn btn-primary', text: '预留并生成 (@reservation)', onclick: () => runReserve('reservation', '已预留怪物点位') }),
            el('button', { type: 'button', class: 'btn btn-danger', text: '取消预留 (@unreservation)', onclick: () => runReserve('unreservation', '已取消预留点位') })
          ),
          el('div', { class: 'meta-text', text: 'scene / serial 取台服 spaces.sN.reservation 实表（例如江南 5 的 10006 点位）。' })
        );

        clearAndAppend(body,
          el('div', { class: 'panel-head' }, el('h2', { text: '已生成 NPC' })),
          el('div', { class: 'table-wrap' }, npcTbl),
          el('div', { class: 'panel-head mt-18' }, el('h2', { text: '已生成怪物' })),
          el('div', { class: 'table-wrap' }, mobTbl),
          reserveBox
        );
      }
    } else if (state.sceneSubtab === 'npcs') {
      const nd = state.npcData;
      const qInput = el('input', { type: 'search', class: 'input grow', value: state.npcQuery, placeholder: '搜点位编号 / NPC 编号 / 中文名' });
      const onlyChk = el('input', { type: 'checkbox', checked: state.npcOnlySpawnable });
      const searchBtn = el('button', {
        type: 'button', class: 'btn btn-primary', text: '筛选',
        onclick: () => {
          state.npcQuery = qInput.value.trim();
          state.npcOnlySpawnable = onlyChk.checked;
          state.npcOffset = 0;
          loadScenes().catch((e) => toast(e.message, 'err'));
        },
      });
      qInput.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') searchBtn.click(); });
      const toolbar = el('div', { class: 'form-row mb-12' },
        qInput,
        el('label', { class: 'toggle-chip' }, onlyChk, el('span', { text: '仅看无阻断可生成' })),
        searchBtn
      );
      if (!nd || !nd.exists) {
        clearAndAppend(body, toolbar, el('div', { class: 'empty-state', text: `未导出 ${nd?.table || 'NPC 点位表'}。` }));
      } else {
        const table = el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
          el('thead', {}, el('tr', {}, el('th', { text: '点位' }), el('th', { text: 'NPC 名称 / ID' }), el('th', { text: '坐标' }), el('th', { text: '状态 / 阻断' }), el('th', { text: '操作' }))),
          el('tbody', {}, ...nd.items.map((it) => el('tr', {},
            el('td', { class: 'mono', text: it.serial }),
            el('td', { text: `${it.name || '(无名)'} #${it.npc_no}${it.title ? ' · ' + it.title : ''}` }),
            el('td', { class: 'mono', text: fmtPos(it.position) }),
            el('td', {}, it.spawned
              ? el('span', { class: 'pill pill-jade', text: '已生成' })
              : it.blocked.length
                ? el('span', { class: 'pill pill-amber', text: it.blocked.join(', ') })
                : el('span', { class: 'pill pill-neutral', text: '可生成' })
            ),
            el('td', {},
              it.spawned
                ? el('button', {
                    type: 'button', class: 'btn btn-sm btn-danger', disabled: !state.live, text: '移除',
                    onclick: async () => {
                      try {
                        await postAction({ action: 'despawn', placement: it.serial }, `已移除 NPC ${it.serial}`);
                        await loadScenes();
                      } catch (e) { toast(e.message, 'err'); }
                    },
                  })
                : el('button', {
                    type: 'button', class: 'btn btn-sm btn-primary',
                    disabled: !state.live || state.sceneId !== sd.home_scene || it.blocked.length > 0,
                    text: '生成 NPC',
                    onclick: async () => {
                      try {
                        await postAction({ action: 'spawn', placement: it.serial }, `已生成 NPC 点位 ${it.serial}`);
                        await loadScenes();
                      } catch (e) { toast(e.message, 'err'); }
                    },
                  })
            )
          )))
        ));
        clearAndAppend(body, toolbar, table, buildPager(nd.total, state.npcOffset, 30, (off) => {
          state.npcOffset = off;
          loadScenes().catch((e) => toast(e.message, 'err'));
        }));
      }
    } else {
      const md = state.mobData;
      const qInput = el('input', { type: 'search', class: 'input grow', value: state.mobQuery, placeholder: '搜点位编号 / 怪物编号 / 中文名' });
      const searchBtn = el('button', {
        type: 'button', class: 'btn btn-primary', text: '筛选',
        onclick: () => {
          state.mobQuery = qInput.value.trim();
          state.mobOffset = 0;
          loadScenes().catch((e) => toast(e.message, 'err'));
        },
      });
      qInput.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') searchBtn.click(); });
      const toolbar = el('div', { class: 'form-row mb-12' }, qInput, searchBtn);
      if (!md || !md.exists || !md.total) {
        clearAndAppend(body, toolbar, el('div', { class: 'empty-state', text: `场景 ${state.sceneId} 的 ${md?.table || '怪物表'} 为空或未导出。可切换到 2104（惊变铁衣堡）或 5（江南）。` }));
      } else {
        const table = el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
          el('thead', {}, el('tr', {}, el('th', { text: '点位' }), el('th', { text: '怪物名称 / ID' }), el('th', { text: '类型 / 等级' }), el('th', { text: '坐标' }), el('th', { text: '操作' }))),
          el('tbody', {}, ...md.items.map((it) => el('tr', {},
            el('td', { class: 'mono', text: it.serial }),
            el('td', { text: `${it.name || '(无名)'} #${it.monster_no}` }),
            el('td', { text: `${it.base_type || '-'} · Lv.${it.level ?? '-'}` }),
            el('td', { class: 'mono', text: fmtPos(it.position) }),
            el('td', {}, it.spawned
              ? el('button', {
                  type: 'button', class: 'btn btn-sm btn-danger', disabled: !state.live, text: '移除',
                  onclick: async () => {
                    try {
                      await postAction({ action: 'unmonster', scene: it.scene, serial: it.serial }, `已移除怪物 ${it.scene}:${it.serial}`);
                      await loadScenes();
                    } catch (e) { toast(e.message, 'err'); }
                  },
                })
              : el('button', {
                  type: 'button', class: 'btn btn-sm btn-primary', disabled: !state.live || !it.valid, text: '生成怪物',
                  onclick: async () => {
                    try {
                      await postAction({ action: 'monster', scene: it.scene, serial: it.serial }, `已生成怪物 ${it.scene}:${it.serial}`);
                      await loadScenes();
                    } catch (e) { toast(e.message, 'err'); }
                  },
                })
            )
          )))
        ));
        clearAndAppend(body, toolbar, table, buildPager(md.total, state.mobOffset, 30, (off) => {
          state.mobOffset = off;
          loadScenes().catch((e) => toast(e.message, 'err'));
        }));
      }
    }

    clearAndAppend(root, head, tabs, body);
  }

  // Use the server's Taipei calendar, independently of the browser's zone.
  const festivalStatus = {
    running: '运行中', exchange_only: '仅兑换', ended: '已结束', not_started: '未开始',
    full: '完整支持', generic: '通用组件', plugin_required: '等待专用玩法',
    missing_reference: '引用缺失', disabled: '已停用',
  };
  const festivalParts = {
    signin: '签到', online: '登录奖励', compose: '合成', exchange: '集物兑换', circle: '集物',
    task: '节日任务', lottery: '时装抽奖', rebate: '返利', shop: '商城', token: '代币积分',
    commit: '提交', box: '宝匣', plugin: '专用玩法',
  };
  function festivalDate(stamp) {
    return new Date((stamp + 8 * 3600) * 1000).toISOString().slice(0, 19);
  }

  async function loadFestivals() {
    const root = document.getElementById('view-festivals');
    if (!root.childElementCount) root.append(el('p', { text: '正在核对归档中的节日和子活动…' }));
    const { data } = await api('/api/festivals?matrix=1');
    const { entries, activities } = data.matrix;
    const choose = (entry) => entry.status === 'generic' || entry.status === 'full';
    const title = (id) => {
      const e = entries[id];
      const year = e.start_time ? e.start_time[0] + ' 年 ' : '';
      const date = e.start_time ? e.start_time[1] + ' 月 ' + e.start_time[2] + ' 日' : '节日入口';
      return year + (e.name || date) + '（' + id + '）';
    };
    const field = (name, input) => el('label', { class: 'field' }, el('span', { text: name }), input);
    const head = el('div', { class: 'view-head' }, el('div', {},
      el('h1', { text: '节日活动' }),
      el('p', { text: '共 ' + Object.keys(entries).length + ' 个入口，可按年份、名称或子活动编号查找。时间按台北时间显示。' })
    ));
    const onError = (err) => toast(err.message, 'err');
    const edit = el('button', { type: 'submit', class: 'btn btn-primary', text: '发布计划' });
    const timeline = el('div', { class: 'fest-queue' });
    const form = el('form', { class: 'panel fest-editor' });
    const rotation = [];
    const name = el('input', { type: 'text', required: true, maxLength: 64, placeholder: '例如 spring-2018' });
    const rev = el('input', { type: 'number', required: true, min: 1, value: 1 });
    const batch = el('select', {}, el('option', { value: 'restore', text: '沿用本轮领奖和限购记录' }),
      el('option', { value: 'new', text: '新建批次，保留旧账' }));
    const npc = el('select', {}, el('option', { text: '不刷新', value: '' }),
      data.matrix.npc_batches.map(n => el('option', { value: n, text: '启用归档批次 ' + n })));
    const date = () => el('input', { type: 'datetime-local', step: 1 });
    const start = date(), end = date(), grace = date();
    start.value = festivalDate(data.now);
    const shared = el('input', { type: 'text', placeholder: '商品编号=数量，多个用逗号分隔' });
    const perPlayer = el('input', { type: 'text', placeholder: '留空使用实表限购' });
    const options = el('div', { class: 'fest-modes' });
    const selected = el('div', {});
    const search = el('input', { type: 'search', class: 'input', 'aria-label': '查找节日', placeholder: '搜索年份、活动名或编号' });
    const list = el('div', { class: 'fest-list' });
    const only = el('input', { type: 'checkbox' });
    const message = el('p', { class: 'inline-error', role: 'alert', hidden: true });
    let current = Object.keys(entries).find(id => choose(entries[id]));
    const canEdit = data.writable;
    const description = (m) => m.reason || m.components.map(k => festivalParts[k]).join('、');
    function showEntry(id, slot) {
      current = String(id);
      const entry = entries[id];
      const note = entry.start_time
        ? '原定 ' + entry.start_time.slice(0, 3).join('/') + ' 至 ' + entry.end_time.slice(0, 3).join('/')
        : '按开服天数开放';
      clearAndAppend(selected, el('h2', { text: title(id) }), el('p', { class: 'meta-text', text: note }));
      if (entry.reason) selected.append(el('p', { class: 'meta-text', text: entry.reason }));
      clearAndAppend(options, entry.modes.map(mode => {
        const m = activities[mode];
        const valid = m && choose(m) && choose(entry);
        const box = el('input', { type: 'checkbox', value: mode, disabled: !valid || !canEdit,
          checked: valid && slot && slot.modes.includes(mode) });
        const caption = m ? (description(m) + (m.shops.length ? '  商店 ' + m.shops.join('、') : '')) : '子活动表没有这条记录';
        return el('label', { class: valid ? 'fest-mode' : 'fest-mode is-off' }, box,
          el('span', {}, el('strong', { text: mode + '  ' + (m ? m.name : '引用缺失') }),
            el('small', { text: caption })));
      }));
      if (!slot) {
        const a = entry.start_time, b = entry.end_time;
        const asUtc = (d) => Date.UTC(d[0], d[1] - 1, ...d.slice(2));
        const delta = a && b ? (asUtc(b) - asUtc(a)) / 1000 : 0;
        const from = Date.parse(start.value + '+08:00') / 1000;
        end.value = grace.value = delta > 0 && Number.isFinite(from) ? festivalDate(from + delta) : '';
        shared.value = perPlayer.value = npc.value = '';
      } else {
        const fmt = (map) => Object.entries(map).map(([k, v]) => k + '=' + v).join(', ');
        start.value = festivalDate(slot.start_ts);
        end.value = festivalDate(slot.end_ts);
        grace.value = festivalDate(slot.exchange_until);
        npc.value = slot.npc_batch || '';
        shared.value = fmt(slot.server_limits);
        perPlayer.value = fmt(slot.dynamic_limits);
      }
      list.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.value === current)));
      updateButtons();
    }

    function renderList() {
      const query = search.value.trim().toLowerCase();
      const rows = Object.entries(entries).filter(([id, entry]) => {
        if (only.checked && !choose(entry)) return false;
        return [title(id), ...entry.modes.map(m => m + ' ' + (activities[m]?.name || ''))]
          .some(text => text.toLowerCase().includes(query));
      });
      clearAndAppend(list, rows.length ? rows.map(([id, entry]) => {
        const usable = choose(entry) ? entry.modes.filter(m => activities[m] && choose(activities[m])).length : 0;
        return el('button', { class: 'fest-entry', type: 'button', value: id,
          'aria-pressed': String(id === current), onclick: () => showEntry(id) },
          el('strong', { text: title(id) }),
          el('small', { text: usable ? '可选 ' + usable + ' / ' + entry.modes.length + ' 项' : festivalStatus[entry.status] }));
      }) : el('p', { class: 'empty-state', text: '没有匹配的节日，请换个关键词。' }));
    }

    const post = async (body) => {
      const result = await api('/api/festivals', { method: 'POST', body: JSON.stringify(body) });
      state.lastCmdResult = result;
      toast(result.result.published ? (body.action === 'stop' ? '已停止活动' : '已发布计划') : '该修订已生效', 'ok');
      await loadFestivals();
    };
    const series = el('section', { class: 'panel fest-runs' }, el('h2', { text: '已发布的计划' }));
    function loadPlan(instance) {
      name.value = instance.instance;
      rev.value = instance.revision + 1;
      batch.value = 'restore';
      rotation.splice(0, rotation.length, ...instance.rotation.slice(1));
      showEntry(instance.rotation[0].festival_id, instance.rotation[0]);
      renderQueue();
      name.focus();
    }
    for (const run of Object.values(data.instances)) {
      const stop = el('button', { type: 'button', text: '停止', class: 'btn btn-danger btn-sm',
        disabled: run.stopped || !canEdit, onclick: async () => {
          if (!window.confirm('停止 ' + run.instance + ' 的全部时段并撤销本次刷新？本轮记录会保留。')) return;
          stop.disabled = true;
          try { await post({ action: 'stop', instance: run.instance, revision: run.revision + 1 }); }
          catch (err) { stop.disabled = false; onError(err); }
        } });
      series.append(el('div', { class: 'fest-run' },
        el('strong', { text: run.instance }),
        el('span', { class: run.state === 'running' ? 'pill pill-jade' : 'pill pill-neutral', text: run.stopped ? '已停止' : festivalStatus[run.state] }),
        el('span', { class: 'meta-text', text: '修订 ' + run.revision + '，共 ' + run.rotation.length + ' 个时段' }),
        el('span', { class: 'fest-run-entry', text: run.festival_id ? title(run.festival_id) : '已结束' }),
        el('button', { type: 'button', text: '载入计划', class: 'btn btn-sm', onclick: () => loadPlan(run) }), stop));
    }

    const checked = () => [...options.querySelectorAll('input:checked')].map(x => Number(x.value));
    const goods = el('button', { type: 'button', class: 'btn btn-sm', text: '查商品编号' });
    const selectedShops = () => [...new Set(checked().flatMap(m => activities[m].shops))];
    goods.addEventListener('click', async () => {
      try {
        const shops = selectedShops();
        const items = (await Promise.all(shops.map(async shop => {
          const { data } = await api('/api/festivals?shop=' + shop);
          return data.map(item => ({ ...item, shop }));
        }))).flat();
        const find = el('input', { type: 'search', class: 'input', placeholder: '按编号或商品名查找',
          'aria-label': '查找商品' });
        const body = el('tbody');
        const draw = () => {
          const matches = items.filter(item => (item.id + ' ' + item.name).includes(find.value.trim()));
          clearAndAppend(body, matches.length ? matches.map(item => el('tr', {},
            [item.shop, item.id, item.name, item.blocked ? '进度规则待核，暂不开放' : item.limit ?? '无']
              .map(v => el('td', { text: v }))))
            : el('tr', {}, el('td', { colSpan: 4, text: '没有匹配的商品' })));
        };
        find.addEventListener('input', draw);
        draw();
        openDrawer('所选商店的商品', '共 ' + items.length + ' 项。限购填写商品编号，购买仍需满足原表条件。', [
          find, el('table', { class: 'grid' }, el('thead', {}, el('tr', {},
            ['商店', '商品编号', '商品名', '原表限购'].map(text => el('th', { text })))), body)
        ]);
        find.focus();
      } catch (e) { onError(e); }
    });
    const quota = (input) => {
      const map = {};
      for (const pair of input.value.trim().split(/[,，]/)) {
        if (!pair.trim()) continue;
        const parts = pair.trim().match(/^([1-9][0-9]*)\s*=\s*([0-9]+)$/);
        if (!parts || parts[1] in map || !Number.isSafeInteger(Number(parts[2]))) {
          throw new Error('限购请按“商品编号=数量”填写，同一商品只填一次。');
        }
        map[parts[1]] = Number(parts[2]);
      }
      return map;
    };
    function readSlot() {
      const times = [start, end, grace].map(x => Date.parse(x.value + '+08:00') / 1000);
      if (!times.every(Number.isSafeInteger) || times[1] <= times[0] || times[2] < times[1]) {
        throw new Error('请检查三个时间。结束要晚于开始，兑换截止不能早于结束。');
      }
      const modes = checked();
      if (!modes.length) throw new Error('请至少勾选一项可用的子活动。');
      return { festival_id: Number(current), modes, start_ts: times[0], end_ts: times[1], exchange_until: times[2],
        npc_batch: Number(npc.value) || null, dynamic_limits: quota(perPlayer), server_limits: quota(shared) };
    }

    const queueSlot = el('button', { type: 'button', text: '加入轮播', class: 'btn', onclick: () => {
      try {
        const slot = readSlot();
        rotation.push(slot);
        start.value = festivalDate(slot.exchange_until);
        showEntry(current);
        renderQueue();
      } catch (e) { onError(e); }
    } });
    function updateButtons() {
      edit.disabled = !canEdit || (!rotation.length && !checked().length);
      queueSlot.disabled = !canEdit || !checked().length;
      goods.disabled = !selectedShops().length;
      edit.textContent = '发布计划' + (rotation.length ? '（' + (rotation.length + Number(!!checked().length)) + ' 个时段）' : '');
    }
    function renderQueue() {
      clearAndAppend(timeline, rotation.map((slot, idx) =>
        el('div', { class: 'fest-run' }, el('strong', { text: title(slot.festival_id) }),
          el('span', { class: 'meta-text', text: festivalDate(slot.start_ts).replace('T',' ') + ' 至 ' + festivalDate(slot.exchange_until).replace('T',' ') }),
          el('button', { class: 'btn btn-sm', type: 'button', text: '移除', onclick: () => {
            rotation.splice(idx, 1); renderQueue();
          } }))));
      updateButtons();
    }
    search.addEventListener('input', renderList);
    only.addEventListener('change', renderList);
    options.addEventListener('change', updateButtons);
    end.addEventListener('change', () => { if (!grace.value || grace.value < end.value) grace.value = end.value; });
    name.addEventListener('change', () => {
      const key = name.value.trim();
      const known = Object.hasOwn(data.instances, key) && data.instances[key];
      rev.value = known ? known.revision + 1 : 1;
    });
    form.addEventListener('submit', async ev => {
      ev.preventDefault();
      message.hidden = true;
      try {
        const instance = name.value.trim();
        const slots = checked().length ? [...rotation, readSlot()] : rotation;
        const fresh = batch.value === 'new';
        if (fresh && !window.confirm('新建批次后，玩家将能重新领奖和购买限购物品。确认发布？')) return;
        edit.disabled = true;
        await post({ action: 'publish', instance, rotation: slots, revision: Number(rev.value), new_batch: fresh });
      } catch (e) {
        message.textContent = e.message;
        message.hidden = false;
        updateButtons();
      }
    });
    const browser = el('section', { class: 'panel fest-browser' }, search,
      el('label', { class: 'toggle-chip' }, only, '只看可选入口'), list);
    form.append(selected, options);
    if (canEdit) {
      form.append(el('div', { class: 'form-grid fest-times' },
        field('开始', start), field('结束', end), field('兑换截止', grace)),
        el('div', { class: 'form-grid' }, field('实例名', name), field('修订号', rev),
          field('领奖与限购', batch), field('大世界 NPC', npc)),
        el('details', {}, el('summary', { text: '设置商品限购' }),
          el('div', { class: 'fest-quota' }, goods, el('small', { text: '填写“商品编号=数量”，多个用逗号分隔。' })),
          el('div', { class: 'form-grid' }, field('个人限购', perPlayer), field('全服限购', shared))),
        timeline, message, el('div', { class: 'fest-actions' }, queueSlot, edit));
    } else {
      form.append(el('p', { class: 'banner', text: '当前仅可查看归档。发布计划需要连接启用台服实表的本机开发服。' }));
    }
    renderList();
    showEntry(current);
    clearAndAppend(root, head, Object.keys(data.instances).length && series || null,
      el('div', { class: 'fest-workspace' }, browser, form),
      el('p', { class: 'meta-text', text: '旧节日的界面显示需要独立测试副本的时间适配。实际购买和领奖以服务端校验为准。' }));
  }

  async function loadDb() {
    const qs = state.dbKey ? `?db=${encodeURIComponent(state.dbKey)}` : '';
    const res = await api(`/api/db${qs}`);
    state.dbData = res.data;
    state.dbKey = res.data.selected_key || '';
    renderDb();
  }

  function renderDb() {
    const root = document.getElementById('view-db');
    const data = state.dbData;
    if (!data) return;

    const dbSel = el('select', {
      class: 'select',
      onchange: () => {
        state.dbKey = dbSel.value;
        loadDb().catch((e) => toast(e.message, 'err'));
      },
    },
    ...(state.live ? [el('option', { value: 'active', selected: state.dbKey === 'active', text: '当前运行库 (active)' })] : []),
    ...(data.databases || []).map((d) =>
      el('option', { value: d.key, selected: state.dbKey === d.key, text: `${d.label} (${fmtBytes(d.size_bytes)})` })
    ));

    const head = el('div', { class: 'view-head' },
      el('div', {},
        el('h1', { text: '存档浏览器' }),
        el('p', { text: 'SQLite 以 mode=ro 只读打开，避免绕过内存事务直接修改存档。' })
      ),
      dbSel
    );

    const ov = data.overview || {};
    if (!ov.exists) {
      clearAndAppend(root, head, el('div', { class: 'empty-state', text: ov.reason || '当前没有可读取的数据库文件。' }));
      return;
    }

    const summary = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' },
        el('h2', { text: '库结构摘要' }),
        el('span', { class: 'mono meta-text wrap-break', text: ov.path })
      ),
      el('div', { class: 'chips' },
        el('span', { class: 'pill pill-jade', text: `Schema 版本: ${(ov.schema_versions || []).join(', ') || '-'}` }),
        el('span', { class: 'pill pill-neutral', text: `文件大小 ${fmtBytes(ov.size_bytes)}` }),
        ...Object.entries(ov.tables || {}).map(([t, c]) => el('span', { class: 'pill pill-neutral', text: `${t}: ${c}` }))
      )
    );

    const avatarsPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' },
        el('h2', { text: `角色存档 (${data.avatars.length})` }),
        el('span', { class: 'meta-text', text: '点击任意行查看 checkpoint 只读摘要' })
      ),
      data.avatars.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
            el('thead', {}, el('tr', {}, el('th', { text: '昵称' }), el('th', { text: '账号' }), el('th', { text: '等级' }), el('th', { text: '门派 / 体型' }), el('th', { text: '场景与坐标' }), el('th', { text: 'Sync 版本' }), el('th', { text: '最后登录' }))),
            el('tbody', {}, ...data.avatars.map((a) => el('tr', {
              class: 'clickable',
              onclick: async () => {
                try {
                  const qs = state.dbKey ? `&db=${encodeURIComponent(state.dbKey)}` : '';
                  const res = await api(`/api/db/avatar?id=${encodeURIComponent(a.id_hex)}${qs}`);
                  const d = res.data;
                  openDrawer(
                    d.nickname,
                    `ID ${d.id_hex} · ${d.local_uid || '-'}`,
                    [
                      el('div', { class: 'kv-grid' },
                        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '门派 / 体型编码' }), el('div', { class: 'kv-v', text: `${d.school_name || d.school} / ${d.body_type}` })),
                        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '等级' }), el('div', { class: 'kv-v', text: d.level })),
                        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '场景' }), el('div', { class: 'kv-v', text: `${d.spaceno} ${d.scene_name || ''}` })),
                        el('div', { class: 'kv' }, el('div', { class: 'kv-k', text: '坐标' }), el('div', { class: 'kv-v mono', text: fmtPos(d.position) }))
                      ),
                      el('h3', { text: 'Checkpoint 状态（只读摘要）' }),
                      el('pre', { class: 'json-box', text: JSON.stringify(d.checkpoint || { note: '无 sync_state 记录' }, null, 2) }),
                      el('h3', { text: '最近事务回执 (sync_results)' }),
                      el('pre', { class: 'json-box', text: JSON.stringify(d.recent_results || [], null, 2) }),
                    ]
                  );
                } catch (e) { toast(e.message, 'err'); }
              },
            },
            el('td', {}, el('strong', { text: a.nickname }), a.removed ? el('span', { class: 'pill pill-crimson ml-6', text: '已删' }) : null),
            el('td', { class: 'mono', text: a.local_uid || '-' }),
            el('td', { text: `Lv.${a.level}` }),
            el('td', { text: `${a.school_name || a.school} / ${a.body_type}` }),
            el('td', { class: 'mono', text: `${a.spaceno} ${a.scene_name || ''} (${fmtPos(a.position)})` }),
            el('td', { class: 'mono', text: a.sync_revision !== null ? `r${a.sync_revision} (v${a.sync_schema_version})` : '-' }),
            el('td', { class: 'mono', text: fmtTime(a.last_login_at) })
            )))
          ))
        : el('div', { class: 'empty-state', text: '该库尚无角色存档。' })
    );

    const accountsPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' }, el('h2', { text: `本地测试账号 (${data.accounts.length})` })),
      data.accounts.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
            el('thead', {}, el('tr', {}, el('th', { text: 'local_uid' }), el('th', { text: '角色数' }), el('th', { text: '状态' }), el('th', { text: '最近登录' }), el('th', { text: 'account_id' }))),
            el('tbody', {}, ...data.accounts.map((acc) => el('tr', {},
              el('td', { class: 'mono', text: acc.local_uid }),
              el('td', { text: acc.avatar_count }),
              el('td', { text: acc.status === 1 ? '正常' : String(acc.status) }),
              el('td', { class: 'mono', text: fmtTime(acc.last_login_at) }),
              el('td', { class: 'mono', text: acc.id_hex })
            )))
          ))
        : el('div', { class: 'empty-state', text: '无账号记录。' })
    );

    clearAndAppend(root, head, summary, avatarsPanel, accountsPanel);
  }

  async function loadCatalog() {
    if (!state.categories.length) {
      const cres = await api('/api/catalog/categories');
      state.categories = cres.data.categories || [];
    }
    const res = await api(`/api/catalog/search?category=${encodeURIComponent(state.catId)}&q=${encodeURIComponent(state.catQuery)}&offset=${state.catOffset}&limit=30`);
    state.catData = res.data;
    renderCatalog();
  }

  function renderCatalog() {
    const root = document.getElementById('view-catalog');
    const head = el('div', { class: 'view-head' },
      el('div', {},
        el('h1', { text: '台服 63.1.1.79 查表器' }),
        el('p', { text: '直接读取已校验的离线台服实表与全量 RPC 反查目录，按中文名或编号精确/模糊检索。' })
      )
    );

    const chips = el('div', { class: 'chips' }, ...state.categories.map((c) =>
      el('button', {
        type: 'button',
        class: `chip${state.catId === c.id ? ' active' : ''}`,
        onclick: () => {
          state.catId = c.id;
          state.catOffset = 0;
          loadCatalog().catch((e) => toast(e.message, 'err'));
        },
      },
      el('span', { text: c.label }),
      el('span', { class: 'chip-count', text: c.count })
      )
    ));

    const qInput = el('input', {
      id: 'catalogSearchInput',
      type: 'search',
      class: 'input grow',
      value: state.catQuery,
      placeholder: '输入编号或中文关键词（按 / 聚焦，Enter 检索）',
    });
    const goBtn = el('button', {
      type: 'button', class: 'btn btn-primary', text: '检索',
      onclick: () => {
        state.catQuery = qInput.value.trim();
        state.catOffset = 0;
        loadCatalog().catch((e) => toast(e.message, 'err'));
      },
    });
    qInput.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') goBtn.click(); });

    const cd = state.catData;
    const panel = el('div', { class: 'panel' },
      el('div', { class: 'form-row mb-12' }, qInput, goBtn,
        cd ? el('span', { class: 'meta-text', text: `共匹配 ${cd.total} 条` }) : null
      ),
      cd && cd.items.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'grid' },
            el('thead', {}, el('tr', {}, el('th', { text: '主键' }), el('th', { text: '名称' }), el('th', { text: '摘要' }), el('th', { text: '元数据' }))),
            el('tbody', {}, ...cd.items.map((it) => el('tr', {
              class: 'clickable',
              onclick: () => openCatalogDetail(state.catId, it.key),
            },
            el('td', { class: 'mono', text: it.key }),
            el('td', {}, el('strong', { text: it.name || '-' })),
            el('td', { class: 'truncate', title: it.subtitle, text: it.subtitle || '-' }),
            el('td', { class: 'mono meta-text', text: it.meta || '-' })
            )))
          ))
        : el('div', { class: 'empty-state', text: '没有匹配的记录。' }),
      cd ? buildPager(cd.total, state.catOffset, 30, (off) => {
        state.catOffset = off;
        loadCatalog().catch((e) => toast(e.message, 'err'));
      }) : null
    );

    clearAndAppend(root, head, chips, panel);
  }

  async function openCatalogDetail(category, key) {
    try {
      const res = await api(`/api/catalog/detail?category=${encodeURIComponent(category)}&key=${encodeURIComponent(key)}`);
      const d = res.data;
      const extras = [];
      const nodes = [];
      const guid = state.selectedGuid;
      const addItemButton = (no, label) => {
        const num = Number(no);
        if (!Number.isInteger(num) || num <= 0) return;
        extras.push(el('button', {
          type: 'button', class: 'btn btn-sm btn-primary', text: label,
          onclick: async () => {
            try {
              await postAction({ action: 'add', guid, item_no: num, qty: 1 }, `已发放 #${num}`);
            } catch (e) { toast(e.message, 'err'); }
          },
        }));
      };
      if (state.live && guid) {
        if (category === 'ride_data') {
          const unlocks = d.links?.mount_unlocks?.items || [];
          const seen = new Set();
          for (const it of unlocks) {
            if (!Number.isInteger(it.no) || seen.has(it.no)) continue;
            seen.add(it.no);
            addItemButton(it.no, `发放解锁道具 #${it.no}${it.name ? ' ' + it.name : ''} 给 GUID ${guid}`);
          }
          if (!seen.size && Number.isInteger(d.data?.stuff_no)) {
            addItemButton(d.data.stuff_no, `发放解锁道具 #${d.data.stuff_no} 给 GUID ${guid}`);
          }
        } else if (category === 'equip_views') {
          for (const no of (d.links?.outfit_info?.verified_items || [])) {
            addItemButton(no, `发放物品 #${no} 给 GUID ${guid}`);
          }
        } else if (category === 'equips') {
          extras.push(el('button', {
            type: 'button', class: 'btn btn-sm btn-primary', text: `发装备给 GUID ${guid}`,
            onclick: async () => {
              try {
                await postAction({ action: 'equip', guid, equip_no: Number(key) }, `已发放装备 #${key}`);
              } catch (e) { toast(e.message, 'err'); }
            },
          }));
        } else if (category === 'equip_view_suits') {
          const suitId = Number(key);
          if (Number.isInteger(suitId) && suitId > 0) {
            extras.push(el('button', {
              type: 'button', class: 'btn btn-sm btn-primary',
              text: `按 GUID ${guid} 门派/体型一键发整套`,
              onclick: async () => {
                try {
                  const r = await postAction({ action: 'outfit_grant_suit', guid, suit_id: suitId }, '整套发放已执行');
                  toast(`已发放 ${(r.granted || []).length} 件，跳过 ${(r.skipped || []).length} 件`);
                } catch (e) { toast(e.message, 'err'); }
              },
            }));
          }
        }
      }
      if (state.live && guid && ['stuff_items', 'task_stuffs'].includes(category)) {
        const no = Number(key);
        if (Number.isInteger(no) && no > 0) {
          const qtyInput = el('input', { type: 'number', min: 1, max: 99999, value: 1, class: 'input w-qty' });
          const quickBtns = [1, 10, 50].map((n) => el('button', {
            type: 'button', class: 'btn btn-sm', text: `+${n}`,
            onclick: () => { qtyInput.value = String(n); syncQuick(); qtyInput.focus(); },
          }));
          const syncQuick = () => {
            const cur = Number(qtyInput.value);
            quickBtns.forEach((b) => b.classList.toggle('btn-primary', b.textContent === `+${cur}`));
          };
          qtyInput.addEventListener('input', syncQuick);
          syncQuick();
          nodes.push(el('div', { class: 'action-box' },
            el('h3', { text: `快捷发放 #${no} 给 GUID ${guid}` }),
            el('div', { class: 'form-row' }, qtyInput, ...quickBtns,
              el('button', {
                type: 'button', class: 'btn btn-primary', text: '发放',
                onclick: async () => {
                  const qty = Number(qtyInput.value);
                  if (!Number.isInteger(qty) || qty < 1 || qty > 99999) {
                    toast('数量需为 1–99999 的整数', 'err');
                    return;
                  }
                  try {
                    await postAction({ action: 'add', guid, item_no: no, qty }, `已发放 #${no} × ${qty}`);
                  } catch (e) { toast(e.message, 'err'); }
                },
              })
            ),
            el('div', { class: 'meta-text', text: '普通物品 / 宝石 / 任务物品会自动进入对应背包；+1 / +10 / +50 为快捷数量按钮。' })
          ));
        }
      }
      if (category === 'ride_data' && d.links?.mount_unlocks) {
        const mu = d.links.mount_unlocks;
        nodes.push(el('div', { class: 'action-box' },
          el('h3', { text: '坐骑解锁道具（mount_stuffs 实表反查）' }),
          (mu.items || []).length
            ? el('div', { class: 'chips' }, ...mu.items.map((it) =>
                el('span', { class: 'chip', text: `#${it.no} ${it.name || '(未知名称)'}${it.source ? ' · ' + it.source : ''}` })))
            : el('span', { class: 'meta-text', text: 'mount_stuffs 未找到该坐骑的解锁道具记录。' })
        ));
      }
      if (category === 'equip_view_suits') {
        nodes.push(el('div', { class: 'meta-text', text: state.live && guid
          ? `整套发放会按 GUID ${guid} 当前角色门派/体型筛选适配单件，再逐件调用 @add。`
          : '选中在线玩家后可一键发整套。' }));
      }
      if (d.links && Object.keys(d.links).length) {
        nodes.push(el('h3', { text: '关联解析（只读）' }));
        nodes.push(el('pre', { class: 'json-box', text: JSON.stringify(d.links, null, 2) }));
      }
      nodes.push(el('h3', { text: '原始表记录' }));
      nodes.push(el('pre', { class: 'json-box', text: JSON.stringify(d.data, null, 2) }));
      openDrawer(`${category} · ${d.key}`, `来源: ${d.source}`, nodes, extras);
    } catch (e) { toast(e.message, 'err'); }
  }

  async function loadConsole() {
    const res = await api('/api/audit?limit=100');
    state.auditItems = res.data.items || [];
    renderConsole(res.data.path);
  }

  function filterAuditItems(items) {
    const q = state.auditQuery.trim().toLowerCase();
    const action = state.auditAction;
    const tokens = q ? q.split(/\s+/) : [];
    return items.filter((a) => {
      if (action && a.action !== action) return false;
      if (!tokens.length) return true;
      const hay = [
        a.action, a.summary, a.error || '', a.source || '', a.batch_id || '', a.char_id_hex || '',
        a.target_guid === null || a.target_guid === undefined ? '' : a.target_guid,
      ].join(' ').toLowerCase();
      return tokens.every((t) => hay.includes(t));
    });
  }

  function renderConsole(auditPath) {
    const root = document.getElementById('view-console');
    const head = el('div', { class: 'view-head' },
      el('div', {},
        el('h1', { text: '命令台与审计' }),
        el('p', { text: '命令由实验服控制台执行，操作记录保存在 gm_audit.jsonl。网页不支持 @quit。' })
      )
    );

    const cmdInput = el('input', {
      type: 'text',
      class: 'input grow mono',
      placeholder: '输入受控命令，如 @status / @gaps / @lookup stuff_items 313001',
    });
    const guidInput = el('input', {
      type: 'number',
      class: 'input w-guid',
      placeholder: 'GUID (可选)',
      value: state.selectedGuid ?? '',
    });
    const runBtn = el('button', {
      type: 'button',
      class: 'btn btn-primary',
      disabled: !state.live,
      text: '执行命令',
      onclick: async () => {
        const line = cmdInput.value.trim();
        if (!line) return;
        try {
          const guid = guidInput.value.trim() || null;
          const player = state.players.find((p) => String(p.guid) === guid);
          const res = await api('/api/command', {
            method: 'POST',
            body: JSON.stringify({ line, guid, char_id_hex: player?.char_id_hex }),
          });
          state.lastCmdResult = res;
          if (!res.audit_warning) toast(res.guid ? `命令已对角色 ${res.guid} 执行` : '命令已执行', 'ok');
          await loadConsole();
        } catch (e) { toast(e.message, 'err'); }
      },
    });
    cmdInput.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && !runBtn.disabled) runBtn.click(); });

    const quick = [
      '@status', '@dump', '@chapter', '@gaps',
      '@outfit 43', '@lookup stuff_items 313001', '@reload tables', '@reload training',
    ];
    const cmdPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' }, el('h2', { text: '受控命令执行' })),
      !state.live ? el('div', { class: 'banner mb-10', text: '离线模式无法执行服务端命令，仅可查看历史审计（如有）。' }) : null,
      el('div', { class: 'form-row' }, cmdInput, guidInput, runBtn),
      el('div', { class: 'chips mt-10' }, ...quick.map((cmd) =>
        el('button', { type: 'button', class: 'chip mono', text: cmd, onclick: () => { cmdInput.value = cmd; cmdInput.focus(); } })
      )),
      state.lastCmdResult
        ? el('div', { class: 'mt-12' },
            el('div', { class: 'meta-text', text: '最近返回结果' }),
            el('pre', { class: 'json-box mt-6', text: JSON.stringify(state.lastCmdResult, null, 2) })
          )
        : null
    );

    const actionsPresent = [...new Set(state.auditItems.map((a) => a.action))];
    if (state.auditAction && !actionsPresent.includes(state.auditAction)) state.auditAction = '';
    const queryInput = el('input', {
      type: 'search', class: 'input grow', value: state.auditQuery,
      placeholder: '按关键词即时过滤（动作名 / 摘要 / GUID / 错误）',
    });
    const actionSel = el('select', { class: 'select' },
      el('option', { value: '', text: '全部动作' }),
      ...actionsPresent.map((a) => el('option', { value: a, selected: state.auditAction === a, text: a }))
    );
    const countEl = el('span', { class: 'meta-text' });
    const auditHost = el('div');
    const applyAuditFilter = () => {
      state.auditQuery = queryInput.value;
      state.auditAction = actionSel.value;
      const filtered = filterAuditItems(state.auditItems);
      countEl.textContent = `显示 ${filtered.length} / 共 ${state.auditItems.length} 条`;
      if (filtered.length) clearAndAppend(auditHost, renderAuditTable(filtered));
      else if (state.auditItems.length) {
        clearAndAppend(auditHost, el('div', { class: 'empty-state', text: '没有匹配当前过滤条件的审计记录。' }));
      } else {
        clearAndAppend(auditHost, renderAuditTable([]));
      }
    };
    queryInput.addEventListener('input', applyAuditFilter);
    actionSel.addEventListener('change', applyAuditFilter);
    applyAuditFilter();

    const auditPanel = el('div', { class: 'panel' },
      el('div', { class: 'panel-head' },
        el('h2', { text: `操作审计 (${state.auditItems.length})` }),
        auditPath ? el('span', { class: 'mono meta-text', text: auditPath }) : null
      ),
      el('div', { class: 'form-row mb-12' }, queryInput, actionSel, countEl),
      auditHost
    );

    clearAndAppend(root, head, cmdPanel, auditPanel);
  }

  function buildPager(total, offset, limit, onChange) {
    const start = total ? offset + 1 : 0;
    const end = Math.min(total, offset + limit);
    return el('div', { class: 'pager' },
      el('span', { text: `显示 ${start}–${end} / 共 ${total} 条` }),
      el('div', { class: 'gap-6' },
        el('button', { type: 'button', class: 'btn btn-sm', disabled: offset <= 0, text: '上一页', onclick: () => onChange(Math.max(0, offset - limit)) }),
        el('button', { type: 'button', class: 'btn btn-sm', disabled: offset + limit >= total, text: '下一页', onclick: () => onChange(offset + limit) })
      )
    );
  }

  async function refreshCurrentView() {
    await loadOverview();
    if (state.view === 'players') await loadPlayers();
    else if (state.view === 'scenes') await loadScenes();
    else if (state.view === 'festivals') await loadFestivals();
    else if (state.view === 'db') await loadDb();
    else if (state.view === 'catalog') await loadCatalog();
    else if (state.view === 'console') await loadConsole();
  }

  function syncAutoRefresh(enabled) {
    if (state.autoTimer) { clearInterval(state.autoTimer); state.autoTimer = null; }
    if (enabled && state.live) {
      state.autoTimer = setInterval(() => {
        if (document.hidden) return;
        loadOverview().catch(() => {});
        if (state.view === 'players' && !document.activeElement.closest('#view-players')) loadPlayers().catch(() => {});
        else if (state.view === 'scenes' && state.sceneSubtab === 'live') loadScenes().catch(() => {});
      }, 3000);
    }
  }

  async function boot() {
    document.querySelectorAll('.nav-item').forEach((btn) => {
      btn.addEventListener('click', () => setView(btn.dataset.view));
    });
    document.getElementById('refreshBtn').addEventListener('click', () => {
      refreshCurrentView().then(() => toast('已刷新', 'ok')).catch((e) => toast(e.message, 'err'));
    });
    document.getElementById('autoRefreshToggle').addEventListener('change', (ev) => {
      syncAutoRefresh(ev.target.checked);
    });
    document.getElementById('drawerCloseBtn').addEventListener('click', closeDrawer);
    document.getElementById('drawerBackdrop').addEventListener('click', closeDrawer);
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') closeDrawer();
      if (ev.key === '/' && state.view === 'catalog' && document.activeElement.tagName !== 'INPUT') {
        const inp = document.getElementById('catalogSearchInput');
        if (inp) { ev.preventDefault(); inp.focus(); }
      }
    });
    document.getElementById('authForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const errBox = document.getElementById('authError');
      errBox.hidden = true;
      try {
        const token = document.getElementById('authTokenInput').value.trim();
        await api('/api/login', { method: 'POST', body: JSON.stringify({ token }) });
        await initSession();
      } catch (e) {
        errBox.textContent = e.message;
        errBox.hidden = false;
      }
    });
    await initSession();
  }

  async function initSession() {
    try {
      const res = await api('/api/session');
      state.csrf = res.csrf;
      state.csrfHeader = res.csrf_header || 'x-gm-csrf';
      state.live = Boolean(res.live);
      state.mode = res.mode;
      showShell();
      await loadOverview();
      // Preload player list so sidebar count stays accurate.
      if (state.live) {
        loadPlayers().catch(() => {});
      }
    } catch {
      showAuthGate();
    }
  }

  boot();
})();
