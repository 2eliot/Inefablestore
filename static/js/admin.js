// Fechas de la BD: vienen en UTC (a veces sin zona). Se muestran siempre en hora de Venezuela.
function fechaVE(s, soloFecha) {
  if (!s) return '';
  const t = String(s);
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(t) ? t : t.replace(' ', 'T') + 'Z');
  if (isNaN(d)) return t;
  const o = soloFecha ? { day: '2-digit', month: '2-digit', year: '2-digit' } : {};
  try { return d.toLocaleString('es-VE', { timeZone: 'America/Caracas', ...o }); } catch (_) { return d.toLocaleString(); }
}
document.addEventListener('DOMContentLoaded', () => {
  console.log('admin.js loaded v32');
  const tabs = document.querySelectorAll('#adminTabs .tab');
  const panels = document.querySelectorAll('.tab-panel');
  // Elements used across handlers (declare early)
  const btnUpload = document.getElementById('btn-upload');
  const btnRefresh = document.getElementById('btn-refresh');
  const fileInput = document.getElementById('file-input');
  const gallery = document.getElementById('gallery');
  const tpl = document.getElementById('image-card-tpl');
  let lastOpenAt = 0;
  let lastFilesSig = '';
  let isUploading = false;
  let processingChange = false;
  // Client-side index to resolve IDs when dataset is missing
  const imgIndex = {
    byPath: new Map(), // '/static/uploads/..' => id
    byTitle: new Map(), // title => id
  };
  // Config elements
  const inputSiteName = document.getElementById('site-name');
  const btnSaveSiteName = document.getElementById('btn-save-site-name');
  const inputLogo = document.getElementById('logo-path');
  const btnSaveLogo = document.getElementById('btn-save-logo');
  // Mid banner config
  const inputMidBanner = document.getElementById('mid-banner-path');
  const btnSaveMidBanner = document.getElementById('btn-save-mid-banner');
  // Thanks image config
  const inputThanksImage = document.getElementById('thanks-image-path');
  const btnSaveThanksImage = document.getElementById('btn-save-thanks-image');
  // Hero config
  const hero1 = document.getElementById('hero-1');
  const hero2 = document.getElementById('hero-2');
  const hero3 = document.getElementById('hero-3');
  const hero4 = document.getElementById('hero-4');
  const btnSaveHero = document.getElementById('btn-save-hero');
  const bannerTextInput = (n, field) => document.getElementById('banner-' + n + '-' + field);
  // Rate config
  const inputRate = document.getElementById('rate-bsd');
  const btnSaveRate = document.getElementById('btn-save-rate');
  // Force-hide mail verification and session sections (fallback)
  function hideMailAndSessionSections() {
    const ids = [
      'mail-user','mail-to','mail-subject','mail-body','btn-mail-save','btn-mail-test','mail-test-result',
      'sess-email','sess-role'
    ];
    ids.forEach(id => {
      const el = document.getElementById(id);
      if (!el) return;
      const row = el.closest && el.closest('.form-row');
      if (row) { row.style.display = 'none'; }
      else { el.style.display = 'none'; }
    });
    // Also hide nearby headings if present
    document.querySelectorAll('h3').forEach(h3 => {
      const txt = (h3.textContent || '').toLowerCase();
      if (txt.includes('correo: verificación') || txt.includes('correo: verificacion') || txt.includes('sesión actual') || txt.includes('sesion actual')) {
        h3.style.display = 'none';
      }
    });
  }

  // Save Thanks image
  if (btnSaveThanksImage) {
    btnSaveThanksImage.addEventListener('click', async () => {
      try {
        btnSaveThanksImage.disabled = true;
        await saveThanksImage();
        toast && toast('Imagen de gracias guardada');
      } catch (e) {
        toast && toast(e.message || 'No se pudo guardar');
      } finally {
        btnSaveThanksImage.disabled = false;
      }
    });
  }

  // =====================
  // Blocked Customers (Player IDs)
  // =====================
  // Elements for Blocked Customers tab (declare before use)
  const btnBlockedRefresh = document.getElementById('btn-blocked-refresh');
  const blockedList = document.getElementById('blocked-list');
  const blockedForm = document.getElementById('blocked-form');
  const blockedCustomerId = document.getElementById('blocked-customer-id');
  const blockedReason = document.getElementById('blocked-reason');
  const blockedActive = document.getElementById('blocked-active');
  const btnBlockedAdd = document.getElementById('btn-blocked-add');
  const btnMinigamesRefresh = document.getElementById('btn-minigames-refresh');
  const btnMinigamesSave = document.getElementById('btn-minigames-save');
  const minigamesSummary = document.getElementById('minigames-summary');
  const minigamesConfigList = document.getElementById('minigames-config-list');
  const minigamesWinnersList = document.getElementById('minigames-winners-list');
  let minigamesConfigCache = [];
  async function fetchBlocked() {
    if (!blockedList) return;
    blockedList.innerHTML = '<div class="empty-state"><p>Cargando...</p></div>';
    try {
      const res = await fetch('/admin/blocked-customers');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar');
      renderBlocked(data.blocked || []);
    } catch (e) {
      blockedList.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
    }
  }

  function renderBlocked(items) {
    if (!blockedList) return;
    blockedList.innerHTML = '';
    if (!items || items.length === 0) {
      blockedList.innerHTML = '<div class="empty-state"><h3>Sin IDs bloqueados</h3><p>Agrega IDs de jugadores que desees bloquear.</p></div>';
      return;
    }
    items.forEach(r => {
      const card = document.createElement('div');
      card.className = 'order-card';
      const when = r.created_at ? fechaVE(r.created_at) : '';
      card.innerHTML = `
        <div class="order-head">
          <div>
            <div class="order-id">#${r.id} · ${r.customer_id}</div>
            <div class="order-meta">
              <span>${r.reason ? r.reason : ''}</span>
              <span class="badge ${r.active ? 'approved' : 'rejected'}">${r.active ? 'ACTIVO' : 'INACTIVO'}</span>
            </div>
          </div>
          <div class="box-right">
            <div class="metric usd"><span>${when}</span></div>
          </div>
        </div>
        <div class="order-actions">
          <button class="btn btn-blocked-toggle" data-id="${r.id}" data-active="${r.active ? '1' : '0'}">${r.active ? 'Desactivar' : 'Activar'}</button>
          <button class="btn btn-blocked-del" data-id="${r.id}">Eliminar</button>
        </div>
      `;
      blockedList.appendChild(card);
    });
  }

  async function addOrUpdateBlocked() {
    const payload = {
      customer_id: blockedCustomerId ? (blockedCustomerId.value || '').trim() : '',
      reason: blockedReason ? (blockedReason.value || '').trim() : '',
      active: blockedActive ? !!blockedActive.checked : true,
    };
    if (!payload.customer_id) { toast && toast('Ingrese un ID de jugador'); return; }
    const res = await fetch('/admin/blocked-customers', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar');
    // Clear only reason checkbox keep id for series
    if (blockedReason) blockedReason.value = '';
    await fetchBlocked();
  }

  if (btnBlockedAdd) {
    btnBlockedAdd.addEventListener('click', async () => {
      try {
        btnBlockedAdd.disabled = true;
        await addOrUpdateBlocked();
        toast && toast('Guardado');
      } catch (e) {
        toast && toast(e.message || 'Error');
      } finally {
        btnBlockedAdd.disabled = false;
      }
    });
  }

  if (btnBlockedRefresh) {
    btnBlockedRefresh.addEventListener('click', fetchBlocked);
  }

  if (blockedList) {
    blockedList.addEventListener('click', async (e) => {
      const del = e.target.closest('.btn-blocked-del');
      const tog = e.target.closest('.btn-blocked-toggle');
      if (del) {
        const id = del.getAttribute('data-id');
        if (!id) return;
        try {
          del.disabled = true;
          const res = await fetch(`/admin/blocked-customers/${id}`, { method: 'DELETE' });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo eliminar');
          await fetchBlocked();
        } catch (err) {
          toast && toast(err.message || 'Error');
        } finally {
          del.disabled = false;
        }
      }
      if (tog) {
        const id = tog.getAttribute('data-id');
        const cur = tog.getAttribute('data-active') === '1';
        try {
          tog.disabled = true;
          const res = await fetch(`/admin/blocked-customers/${id}`, {
            method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ active: !cur })
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo actualizar');
          await fetchBlocked();
        } catch (err) {
          toast && toast(err.message || 'Error');
        } finally {
          tog.disabled = false;
        }
      }
    });
  }

  async function fetchMinigamesConfig() {
    if (!minigamesConfigList) return;
    minigamesConfigList.innerHTML = '<div class="empty-state"><p>Cargando configuracion...</p></div>';
    if (minigamesSummary) minigamesSummary.innerHTML = '<span class="ty-pill">Cargando...</span>';
    try {
      const res = await fetch('/admin/minigames/config');
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar minijuegos');
      minigamesConfigCache = Array.isArray(data.games) ? data.games : [];
      renderMinigamesSummary(data);
      renderMinigamesConfig(minigamesConfigCache, data.thresholds || []);
    } catch (error) {
      minigamesConfigList.innerHTML = `<div class="empty-state"><p>${error.message || 'No se pudo cargar minijuegos'}</p></div>`;
      if (minigamesSummary) minigamesSummary.innerHTML = `<span class="ty-pill">${error.message || 'Sin datos'}</span>`;
      throw error;
    }
  }

  function renderMinigamesSummary(data) {
    if (!minigamesSummary) return;
    const globalOrders = Number(data.global_order_count || 0);
    const cycleProgress = Number(data.cycle_progress || 0);
    const nextStops = Array.isArray(data.thresholds) ? data.thresholds.map(t => `T${t.tier}: ${t.orders}`).join(' · ') : '60 · 120 · 300';
    minigamesSummary.innerHTML = `
      <span class="ty-pill">Órdenes elegibles acumuladas: <strong>${globalOrders}</strong></span>
      <span class="ty-pill">Progreso del ciclo: <strong>${cycleProgress}/${300}</strong></span>
      <span class="ty-pill">Hitos: <strong>${nextStops}</strong></span>
    `;
  }

  function renderMinigamesConfig(games, thresholds) {
    if (!minigamesConfigList) return;
    if (!games || games.length === 0) {
      minigamesConfigList.innerHTML = '<div class="empty-state"><p>No hay juegos automáticos por ID disponibles para configurar.</p></div>';
      return;
    }
    const thresholdMap = new Map((thresholds || []).map(t => [Number(t.tier), Number(t.orders)]));
    minigamesConfigList.innerHTML = games.map(game => {
      const options = Array.isArray(game.prize_options) ? game.prize_options : [];
      const config = game.config || {};
      const buildOptions = (tier) => {
        const selected = Number(config[String(tier)] || config[tier] || 0);
        const rows = ['<option value="">-- Sin premio --</option>'];
        options.forEach(opt => {
          const price = Number(opt.price || 0).toFixed(2);
          rows.push(`<option value="${opt.id}" ${selected === Number(opt.id) ? 'selected' : ''}>${opt.title} · $${price}</option>`);
        });
        return rows.join('');
      };
      return `
        <div class="minigame-config-row" data-store-package-id="${game.store_package_id}">
          <div class="minigame-row-head">
            <div>
              <div class="minigame-row-title">${game.store_package_name}</div>
              <div class="minigame-row-meta">Premios automáticos disponibles: ${options.length}</div>
            </div>
          </div>
          <div class="minigame-tier-grid">
            <div class="minigame-tier-cell">
              <label for="mg-tier-1-${game.store_package_id}">Primer premio · ${thresholdMap.get(1) || 60} órdenes</label>
              <select id="mg-tier-1-${game.store_package_id}" data-tier="1">${buildOptions(1)}</select>
            </div>
            <div class="minigame-tier-cell">
              <label for="mg-tier-2-${game.store_package_id}">Segundo premio · ${thresholdMap.get(2) || 120} órdenes</label>
              <select id="mg-tier-2-${game.store_package_id}" data-tier="2">${buildOptions(2)}</select>
            </div>
            <div class="minigame-tier-cell">
              <label for="mg-tier-3-${game.store_package_id}">Tercer premio · ${thresholdMap.get(3) || 300} órdenes</label>
              <select id="mg-tier-3-${game.store_package_id}" data-tier="3">${buildOptions(3)}</select>
            </div>
          </div>
        </div>
      `;
    }).join('');
  }

  async function fetchMinigameWinners() {
    if (!minigamesWinnersList) return;
    minigamesWinnersList.innerHTML = '<div class="empty-state"><p>Cargando ganadores...</p></div>';
    try {
      const res = await fetch('/admin/minigames/winners');
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar ganadores');
      renderMinigameWinners(data.winners || []);
    } catch (error) {
      minigamesWinnersList.innerHTML = `<div class="empty-state"><p>${error.message || 'No se pudo cargar ganadores'}</p></div>`;
      throw error;
    }
  }

  let minigameWinnersAll = [];
  let minigameWinnersPage = 1;
  const MINIGAME_WINNERS_PER_PAGE = 10;

  function renderMinigameWinners(items) {
    minigameWinnersAll = items || [];
    minigameWinnersPage = 1;
    renderMinigameWinnersPage();
  }

  function renderMinigameWinnersPage() {
    if (!minigamesWinnersList) return;
    const pager = document.getElementById('minigames-winners-pager');
    const all = minigameWinnersAll;
    if (!all || all.length === 0) {
      minigamesWinnersList.innerHTML = '<div class="empty-state"><p>Aún no hay ganadores registrados.</p></div>';
      if (pager) pager.innerHTML = '';
      return;
    }
    const totalPages = Math.max(1, Math.ceil(all.length / MINIGAME_WINNERS_PER_PAGE));
    if (minigameWinnersPage > totalPages) minigameWinnersPage = totalPages;
    if (minigameWinnersPage < 1) minigameWinnersPage = 1;
    const start = (minigameWinnersPage - 1) * MINIGAME_WINNERS_PER_PAGE;
    const items = all.slice(start, start + MINIGAME_WINNERS_PER_PAGE);
    if (pager) {
      pager.innerHTML = totalPages > 1
        ? '<div style="display:flex; align-items:center; gap:8px; justify-content:flex-end; flex-wrap:wrap;">' +
          '<button class="btn" type="button" data-wpage="prev"' + (minigameWinnersPage <= 1 ? ' disabled' : '') + '>« Anterior</button>' +
          '<span style="font-size:12px; color:#94a3b8;">Página ' + minigameWinnersPage + ' de ' + totalPages + ' · ' + all.length + ' ganadores</span>' +
          '<button class="btn" type="button" data-wpage="next"' + (minigameWinnersPage >= totalPages ? ' disabled' : '') + '>Siguiente »</button>' +
          '</div>'
        : '';
    }
    minigamesWinnersList.innerHTML = items.map(item => {
      const statusClass = item.reward_status === 'completed' ? 'approved' : item.reward_status === 'processing' ? '' : 'rejected';
      const statusLabel = item.reward_status === 'completed' ? 'PREMIO ENTREGADO' : item.reward_status === 'processing' ? 'PREMIO EN PROCESO' : 'PREMIO CON ERROR';
      const playedAt = item.played_at ? fechaVE(item.played_at) : '';
      const orderInfo = item.customer_zone ? `${item.customer_id} - ${item.customer_zone}` : (item.customer_id || '-');
      return `
        <div class="minigame-winner-row">
          <div class="minigame-row-head">
            <div>
              <div class="minigame-row-title">#${item.order_id} · ${item.store_package_name || 'Juego'}</div>
              <div class="minigame-row-meta">Jugador: ${orderInfo} · Tier ${item.tier} · Consumo: ${item.consumed_orders} órdenes</div>
            </div>
            <span class="badge ${statusClass}">${statusLabel}</span>
          </div>
          <div class="order-meta">
            <span>Premio: <strong>${item.prize_title || '-'}</strong></span>
            <span>Orden global: <strong>${item.global_order_no || 0}</strong></span>
            <span>Jugó: <strong>${playedAt || '-'}</strong></span>
            <span>Referencia: <strong>${item.reward_reference || '-'}</strong></span>
          </div>
          ${item.reward_error ? `<div class="order-meta" style="margin-top:8px;color:#fca5a5;">${item.reward_error}</div>` : ''}
        </div>
      `;
    }).join('');
  }

  // Paginación de los ganadores (10 por página)
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-wpage]');
    if (!btn || btn.disabled) return;
    minigameWinnersPage += (btn.getAttribute('data-wpage') === 'next' ? 1 : -1);
    renderMinigameWinnersPage();
  });

  async function saveMinigamesConfig() {
    if (!minigamesConfigList) return;
    const entries = Array.from(minigamesConfigList.querySelectorAll('.minigame-config-row')).map(row => {
      const storePackageId = Number(row.getAttribute('data-store-package-id') || 0);
      const tiers = {};
      row.querySelectorAll('select[data-tier]').forEach(select => {
        tiers[select.getAttribute('data-tier')] = select.value ? Number(select.value) : 0;
      });
      return { store_package_id: storePackageId, tiers };
    }).filter(entry => entry.store_package_id > 0);
    const res = await fetch('/admin/minigames/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar premios');
    return data;
  }

  async function refreshMinigames() {
    await fetchMinigamesConfig();
    await fetchMinigameWinners();
  }

  if (btnMinigamesRefresh) {
    btnMinigamesRefresh.addEventListener('click', async () => {
      try {
        btnMinigamesRefresh.disabled = true;
        await refreshMinigames();
        toast('Minijuegos actualizados');
      } catch (e) {
        toast(e.message || 'Error cargando minijuegos');
      } finally {
        btnMinigamesRefresh.disabled = false;
      }
    });
  }

  if (btnMinigamesSave) {
    btnMinigamesSave.addEventListener('click', async () => {
      try {
        btnMinigamesSave.disabled = true;
        await saveMinigamesConfig();
        await refreshMinigames();
        toast('Premios del minijuego guardados');
      } catch (e) {
        toast(e.message || 'No se pudo guardar minijuegos');
      } finally {
        btnMinigamesSave.disabled = false;
      }
    });
  }
  
  // ===== Códigos de regalo =====
  // Los códigos son dinero: se generan por lote, se reparten y se canjean una
  // sola vez desde el botón flotante de la tienda.
  const giftSummary = document.getElementById('gift-summary');
  const giftCodesList = document.getElementById('gift-codes-list');
  const giftGameSelect = document.getElementById('gift-game');
  const giftItemSelect = document.getElementById('gift-item');
  const giftBatchFilter = document.getElementById('gift-batch-filter');
  const giftStatusFilter = document.getElementById('gift-status-filter');
  const giftEnabledToggle = document.getElementById('gift-enabled-toggle');
  const btnGiftRefresh = document.getElementById('btn-gift-refresh');
  const btnGiftGenerate = document.getElementById('btn-gift-generate');
  const btnGiftExport = document.getElementById('btn-gift-export');
  const btnGiftBatchDisable = document.getElementById('btn-gift-batch-disable');
  const btnGiftCopy = document.getElementById('btn-gift-copy');
  const btnGiftVerifyAll = document.getElementById('btn-gift-verify-all');
  let giftGamesCache = [];
  let giftStatus = '';

  function giftEsc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  function renderGiftGames(games) {
    if (!giftGameSelect) return;
    const previo = giftGameSelect.value;
    giftGameSelect.innerHTML = '<option value="">Elige el juego...</option>' +
      games.map(g => `<option value="${g.id}">${giftEsc(g.name)}</option>`).join('');
    if (previo && games.some(g => String(g.id) === String(previo))) {
      giftGameSelect.value = previo;
      renderGiftItems(previo);
    }
  }

  function renderGiftItems(gameId) {
    if (!giftItemSelect) return;
    const game = giftGamesCache.find(g => String(g.id) === String(gameId));
    if (!game || !game.items.length) {
      giftItemSelect.innerHTML = '<option value="">Elige primero el juego...</option>';
      giftItemSelect.disabled = true;
      return;
    }
    const previo = giftItemSelect.value;
    giftItemSelect.innerHTML = '<option value="">Elige el monto...</option>' +
      game.items.map(it => `<option value="${it.id}">${giftEsc(it.title)} — $${Number(it.price || 0).toFixed(2)}</option>`).join('');
    giftItemSelect.disabled = false;
    if (previo && game.items.some(it => String(it.id) === String(previo))) giftItemSelect.value = previo;
  }

  function renderGiftSummary(stats) {
    if (!giftSummary) return;
    giftSummary.innerHTML = `
      <span class="ty-pill">🎟️ ${stats.total || 0} generados</span>
      <span class="ty-pill">📤 ${stats.available || 0} sin usar</span>
      <span class="ty-pill">✅ ${stats.used || 0} canjeados</span>
    `;
  }

  function renderGiftBatches(batches) {
    if (!giftBatchFilter) return;
    const previo = giftBatchFilter.value;
    giftBatchFilter.innerHTML = '<option value="">Todos los lotes</option>' +
      batches.map(b => `<option value="${giftEsc(b)}">${giftEsc(b)}</option>`).join('');
    if (previo && batches.includes(previo)) giftBatchFilter.value = previo;
    if (btnGiftBatchDisable) btnGiftBatchDisable.disabled = !giftBatchFilter.value;
    if (btnGiftExport) {
      const lote = giftBatchFilter.value;
      btnGiftExport.href = '/admin/gift-codes/export' + (lote ? `?batch=${encodeURIComponent(lote)}` : '');
    }
  }

  function renderGiftCodes(codes) {
    if (!giftCodesList) return;
    if (!codes.length) {
      giftCodesList.innerHTML = '<div class="empty-state"><p>No hay códigos con ese filtro.</p></div>';
      return;
    }
    giftCodesList.innerHTML = codes.map(c => {
      let estado;
      if (c.is_used) {
        estado = c.delivered
          ? '<span class="badge approved">Canjeado y entregado</span>'
          : '<span class="badge pending">Canjeado, entrega pendiente</span>';
      } else if (!c.active) {
        estado = '<span class="badge">Desactivado</span>';
      } else if (c.expired) {
        estado = '<span class="badge rejected">Vencido</span>';
      } else {
        estado = '<span class="badge approved">Sin usar</span>';
      }

      const meta = [];
      if (c.prize) meta.push(giftEsc(c.prize));
      if (c.batch) meta.push(`lote: ${giftEsc(c.batch)}`);
      if (c.source) meta.push(giftEsc(c.source));
      if (c.expires_at) meta.push(`vence ${giftEsc(c.expires_at)}`);

      let uso = '';
      if (c.is_used) {
        // El nombre del jugador se resuelve aquí, no en el canje: el scraper
        // tarda y no tiene por qué frenar a quien está redimiendo.
        const nick = c.used_nickname
          ? `<span class="gift-nick">👤 ${giftEsc(c.used_nickname)}</span>`
          : `<button class="btn gift-nick-btn" type="button" data-id="${c.id}">Ver nombre del ID</button>`;
        uso = `<div class="gift-code-meta">Canjeado ${giftEsc(c.used_at)} por ID ${giftEsc(c.used_player_id)}` +
              (c.used_zone_id ? ` (zona ${giftEsc(c.used_zone_id)})` : '') +
              (c.order_id ? ` — orden #${c.order_id}` : '') + '</div>' +
              `<div class="gift-code-nick">${nick}</div>`;
      }

      const accion = c.is_used ? '' :
        `<button class="btn gift-toggle-btn" type="button" data-id="${c.id}">${c.active ? 'Desactivar' : 'Reactivar'}</button>`;

      return `
        <div class="gift-code-row ${c.is_used ? 'is-used' : ''} ${c.active ? '' : 'is-disabled'}">
          <div>
            <div class="gift-code-value">${giftEsc(c.code)}</div>
            <div class="gift-code-meta">${meta.join(' · ')}</div>
            ${uso}
          </div>
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            ${estado}
            ${accion}
          </div>
        </div>
      `;
    }).join('');

    giftCodesList.querySelectorAll('.gift-nick-btn').forEach(btn => {
      btn.addEventListener('click', () => verificarNickDeCodigo(btn.dataset.id, btn));
    });

    giftCodesList.querySelectorAll('.gift-toggle-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        try {
          btn.disabled = true;
          const res = await fetch(`/admin/gift-codes/${btn.dataset.id}/toggle`, { method: 'POST' });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cambiar el código');
          await fetchGiftCodes();
          toast(data.active ? 'Código reactivado' : 'Código desactivado');
        } catch (e) {
          toast(e.message || 'No se pudo cambiar el código', 'error');
        } finally {
          btn.disabled = false;
        }
      });
    });
  }

  async function verificarNickDeCodigo(codeId, btn, silencioso) {
    const etiqueta = btn ? btn.textContent : '';
    try {
      if (btn) { btn.disabled = true; btn.textContent = 'Buscando...'; }
      const res = await fetch(`/admin/gift-codes/${codeId}/verify-nick`, { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo verificar el ID');
      if (btn) btn.outerHTML = `<span class="gift-nick">👤 ${giftEsc(data.nick)}</span>`;
      return data.nick || '';
    } catch (e) {
      if (btn) {
        btn.disabled = false;
        btn.textContent = etiqueta || 'Ver nombre del ID';
        btn.title = e.message || '';
      }
      if (!silencioso) toast(e.message || 'No se pudo verificar el ID', 'error');
      return '';
    }
  }

  async function fetchGiftCodes() {
    if (!giftCodesList) return;
    const params = new URLSearchParams();
    if (giftStatus) params.set('status', giftStatus);
    if (giftBatchFilter && giftBatchFilter.value) params.set('batch', giftBatchFilter.value);
    try {
      const res = await fetch('/admin/gift-codes?' + params.toString());
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudieron cargar los códigos');
      giftGamesCache = Array.isArray(data.games) ? data.games : [];
      renderGiftGames(giftGamesCache);
      renderGiftSummary(data.stats || {});
      renderGiftBatches(data.batches || []);
      renderGiftCodes(data.codes || []);
      if (giftEnabledToggle) giftEnabledToggle.checked = !!data.enabled;
    } catch (error) {
      giftCodesList.innerHTML = `<div class="empty-state"><p>${giftEsc(error.message || 'No se pudieron cargar los códigos')}</p></div>`;
      if (giftSummary) giftSummary.innerHTML = '<span class="ty-pill">Sin datos</span>';
    }
  }

  if (giftGameSelect) {
    giftGameSelect.addEventListener('change', () => renderGiftItems(giftGameSelect.value));
  }

  if (giftBatchFilter) {
    giftBatchFilter.addEventListener('change', () => {
      if (btnGiftBatchDisable) btnGiftBatchDisable.disabled = !giftBatchFilter.value;
      if (btnGiftExport) {
        const lote = giftBatchFilter.value;
        btnGiftExport.href = '/admin/gift-codes/export' + (lote ? `?batch=${encodeURIComponent(lote)}` : '');
      }
      fetchGiftCodes();
    });
  }

  if (giftStatusFilter) {
    giftStatusFilter.querySelectorAll('.gift-status-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        giftStatus = btn.dataset.status || '';
        giftStatusFilter.querySelectorAll('.gift-status-btn').forEach(b => b.classList.toggle('primary', b === btn));
        fetchGiftCodes();
      });
    });
  }

  if (btnGiftRefresh) {
    btnGiftRefresh.addEventListener('click', async () => {
      btnGiftRefresh.disabled = true;
      await fetchGiftCodes();
      btnGiftRefresh.disabled = false;
      toast('Códigos actualizados');
    });
  }

  if (btnGiftGenerate) {
    btnGiftGenerate.addEventListener('click', async () => {
      const itemId = Number(giftItemSelect ? giftItemSelect.value : 0);
      const quantity = Number(document.getElementById('gift-quantity').value || 0);
      if (!itemId) { toast('Elige el juego y el monto que va a entregar', 'error'); return; }
      if (!quantity || quantity < 1) { toast('Escribe cuántos códigos generar', 'error'); return; }

      try {
        btnGiftGenerate.disabled = true;
        const res = await fetch('/admin/gift-codes/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            item_id: itemId,
            quantity,
            batch: document.getElementById('gift-batch').value || '',
            source: document.getElementById('gift-source').value || '',
            expires_at: document.getElementById('gift-expires').value || ''
          })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudieron generar los códigos');

        const caja = document.getElementById('gift-generated');
        document.getElementById('gift-generated-title').textContent =
          `${data.created} códigos para ${data.prize || 'el paquete'}`;
        document.getElementById('gift-generated-list').value = (data.codes || []).join('\n');
        if (caja) caja.hidden = false;

        await fetchGiftCodes();
        toast(`${data.created} códigos generados`);
      } catch (e) {
        toast(e.message || 'No se pudieron generar los códigos', 'error');
      } finally {
        btnGiftGenerate.disabled = false;
      }
    });
  }

  if (btnGiftVerifyAll) {
    // De uno en uno: cada scraper tarda lo suyo y mandarlos todos a la vez
    // solo consigue que el proveedor corte la conexión.
    btnGiftVerifyAll.addEventListener('click', async () => {
      const pendientes = Array.from(giftCodesList.querySelectorAll('.gift-nick-btn'));
      if (!pendientes.length) { toast('No hay IDs pendientes de verificar'); return; }
      btnGiftVerifyAll.disabled = true;
      let encontrados = 0;
      for (let i = 0; i < pendientes.length; i++) {
        btnGiftVerifyAll.textContent = `Verificando ${i + 1}/${pendientes.length}...`;
        if (await verificarNickDeCodigo(pendientes[i].dataset.id, pendientes[i], true)) encontrados++;
      }
      btnGiftVerifyAll.textContent = 'Verificar nombres';
      btnGiftVerifyAll.disabled = false;
      const sinNombre = pendientes.length - encontrados;
      toast(`${encontrados} nombres encontrados` + (sinNombre ? `, ${sinNombre} sin resultado` : ''));
    });
  }

  if (btnGiftCopy) {
    btnGiftCopy.addEventListener('click', async () => {
      const texto = document.getElementById('gift-generated-list').value || '';
      if (!texto) return;
      try {
        await navigator.clipboard.writeText(texto);
        toast('Códigos copiados');
      } catch (e) {
        document.getElementById('gift-generated-list').select();
        toast('Selecciona y copia manualmente', 'error');
      }
    });
  }

  if (btnGiftBatchDisable) {
    btnGiftBatchDisable.addEventListener('click', async () => {
      const lote = giftBatchFilter ? giftBatchFilter.value : '';
      if (!lote) return;
      if (!confirm(`¿Desactivar todos los códigos sin usar del lote "${lote}"?`)) return;
      try {
        btnGiftBatchDisable.disabled = true;
        const res = await fetch('/admin/gift-codes/batch-disable', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ batch: lote })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo desactivar el lote');
        await fetchGiftCodes();
        toast(`${data.disabled} códigos desactivados`);
      } catch (e) {
        toast(e.message || 'No se pudo desactivar el lote', 'error');
      } finally {
        btnGiftBatchDisable.disabled = false;
      }
    });
  }

  if (giftEnabledToggle) {
    giftEnabledToggle.addEventListener('change', async () => {
      const enabled = giftEnabledToggle.checked;
      try {
        const res = await fetch('/admin/gift-codes/toggle-enabled', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar');
        toast(enabled ? 'Botón de canje visible en la tienda' : 'Botón de canje oculto');
      } catch (e) {
        giftEnabledToggle.checked = !enabled;
        toast(e.message || 'No se pudo guardar', 'error');
      }
    });
  }

  // Payments config
  const pmBank = document.getElementById('pm-bank');
  const pmName = document.getElementById('pm-name');
  const pmPhone = document.getElementById('pm-phone');
  const pmId = document.getElementById('pm-id');
  const binEmail = document.getElementById('binance-email');
  const binPhone = document.getElementById('binance-phone');
  const btnSavePayments = document.getElementById('btn-save-payments');
  const pmImage = document.getElementById('pm-image');
  const binImage = document.getElementById('binance-image');
  const pmQrImage = document.getElementById('pm-qr-image');
  const binQrImage = document.getElementById('binance-qr-image');
  const binAutoEnabled = document.getElementById('binance-auto-enabled');
  const binAutoNote = document.getElementById('binance-auto-note');
  const binPayEnabled = document.getElementById('binance-pay-enabled');
  const binPayConfigured = document.getElementById('binance-pay-configured');
  const binPayFeePercent = document.getElementById('binance-pay-fee-percent');
  const pmFeePercentInput = document.getElementById('pm-fee-percent');
  const binPayWebhook = document.getElementById('binance-pay-webhook');
  const paymentVerificationProvider = document.getElementById('payment-verification-provider');
  const pabiloAutoVerifyEnabled = document.getElementById('pabilo-auto-verify-enabled');
  const pabiloMethod = document.getElementById('pabilo-method');
  const pabiloApiKey = document.getElementById('pabilo-api-key');
  const pabiloPmUserBankId = document.getElementById('pabilo-pm-user-bank-id');
  const pabiloBinanceUserBankId = document.getElementById('pabilo-binance-user-bank-id');
  const pabiloBaseUrl = document.getElementById('pabilo-base-url');
  const pabiloDefaultMovementType = document.getElementById('pabilo-default-movement-type');
  const pabiloTimeoutSeconds = document.getElementById('pabilo-timeout-seconds');
  const pabiloEnforceMethod = document.getElementById('pabilo-enforce-method');
  const pabiloVerifyBox = document.getElementById('pabilo-verify-box');
  const ubiiVerifyBox = document.getElementById('ubii-verify-box');
  const bdvVerifyBox = document.getElementById('bdv-verify-box');
  const btnBdvTest = document.getElementById('btn-bdv-test');
  const bdvTestResult = document.getElementById('bdv-test-result');
  if (btnBdvTest) {
    btnBdvTest.addEventListener('click', async () => {
      btnBdvTest.disabled = true;
      if (bdvTestResult) { bdvTestResult.textContent = 'Probando...'; bdvTestResult.style.color = '#cbd5e1'; }
      try {
        const res = await fetch('/admin/bdv/test', { method: 'POST' });
        const data = await res.json().catch(() => ({}));
        let text = data.message || (res.ok ? 'Sin respuesta' : 'Error');
        if (data.ok && !data.phone_destino_ok) text += ' · Falta el teléfono de Pago Móvil (04XXXXXXXXX)';
        else if (data.ok) text += ` · Teléfono destino ${data.phone_destino}`;
        if (bdvTestResult) { bdvTestResult.textContent = text; bdvTestResult.style.color = (data.ok && data.phone_destino_ok) ? '#6ee7b7' : '#fca5a5'; }
      } catch (_) {
        if (bdvTestResult) { bdvTestResult.textContent = 'Sin conexión con el servidor'; bdvTestResult.style.color = '#fca5a5'; }
      }
      btnBdvTest.disabled = false;
    });
  }
  const ubiiMethod = document.getElementById('ubii-method');
  const ubiiTextField = document.getElementById('ubii-text-field');
  const ubiiAmountRegex = document.getElementById('ubii-amount-regex');
  const ubiiReferenceRegex = document.getElementById('ubii-reference-regex');
  const ubiiWebhookSecret = document.getElementById('ubii-webhook-secret');
  const ubiiWebhookPath = document.getElementById('ubii-webhook-path');
  const payMethodSelect = document.getElementById('pay-method-select');
  const pmSection = document.getElementById('pm-section');
  const binSection = document.getElementById('binance-section');
  let activePayMethodView = (payMethodSelect && payMethodSelect.value) ? payMethodSelect.value : 'pm';

  function showPaySection(which) {
    const raw = which != null ? which : (payMethodSelect && payMethodSelect.value);
    const val = (raw || '').toLowerCase();
    if (!val) {
      if (pmSection) pmSection.style.display = 'none';
      if (binSection) binSection.style.display = 'none';
      return;
    }
    activePayMethodView = val;
    if (payMethodSelect && payMethodSelect.value !== val) {
      payMethodSelect.value = val;
    }
    if (pmSection) pmSection.style.display = (val === 'pm') ? '' : 'none';
    if (binSection) binSection.style.display = (val === 'binance') ? '' : 'none';
  }
  if (payMethodSelect) {
    payMethodSelect.addEventListener('change', () => {
      activePayMethodView = payMethodSelect.value || activePayMethodView || 'pm';
      showPaySection(activePayMethodView);
    });
  }
  if (binAutoEnabled) {
    binAutoEnabled.addEventListener('change', () => {
      if (binAutoNote) binAutoNote.style.display = binAutoEnabled.checked ? '' : 'none';
    });
  }
  function showPaymentVerificationProvider(provider) {
    const value = (provider || '').toLowerCase();
    if (paymentVerificationProvider && paymentVerificationProvider.value !== value) {
      paymentVerificationProvider.value = value;
    }
    if (pabiloVerifyBox) pabiloVerifyBox.style.display = (value === 'pabilo') ? '' : 'none';
    if (ubiiVerifyBox) ubiiVerifyBox.style.display = (value === 'ubii') ? '' : 'none';
    if (bdvVerifyBox) bdvVerifyBox.style.display = (value === 'bdv') ? '' : 'none';
  }
  if (paymentVerificationProvider) {
    paymentVerificationProvider.addEventListener('change', () => {
      showPaymentVerificationProvider(paymentVerificationProvider.value || '');
    });
  }
  const inputActiveLoginGame = document.getElementById('active-login-game');
  const btnSaveActiveLoginGame = document.getElementById('btn-save-active-login-game');
  // Mail test elements
  const mailUser = document.getElementById('mail-user');
  const mailTo = document.getElementById('mail-to');
  const btnMailTest = document.getElementById('btn-mail-test');
  const btnMailSave = document.getElementById('btn-mail-save');
  const mailTestResult = document.getElementById('mail-test-result');
  const sessEmail = document.getElementById('sess-email');
  const sessRole = document.getElementById('sess-role');
  // Packages
  const pkgName = document.getElementById('pkg-name');
  const pkgImage = document.getElementById('pkg-image');
  const pkgCategory = document.getElementById('pkg-category');
  const pkgDesc = document.getElementById('pkg-desc');
  const pkgRequires = document.getElementById('pkg-requires-zone');
  const pkgRequiresZoneId = document.getElementById('pkg-requires-zone-id');
  const pkgDirectPin = document.getElementById('pkg-direct-pin');
  const pkgSubcatA = document.getElementById('pkg-subcat-a');
  const pkgSubcatB = document.getElementById('pkg-subcat-b');
  const btnCreatePkg = document.getElementById('btn-create-pkg');
  const btnPackagesRefresh = document.getElementById('btn-packages-refresh');
  const pkgList = document.getElementById('pkg-list');
  const pkgSelect = document.getElementById('pkg-select');
  // Stats tab elements
  const statsPkgSelect = document.getElementById('stats-pkg-select');
  const statsItems = document.getElementById('stats-items');
  const statsSummary = document.getElementById('stats-summary');
  const statsTotalAfter = document.getElementById('stats-total-after');
  const statsSummaryTitle = document.getElementById('stats-summary-title');
  const statsSummaryScope = document.getElementById('stats-summary-scope');
  const btnStatsSaveAll = document.getElementById('btn-stats-save-all');
  // Orders elements
  const btnOrdersRefresh = document.getElementById('btn-orders-refresh');
  const ordersList = document.getElementById('orders-list');
  const ordersPagination = document.getElementById('orders-pagination');
  const btnOrdersWdRefresh = document.getElementById('btn-orders-wd-refresh');
  const ordersWdList = document.getElementById('orders-wd-list');
  const ordersSearch = document.getElementById('orders-search');
  const ordersSearchClear = document.getElementById('orders-search-clear');
  const btnOrdersSearch = document.getElementById('btn-orders-search');
  const ordersSearchInfo = document.getElementById('orders-search-info');
  let ordersCurrentPage = 1;
  const ordersPerPage = 20;
  let ordersQuery = '';
  let ordersStatusFilter = '';
  let ordersSoloIA = false;  // botón "🤖 Solo IA": órdenes creadas por Flop IA
  let lastKnownMaxOrderId = 0;  // id de orden más alto visto; para detectar órdenes nuevas
  const ordersStatusFilterWrap = document.getElementById('orders-status-filter');
  // Revendedores mapping elements
  const btnRevSync = document.getElementById('btn-rev-sync');
  const btnRevRefresh = document.getElementById('btn-rev-refresh');
  const btnRevSave = document.getElementById('btn-rev-save');
  const btnRevImport = document.getElementById('btn-rev-import');
  const revImportProduct = document.getElementById('rev-import-product');
  const revStorePackage = document.getElementById('rev-store-package');
  const revMapList = document.getElementById('rev-map-list');
  let revMappingData = null;

  async function fetchRevMappingData(storePackageId) {
    if (!revMapList) return;
    revMapList.innerHTML = '<div class="empty-state"><p>Cargando mapeo...</p></div>';
    try {
      const qs = storePackageId ? `?store_package_id=${encodeURIComponent(storePackageId)}` : '';
      const res = await fetch(`/admin/revendedores/mapping-data${qs}`);
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar mapeo');
      revMappingData = data;
      renderRevMapping();
    } catch (e) {
      revMapList.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
    }
  }

  function escapeAdminHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatRevCatalogOptionLabel(rc) {
    const gameName = (rc.remote_product_name || '').trim() || `Juego ${rc.remote_product_id || '?'}`;
    const pkgName = (rc.remote_package_name || '').trim() || `Paquete ${rc.remote_package_id || '?'}`;
    const ids = `prod ${rc.remote_product_id || '?'} / pack ${rc.remote_package_id || '?'}`;
    const provider = rc.provider_package_id ? ` / provider ${rc.provider_package_id}` : '';
    const price = rc.price != null ? ` / $${Number(rc.price).toFixed(2)}` : '';
    const zone = rc.requires_player_id2 ? ' / pide input2' : '';
    return `${gameName} | ${pkgName} | ${ids}${provider}${price}${zone}`;
  }

  function renderRevCatalogMappingInfo(row, catalogId) {
    if (!row) return;
    const info = row.querySelector('.rev-map-info');
    if (!info) return;

    const remoteCatalog = Array.isArray(revMappingData?.remote_catalog) ? revMappingData.remote_catalog : [];
    const selected = remoteCatalog.find((rc) => String(rc.catalog_id) === String(catalogId || '')) || null;
    // El atributo vive en el propio .rev-map-info, no en la fila
    let mapping = null;
    try { mapping = JSON.parse(info.getAttribute('data-current-mapping') || 'null'); } catch (_) { mapping = null; }

    // Solo las filas marcadas como editadas viajan al guardar
    const pending = row.getAttribute('data-dirty') === '1'
      ? ' <span class="rev-pending-badge">● sin guardar</span>'
      : '';

    if (selected) {
      const label = `${escapeAdminHtml(selected.remote_product_name || ('Juego ' + (selected.remote_product_id || '?')))} · ${escapeAdminHtml(selected.remote_package_name || ('Paquete ' + (selected.remote_package_id || '?')))}`;
      info.innerHTML = `<span class="rev-sync-badge">✓ Sincronizado</span> <strong>${label}</strong>${pending}`;
      return;
    }

    if (mapping && mapping.remote_package_id) {
        const label = mapping.remote_label || `Product ID ${escapeAdminHtml(mapping.remote_product_id || '')} · Package ID ${escapeAdminHtml(mapping.remote_package_id)}`;
        if (row.getAttribute('data-user-cleared') === '1') {
          info.innerHTML = `<span class="rev-sync-badge rev-sync-badge--off">✕ Se quitará al guardar</span> <strong>${escapeAdminHtml(label)}</strong>${pending}`;
          return;
        }
        info.innerHTML = `<span class="rev-sync-badge">✓ Sincronizado</span> <strong>${escapeAdminHtml(label)}</strong>${pending}`;
        return;
    }

    info.innerHTML = pending.trim();
  }

  // Marca una fila como editada: guardar solo envía estas, así cada ítem de
  // InefableStore es independiente y nunca arrastra a los demás.
  function markRevRowDirty(row) {
    if (!row) return;
    row.setAttribute('data-dirty', '1');
    const catalogSelect = row.querySelector('.rev-catalog-select');
    renderRevCatalogMappingInfo(row, catalogSelect ? catalogSelect.value : '');
  }

  function fillRevImportProducts() {
    if (!revImportProduct || !revMappingData) return;
    const previo = revImportProduct.value;
    const juegos = new Map();
    (Array.isArray(revMappingData.remote_catalog) ? revMappingData.remote_catalog : []).forEach((rc) => {
      if (rc.remote_product_id == null) return;
      const key = String(rc.remote_product_id);
      const actual = juegos.get(key) || { name: (rc.remote_product_name || '').trim() || `Juego ${key}`, count: 0 };
      actual.count += 1;
      juegos.set(key, actual);
    });
    revImportProduct.innerHTML = '<option value="">— Juego de Revendedores —</option>';
    [...juegos.entries()].sort((a, b) => a[1].name.localeCompare(b[1].name)).forEach(([id, g]) => {
      const opt = document.createElement('option');
      opt.value = id;
      opt.textContent = `${g.name} (${g.count} paquetes)`;
      revImportProduct.appendChild(opt);
    });
    if (previo && juegos.has(previo)) revImportProduct.value = previo;
  }

  function renderRevMapping() {
    fillRevImportProducts();
    if (!revMapList || !revStorePackage || !revMappingData) return;
    const pkgs = Array.isArray(revMappingData.store_packages) ? revMappingData.store_packages : [];
    const items = Array.isArray(revMappingData.store_items) ? revMappingData.store_items : [];
    const remoteCatalog = Array.isArray(revMappingData.remote_catalog) ? revMappingData.remote_catalog : [];

    // Build unique game names for the game filter
    const gameNames = [];
    const seen = new Set();
    remoteCatalog.forEach((rc) => {
      const gName = (rc.remote_product_name || '').trim() || 'Otro';
      if (!seen.has(gName)) {
        seen.add(gName);
        gameNames.push(gName);
      }
    });
    gameNames.sort();

    revStorePackage.innerHTML = '<option value="">— Selecciona un juego —</option>';
    pkgs.forEach((p) => {
      const opt = document.createElement('option');
      opt.value = String(p.id);
      opt.textContent = `${p.name || ('Juego #' + p.id)}`;
      if (parseInt(p.id, 10) === parseInt(revMappingData.selected_store_package_id || 0, 10)) {
        opt.selected = true;
      }
      revStorePackage.appendChild(opt);
    });

    const hasSelectedPackage = !!(revMappingData.selected_store_package_id && parseInt(revMappingData.selected_store_package_id, 10) > 0);
    if (!items.length) {
      if (!hasSelectedPackage) {
        revMapList.innerHTML = '<div class="empty-state"><h3>Selecciona un juego</h3><p>Primero elige un juego de InefableStore para mostrar sus ítems y mapearlos.</p></div>';
      } else {
        revMapList.innerHTML = '<div class="empty-state"><h3>Sin ítems</h3><p>Este juego no tiene ítems activos para mapear.</p></div>';
      }
      return;
    }

    let html = '';
    items.forEach((it) => {
      const mapping = it.mapping || null;
      let mappedCatalogId = null;
      let mappedGameName = '';
      if (mapping) {
        const found = remoteCatalog.find((r) => {
          return parseInt(r.remote_package_id, 10) === parseInt(mapping.remote_package_id, 10)
            && parseInt(r.remote_product_id || 0, 10) === parseInt(mapping.remote_product_id || 0, 10);
        });
        if (found) {
          mappedCatalogId = found.catalog_id;
          mappedGameName = (found.remote_product_name || '').trim() || 'Otro';
        }
      }
      const isSynced = !!(mapping && mappedCatalogId);
      const mappingJson = escapeAdminHtml(JSON.stringify(mapping || null));
      const syncedBadge = isSynced ? '<span class="rev-sync-badge">✓ Sincronizado</span>' : '';

      html += `
        <div class="order-card rev-map-row" data-store-item-id="${it.id}" data-mapped-catalog-id="${mappedCatalogId || ''}" data-has-mapping="${mapping ? '1' : '0'}">
          <div class="order-head">
            <div>
              <div class="order-id">${it.title || ('Item #' + it.id)}${it.active === false ? ' <span class="badge rejected" title="No se muestra en la tienda hasta activarlo en Paquetes">INACTIVO</span>' : ''}</div>
              <div class="order-meta">
                <span>ID ${it.id}</span>
                <span>USD ${Number(it.price || 0).toFixed(2)}</span>
              </div>
            </div>
          </div>
          <div class="row-actions" style="display:grid; gap:8px;">
            <select class="input rev-game-filter" data-store-item-id="${it.id}">
              <option value="">— Elige un juego —</option>
              ${gameNames.map((gName) => {
                const selected = gName === mappedGameName ? 'selected' : '';
                return `<option value="${escapeAdminHtml(gName)}" ${selected}>${escapeAdminHtml(gName)}</option>`;
              }).join('')}
            </select>
            <select class="input rev-catalog-select" data-store-item-id="${it.id}" data-game="${escapeAdminHtml(mappedGameName)}" style="${mappedGameName ? '' : 'display:none;'}">
              <option value="">Manual (sin mapeo automático)</option>
            </select>
            <div style="display:flex; align-items:center; gap:8px;">
              <div class="order-meta rev-map-info" data-current-mapping="${mappingJson}" style="line-height:1.45;"></div>
            </div>
            <label style="display:flex; align-items:center; gap:8px; font-size:13px; color:#cbd5e1;">
              <input type="checkbox" class="rev-auto-enabled" data-store-item-id="${it.id}" ${(mapping && mapping.auto_enabled) ? 'checked' : ''}>
              Activar recarga automática para este ítem
            </label>
            <label class="rev-direct-script-label" style="display:flex; align-items:center; gap:8px; font-size:13px; color:#cbd5e1;">
              <input type="checkbox" class="rev-direct-script" data-store-item-id="${it.id}" ${(mapping && mapping.direct_to_script) ? 'checked' : ''}>
              Enviar directo a Game Script para este ítem
            </label>
          </div>
        </div>
      `;
    });
    revMapList.innerHTML = html;

    // Populate catalog selects for rows that have a pre-selected game
    revMapList.querySelectorAll('.rev-map-row').forEach((row) => {
      const gameSelect = row.querySelector('.rev-game-filter');
      const catalogSelect = row.querySelector('.rev-catalog-select');
      if (!gameSelect || !catalogSelect) return;
      const currentGame = gameSelect.value;
      if (currentGame) {
        populateCatalogSelect(catalogSelect, currentGame, remoteCatalog);
        catalogSelect.style.display = '';
        // Preseleccionar el mapeo guardado: el select recién renderizado no tiene
        // valor previo, así que populateCatalogSelect solo deja "Manual" sin esto
        const mappedId = row.getAttribute('data-mapped-catalog-id') || '';
        if (mappedId && !catalogSelect.value) {
          catalogSelect.value = mappedId;
        }
      }
      renderRevCatalogMappingInfo(row, catalogSelect ? catalogSelect.value : '');
    });
  }

  // Helper: populate a catalog select with packages for a specific game
  function populateCatalogSelect(selectEl, gameName, remoteCatalog) {
    const prevValue = selectEl.value;
    selectEl.innerHTML = '<option value="">Manual (sin mapeo automático)</option>';
    remoteCatalog
      .filter((rc) => {
        const gName = (rc.remote_product_name || '').trim() || 'Otro';
        return gName === gameName;
      })
      .forEach((rc) => {
        const opt = document.createElement('option');
        opt.value = String(rc.catalog_id);
        opt.textContent = formatRevCatalogOptionLabel(rc);
        if (String(rc.catalog_id) === String(prevValue || '')) {
          opt.selected = true;
        }
        selectEl.appendChild(opt);
      });
  }

  async function syncRevCatalog() {
    const res = await fetch('/admin/revendedores/sync', { method: 'POST' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo sincronizar catálogo');
    return data;
  }

  async function saveRevMappings() {
    if (!revMapList) return { ok: true, saved: 0, disabled: 0, nothing_to_save: true };
    // Cada ítem es independiente: solo se envían las filas que el admin editó.
    // Las que no tocó ni siquiera viajan, así guardar no puede desmapearlas.
    const rows = Array.from(revMapList.querySelectorAll('.rev-map-row[data-dirty="1"]'));
    if (!rows.length) return { ok: true, saved: 0, disabled: 0, nothing_to_save: true };
    const entries = rows.map((row) => {
      const storeItemId = parseInt(row.getAttribute('data-store-item-id') || '0', 10);
      const sel = row.querySelector('.rev-catalog-select');
      const chk = row.querySelector('.rev-auto-enabled');
      const directChk = row.querySelector('.rev-direct-script');
      const directToScript = !!(directChk && directChk.checked);
      let catalogId = sel ? (sel.value || '') : '';
      if (!catalogId && row.getAttribute('data-user-cleared') !== '1') {
        // El select puede estar vacío por efecto colateral del filtro de juego
        // (otra fila cambió de juego remoto). Sin intención explícita de quitar
        // el mapeo, se reenvía el que ya estaba guardado en vez de desactivarlo.
        catalogId = row.getAttribute('data-mapped-catalog-id') || '';
      }
      // Mapeo guardado que no se pudo resolver contra el catálogo actual (el
      // paquete remoto ya no viene en la sincronización): no se toca salvo que
      // el admin lo quite a mano, para no borrarlo sin querer.
      const hasSavedMapping = row.getAttribute('data-has-mapping') === '1';
      const skip = !catalogId && hasSavedMapping && row.getAttribute('data-user-cleared') !== '1';
      return {
        store_item_id: storeItemId,
        catalog_id: catalogId,
        auto_enabled: !!(chk && chk.checked) || directToScript,
        direct_to_script: directToScript,
        _skip: skip,
      };
    }).filter((x) => x.store_item_id > 0 && !x._skip)
      .map(({ _skip, ...ent }) => ent);

    if (!entries.length) return { ok: true, saved: 0, disabled: 0, nothing_to_save: true };

    const res = await fetch('/admin/revendedores/mappings/bulk', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar mapeo');
    return data;
  }
  // Affiliates elements
  const btnAffRefresh = document.getElementById('btn-aff-refresh');
  const affForm = document.getElementById('aff-form');
  const affName = document.getElementById('aff-name');
  const affEmail = document.getElementById('aff-email');
  const affCode = document.getElementById('aff-code');
  const affSecondaryCode = document.getElementById('aff-secondary-code');
  const affPass = document.getElementById('aff-pass');
  const affDiscount = document.getElementById('aff-discount');
  const affCommission = document.getElementById('aff-commission');
  const affScope = document.getElementById('aff-scope');
  const affPkgSelect = document.getElementById('aff-pkg-select');
  const affBalance = document.getElementById('aff-balance');
  const affActive = document.getElementById('aff-active');
  const btnAffCreate = document.getElementById('btn-aff-create');
  const affList = document.getElementById('aff-list');
  const btnAffWdRefresh = document.getElementById('btn-aff-wd-refresh');
  const affWdList = document.getElementById('aff-wd-list');
  // Mini influencer videos
  const miniVidList = document.getElementById('mini-vid-list');
  const miniVidFilter = document.getElementById('mini-vid-filter');
  const btnMiniVidRefresh = document.getElementById('btn-mini-vid-refresh');
  // Mini influencer reward tiers
  const tierViewRows = document.getElementById('tier-view-rows');
  const tierRankRows = document.getElementById('tier-rank-rows');
  const btnTierAdd = document.getElementById('btn-tier-add');
  const btnRankAdd = document.getElementById('btn-rank-add');
  const btnTiersSave = document.getElementById('btn-mini-tiers-save');
  const miniVideosEnabledToggle = document.getElementById('mini-videos-enabled-toggle');
  // Mobile drawer elements
  const adminHamburger = document.getElementById('admin-hamburger');
  const adminDrawer = document.getElementById('admin-drawer');
  const adminDrawerTabs = document.getElementById('admin-drawer-tabs');

  // Clone sidebar tabs into mobile drawer
  function renderMobileTabs() {
    if (!adminDrawerTabs) return;
    adminDrawerTabs.innerHTML = '';
    const desktopTabs = document.querySelectorAll('#adminTabs .tab');
    desktopTabs.forEach(dt => {
      const btn = document.createElement('button');
      btn.className = 'tab';
      if (dt.classList.contains('active')) btn.classList.add('active');
      btn.textContent = dt.textContent;
      btn.dataset.target = dt.dataset.target;
      adminDrawerTabs.appendChild(btn);
    });
  }

  // =====================
  // Config: active login game get/set
  // =====================
  async function fetchActiveLoginGame() {
    try {
      const res = await fetch('/admin/config/active_login_game');
      const data = await res.json();
      if (data && data.ok && inputActiveLoginGame) {
        inputActiveLoginGame.value = (data.active_login_game_id || '').toString();
      }
      window.fetchActiveLoginGame = fetchActiveLoginGame;
    } catch (_) { /* ignore */ }
  }

  async function saveActiveLoginGame() {
    const payload = { active_login_game_id: inputActiveLoginGame ? (inputActiveLoginGame.value || '').trim() : '' };
    const res = await fetch('/admin/config/active_login_game', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar');
    }
    return res.json();
  }
  

  // Determine position to insert while dragging
  function getDragAfterElement(container, mouseY) {
    const els = [...container.querySelectorAll('.pkg-card:not(.dragging)')];
    let closest = { offset: Number.NEGATIVE_INFINITY, element: null };
    for (const el of els) {
      const box = el.getBoundingClientRect();
      const offset = mouseY - box.top - box.height / 2;
      if (offset < 0 && offset > closest.offset) {
        closest = { offset, element: el };
      }
    }
    return closest.element;
  }

  // Persist current order to backend
  async function savePkgOrder() {
    const ids = Array.from(document.querySelectorAll('#pkg-list .pkg-card'))
      .map(el => el && el.dataset && el.dataset.id)
      .filter(Boolean);
    if (!ids.length) return;
    const res = await fetch('/admin/packages/reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids })
    });
    if (!res.ok) {
      let msg = 'No se pudo guardar el orden';
      try { const d = await res.json(); msg = d.error || msg; } catch(_) {}
      throw new Error(msg);
    }
  }

  // =====================
  // Config: mid banner get/set
  // =====================
  async function fetchMidBanner() {
    try {
      const res = await fetch('/admin/config/mid_banner');
      const data = await res.json();
      if (inputMidBanner) {
        inputMidBanner.value = (data && data.mid_banner_path) || '';
        syncDropdown(inputMidBanner);
      }
      window.fetchMidBanner = fetchMidBanner;
    } catch (_) { /* ignore */ }
  }

  async function saveMidBanner() {
    if (!inputMidBanner) return;
    const mid_banner_path = (inputMidBanner.value || '').trim();
    const res = await fetch('/admin/config/mid_banner', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mid_banner_path })
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar');
    }
    return res.json();
  }

  // =====================
  // Config: video de fondo del home
  // =====================
  function renderBgVideo(path) {
    const cur = document.getElementById('bg-video-current');
    const prev = document.getElementById('bg-video-preview');
    if (cur) cur.textContent = path || 'Sin video configurado';
    if (prev) {
      if (path) { prev.src = path; prev.style.display = ''; }
      else { prev.removeAttribute('src'); prev.style.display = 'none'; }
    }
  }

  async function fetchBgVideo() {
    try {
      const res = await fetch('/admin/config/bg_video');
      const data = await res.json();
      renderBgVideo((data && data.bg_video_path) || '');
    } catch (_) { /* ignore */ }
  }

  const inputBgImage = document.getElementById('bg-image');

  async function fetchBgImage() {
    try {
      const res = await fetch('/admin/config/bg_image');
      const data = await res.json();
      if (inputBgImage) {
        inputBgImage.value = (data && data.bg_image_path) || '';
        syncDropdown(inputBgImage);
      }
    } catch (_) { /* ignore */ }
  }

  {
    const btnRemoveBgImage = document.getElementById('btn-remove-bg-image');
    if (btnRemoveBgImage) {
      btnRemoveBgImage.addEventListener('click', async () => {
        try {
          const res = await fetch('/admin/config/bg_image', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ bg_image_path: '' })
          });
          if (!res.ok) throw new Error();
          if (inputBgImage) { inputBgImage.value = ''; syncDropdown(inputBgImage); }
          toast('Imagen de fondo quitada');
        } catch (_) { toast('No se pudo quitar la imagen', 'error'); }
      });
    }
  }

  {
    const bgVideoFile = document.getElementById('bg-video-file');
    const btnUploadBgVideo = document.getElementById('btn-upload-bg-video');
    const btnRemoveBgVideo = document.getElementById('btn-remove-bg-video');

    if (btnUploadBgVideo && bgVideoFile) {
      btnUploadBgVideo.addEventListener('click', () => bgVideoFile.click());
      bgVideoFile.addEventListener('change', async () => {
        const file = bgVideoFile.files && bgVideoFile.files[0];
        bgVideoFile.value = '';
        if (!file) return;
        if (file.size > 50 * 1024 * 1024) {
          toast('El video supera 50MB — comprímelo antes de subirlo', 'error');
          return;
        }
        try {
          btnUploadBgVideo.disabled = true;
          btnUploadBgVideo.textContent = 'Subiendo...';
          const fd = new FormData();
          fd.append('video', file);
          const res = await fetch('/admin/config/bg_video/upload', { method: 'POST', body: fd });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo subir el video');
          renderBgVideo(data.bg_video_path || '');
          toast('Video de fondo actualizado');
        } catch (e) {
          toast(e.message || 'No se pudo subir el video', 'error');
        } finally {
          btnUploadBgVideo.disabled = false;
          btnUploadBgVideo.textContent = 'Subir video';
        }
      });
    }

    if (btnRemoveBgVideo) {
      btnRemoveBgVideo.addEventListener('click', async () => {
        try {
          const res = await fetch('/admin/config/bg_video', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ bg_video_path: '' })
          });
          if (!res.ok) throw new Error();
          renderBgVideo('');
          toast('Video de fondo quitado');
        } catch (_) { toast('No se pudo quitar el video', 'error'); }
      });
    }
  }

  async function fetchThanksImage() {
    try {
      const res = await fetch('/admin/config/thanks_image');
      const data = await res.json();
      if (inputThanksImage) {
        inputThanksImage.value = (data && data.thanks_image_path) || '';
        syncDropdown(inputThanksImage);
      }
      window.fetchThanksImage = fetchThanksImage;
    } catch (_) { /* ignore */ }
  }

  async function saveThanksImage() {
    if (!inputThanksImage) return;
    const thanks_image_path = (inputThanksImage.value || '').trim();
    const res = await fetch('/admin/config/thanks_image', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ thanks_image_path })
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar');
    }
    return res.json();
  }

  // Session: fetch and fill
  async function fetchSessionInfo() {
    try {
      const res = await fetch('/auth/session');
      const data = await res.json();
      const u = (data && data.user) || null;
      if (sessEmail) sessEmail.value = u && u.email ? u.email : 'No autenticado';
      if (sessRole) sessRole.value = u && u.role ? u.role : '-';
    } catch (_) {
      if (sessEmail) sessEmail.value = 'No autenticado';
      if (sessRole) sessRole.value = '-';
    }
  }

  // Mail: info + test
  async function fetchMailInfo() {
    try {
      const res = await fetch('/admin/config/mail');
      const data = await res.json();
      if (data && data.ok) {
        if (mailUser) mailUser.value = data.mail_user || '';
        if (mailTo && !(mailTo.value || '').trim()) mailTo.value = data.admin_notify_email || '';
      }
    } catch (_) { /* ignore */ }
  }
  async function saveMailDestination() {
    try {
      const email = mailTo ? (mailTo.value || '').trim() : '';
      if (!email) throw new Error('Ingrese un correo destino');
      const res = await fetch('/admin/config/mail', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ admin_notify_email: email }) });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar');
      if (mailTestResult) { mailTestResult.style.color = '#86efac'; mailTestResult.textContent = `Destino guardado: ${data.admin_notify_email}`; }
    } catch (e) {
      if (mailTestResult) { mailTestResult.style.color = '#fca5a5'; mailTestResult.textContent = e.message || 'Error'; }
    }
  }
  async function sendMailTest() {
    try {
      if (mailTestResult) { mailTestResult.style.color = '#94a3b8'; mailTestResult.textContent = 'Enviando...'; }
      const to = mailTo ? (mailTo.value || '').trim() : '';
      const subject = (document.getElementById('mail-subject')?.value || '').trim();
      const body = (document.getElementById('mail-body')?.value || '').trim();
      if (!to) throw new Error('Ingrese un correo de destino');
      const res = await fetch('/admin/config/mail/test', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ to, subject, body }) });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'Fallo al enviar');
      if (mailTestResult) { mailTestResult.style.color = '#86efac'; mailTestResult.textContent = `Enviado a ${data.to}`; }
    } catch (e) {
      if (mailTestResult) { mailTestResult.style.color = '#fca5a5'; mailTestResult.textContent = e.message || 'Error'; }
    }
  }

  async function fetchAffWithdrawalsForOrders() {
    if (!ordersWdList) return;
    try {
      const res = await fetch('/admin/affiliate/withdrawals');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar retiros');
      renderAffWithdrawalsInOrders(data.items || []);
    } catch (e) {
      ordersWdList.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
    }
  }

  function renderAffWithdrawalsInOrders(items) {
    if (!ordersWdList) return;
    ordersWdList.innerHTML = '';
    if (!items || items.length === 0) {
      ordersWdList.innerHTML = '<div class="empty-state"><h3>Sin solicitudes</h3><p>Cuando los afiliados pidan retiro aparecerÃ¡n aquÃ­.</p></div>';
      return;
    }
    const fmtUSD = (n) => {
      try { return Number(n||0).toLocaleString('en-US', { style:'currency', currency:'USD', maximumFractionDigits: 2 }); } catch(_) { return `$${n}`; }
    };
    items.forEach(r => {
      const tile = document.createElement('div');
      tile.className = 'order-tile';
      const when = fechaVE(r.created_at);
      const statusIcon = r.status === 'approved' ? 'OK' : r.status === 'rejected' ? 'X' : '...';
      const statusClass = r.status === 'approved' ? 'ok' : r.status === 'rejected' ? 'rej' : 'pend';
      const payoutLine = (r.method === 'pm')
        ? `Pago MÃ³vil: ${r.pm_bank || ''} Â· ${r.pm_name || ''} Â· ${r.pm_phone || ''} Â· ${r.pm_id || ''}`
        : `Binance: ${r.binance_email || ''} Â· ${r.binance_phone || ''}`;
      tile.innerHTML = `
        <div class="row-head">
          <div>
            <div class="ref">RETIRO <span class="state ${statusClass}">${statusIcon}</span></div>
            <div class="sub">${r.affiliate_name || '#'}</div>
          </div>
          <div class="box-right">
            <div class="metric usd"><span>${fmtUSD(r.amount_usd)}</span></div>
          </div>
        </div>
        <div class="row-metrics">
          <div class="metric diam"><span>${r.method.toUpperCase()}</span></div>
          <div class="metric usd"><span>${fmtUSD(r.amount_usd)}</span></div>
        </div>
        <div class="row-foot">
          <div>${when}</div>
          <div class="customer">${payoutLine}</div>
        </div>
        <div class="row-actions">
          ${r.status === 'pending' ? `<button class="btn btn-wd-approve" data-id="${r.id}">Aprobar</button>
          <button class="btn btn-wd-reject" data-id="${r.id}">Rechazar</button>` : ''}
        </div>
      `;
      ordersWdList.appendChild(tile);
    });
  }

  {
  const _ordersWdList = document.getElementById('orders-wd-list');
  if (_ordersWdList) {
    _ordersWdList.addEventListener('click', async (e) => {
      const app = e.target.closest('.btn-wd-approve');
      const rej = e.target.closest('.btn-wd-reject');
      if (app || rej) {
        const id = (app || rej).getAttribute('data-id');
        try {
          (app || rej).disabled = true;
          const res = await fetch(`/admin/affiliate/withdrawals/${id}/status`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: app ? 'approved' : 'rejected' })
          });
          if (!res.ok) throw new Error('No se pudo actualizar');
          await fetchAffWithdrawalsForOrders();
}catch (err) {
          toast(err.message || 'Error');
        } finally {
          (app || rej).disabled = false;
        }
      }
    });
  }

  // =====================
  // Affiliates Withdrawals moderation
  // =====================
  async function fetchAffWithdrawals() {
    if (!affWdList) return;
    try {
      const res = await fetch('/admin/affiliate/withdrawals');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar retiros');
      renderAffWithdrawals(data.items || []);
    } catch (e) {
      affWdList.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
    }
  }

    function renderAffWithdrawals(items) {
    if (!affWdList) return;
    affWdList.innerHTML = '';
    if (!items || items.length === 0) {
      affWdList.innerHTML = '<div class="empty-state"><h3>Sin solicitudes</h3><p>Cuando los afiliados pidan retiro aparecer\u00e1n aqu\u00ed.</p></div>';
      return;
    }
    const fmtUSD = (n) => {
      try { return Number(n||0).toLocaleString('en-US', { style:'currency', currency:'USD', maximumFractionDigits: 2 }); } catch(_) { return `$${n}`; }
    };
    items.forEach(r => {
      const tile = document.createElement('div');
      tile.className = 'aff-wd-card';
      const when = fechaVE(r.created_at);
      const statusCls = r.status === 'approved' ? 'aff-status--active' : r.status === 'rejected' ? 'aff-status--inactive' : 'aff-status--pending';
      const statusTxt = r.status === 'approved' ? 'Aprobado' : r.status === 'rejected' ? 'Rechazado' : 'Pendiente';
      let payDetails = '';
      if (r.method === 'pm') {
        payDetails = `<div class="aff-meta-item"><span class="aff-meta-label">Banco</span><span class="aff-meta-value">${r.pm_bank || '-'}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Titular</span><span class="aff-meta-value">${r.pm_name || '-'}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Tel\u00e9fono</span><span class="aff-meta-value">${r.pm_phone || '-'}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">C\u00e9dula</span><span class="aff-meta-value">${r.pm_id || '-'}</span></div>`;
      } else if (r.method === 'binance') {
        payDetails = `<div class="aff-meta-item"><span class="aff-meta-label">Email</span><span class="aff-meta-value">${r.binance_email || '-'}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Tel\u00e9fono</span><span class="aff-meta-value">${r.binance_phone || '-'}</span></div>`;
      } else if (r.method === 'zinli') {
        payDetails = `<div class="aff-meta-item"><span class="aff-meta-label">Email</span><span class="aff-meta-value">${r.zinli_email || '-'}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Tag</span><span class="aff-meta-value">${r.zinli_tag || '-'}</span></div>`;
      }
      tile.innerHTML = `
        <div class="aff-wd-head">
          <div class="aff-wd-info">
            <div class="aff-wd-name">${r.affiliate_name || 'Afiliado'}</div>
            <span class="aff-status ${statusCls}">${statusTxt}</span>
          </div>
          <div class="aff-wd-amount">${fmtUSD(r.amount_usd)}</div>
        </div>
        <div class="aff-card-meta">
          <div class="aff-meta-item"><span class="aff-meta-label">M\u00e9todo</span><span class="aff-meta-value">${(r.method || '').toUpperCase()}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Fecha</span><span class="aff-meta-value">${when}</span></div>
          ${payDetails}
        </div>
        ${r.status === 'pending' ? `<div class="aff-wd-actions">
          <button class="btn primary btn-wd-approve" data-id="${r.id}">Aprobar</button>
          <button class="btn btn-wd-reject" data-id="${r.id}">Rechazar</button>
        </div>` : ''}
      `;
      affWdList.appendChild(tile);
    });
  }


  if (affWdList) {
    affWdList.addEventListener('click', async (e) => {
      const app = e.target.closest('.btn-wd-approve');
      const rej = e.target.closest('.btn-wd-reject');
      if (app || rej) {
        const id = (app || rej).getAttribute('data-id');
        try {
          (app || rej).disabled = true;
          const res = await fetch(`/admin/affiliate/withdrawals/${id}/status`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: app ? 'approved' : 'rejected' })
          });
          if (!res.ok) throw new Error('No se pudo actualizar');
          await fetchAffWithdrawals();
          await fetchAffiliates(); // refresh balances if approved
        } catch (err) {
          toast(err.message || 'Error');
        } finally {
          (app || rej).disabled = false;
        }
      }
    });
  }

  // =====================
  // Config: payments get/set
  // =====================
  async function fetchPayments() {
    try {
      const res = await fetch('/admin/config/payments');
      const data = await res.json();
      if (data && data.ok) {
        applyPaymentsData(data);
      }
window.fetchPayments = fetchPayments;
    } catch (_) { /* ignore */ }
  }

  async function savePayments() {
    const payload = {
      pm_bank: pmBank ? pmBank.value.trim() : '',
      pm_name: pmName ? pmName.value.trim() : '',
      pm_phone: pmPhone ? pmPhone.value.trim() : '',
      pm_id: pmId ? pmId.value.trim() : '',
      binance_email: binEmail ? binEmail.value.trim() : '',
      binance_phone: binPhone ? binPhone.value.trim() : '',
      pm_image_path: pmImage ? pmImage.value.trim() : '',
      binance_image_path: binImage ? binImage.value.trim() : '',
      pm_qr_path: pmQrImage ? pmQrImage.value.trim() : '',
      binance_qr_path: binQrImage ? binQrImage.value.trim() : '',
      binance_auto_enabled: binAutoEnabled ? binAutoEnabled.checked : false,
      binance_pay_enabled: binPayEnabled ? binPayEnabled.checked : false,
      binance_pay_fee_percent: binPayFeePercent ? binPayFeePercent.value.trim() : '1',
      pm_fee_percent: pmFeePercentInput ? pmFeePercentInput.value.trim() : '0',
      payment_verification_provider: paymentVerificationProvider ? paymentVerificationProvider.value : '',
      pabilo_auto_verify_enabled: pabiloAutoVerifyEnabled ? pabiloAutoVerifyEnabled.checked : false,
      pabilo_method: pabiloMethod ? pabiloMethod.value : 'pm',
      pabilo_api_key: pabiloApiKey ? pabiloApiKey.value.trim() : '',
      pabilo_pm_user_bank_id: pabiloPmUserBankId ? pabiloPmUserBankId.value.trim() : '',
      pabilo_binance_user_bank_id: pabiloBinanceUserBankId ? pabiloBinanceUserBankId.value.trim() : '',
      pabilo_base_url: pabiloBaseUrl ? pabiloBaseUrl.value.trim() : '',
      pabilo_default_movement_type: pabiloDefaultMovementType ? pabiloDefaultMovementType.value : '',
      pabilo_timeout_seconds: pabiloTimeoutSeconds ? pabiloTimeoutSeconds.value.trim() : '30',
      pabilo_enforce_method: pabiloEnforceMethod ? pabiloEnforceMethod.checked : true,
      ubii_method: ubiiMethod ? ubiiMethod.value : 'pm',
      ubii_text_field: ubiiTextField ? ubiiTextField.value.trim() : 'texto',
      ubii_amount_regex: ubiiAmountRegex ? ubiiAmountRegex.value.trim() : 'Bs\\.\\s*([\\d\\.,]+)',
      ubii_reference_regex: ubiiReferenceRegex ? ubiiReferenceRegex.value.trim() : 'referencia\\D*(\\d+)',
      ubii_webhook_secret: ubiiWebhookSecret ? ubiiWebhookSecret.value.trim() : ''
    };
    const res = await fetch('/admin/config/payments', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar mÃ©todos de pago');
    }
    return res.json();
  }

  function applyPaymentsData(data) {
    if (!data) return;
    if (pmBank) pmBank.value = data.pm_bank || '';
    if (pmName) pmName.value = data.pm_name || '';
    if (pmPhone) pmPhone.value = data.pm_phone || '';
    if (pmId) pmId.value = data.pm_id || '';
    if (binEmail) binEmail.value = data.binance_email || '';
    if (binPhone) binPhone.value = data.binance_phone || '';
    if (pmImage) { pmImage.value = data.pm_image_path || ''; syncDropdown(pmImage); }
    if (binImage) { binImage.value = data.binance_image_path || ''; syncDropdown(binImage); }
    if (pmQrImage) { pmQrImage.value = data.pm_qr_path || ''; syncDropdown(pmQrImage); }
    if (binQrImage) { binQrImage.value = data.binance_qr_path || ''; syncDropdown(binQrImage); }
    if (binAutoEnabled) {
      binAutoEnabled.checked = (data.binance_auto_enabled === '1' || data.binance_auto_enabled === 1 || data.binance_auto_enabled === true);
      if (binAutoNote) binAutoNote.style.display = binAutoEnabled.checked ? '' : 'none';
    }
    if (binPayEnabled) {
      binPayEnabled.checked = (data.binance_pay_enabled === '1' || data.binance_pay_enabled === 1 || data.binance_pay_enabled === true);
    }
    if (pmFeePercentInput && data.pm_fee_percent !== undefined && data.pm_fee_percent !== null) {
      pmFeePercentInput.value = String(data.pm_fee_percent);
    }
    if (binPayFeePercent && data.binance_pay_fee_percent !== undefined && data.binance_pay_fee_percent !== null) {
      binPayFeePercent.value = String(data.binance_pay_fee_percent);
    }
    if (binPayConfigured && typeof data.binance_pay_configured !== 'undefined') {
      binPayConfigured.textContent = data.binance_pay_configured ? 'credenciales configuradas ✓' : 'faltan credenciales en el servidor';
      binPayConfigured.style.color = data.binance_pay_configured ? '#3ee07f' : '#f87171';
    }
    if (binPayWebhook && data.binance_pay_webhook_path) {
      binPayWebhook.textContent = window.location.origin + data.binance_pay_webhook_path;
    }
    if (paymentVerificationProvider) paymentVerificationProvider.value = (data.payment_verification_provider || '').toLowerCase();
    if (pabiloAutoVerifyEnabled) pabiloAutoVerifyEnabled.checked = (data.pabilo_auto_verify_enabled === '1' || data.pabilo_auto_verify_enabled === 1 || data.pabilo_auto_verify_enabled === true);
    if (pabiloMethod) pabiloMethod.value = (data.pabilo_method || 'pm').toLowerCase() === 'binance' ? 'binance' : 'pm';
    if (pabiloApiKey) pabiloApiKey.value = data.pabilo_api_key || '';
    if (pabiloPmUserBankId) pabiloPmUserBankId.value = data.pabilo_pm_user_bank_id || data.pabilo_user_bank_id || '';
    if (pabiloBinanceUserBankId) pabiloBinanceUserBankId.value = data.pabilo_binance_user_bank_id || '';
    if (pabiloBaseUrl) pabiloBaseUrl.value = data.pabilo_base_url || '';
    if (pabiloDefaultMovementType) pabiloDefaultMovementType.value = data.pabilo_default_movement_type || '';
    if (pabiloTimeoutSeconds) pabiloTimeoutSeconds.value = data.pabilo_timeout_seconds || '30';
    if (pabiloEnforceMethod) pabiloEnforceMethod.checked = !(data.pabilo_enforce_method === '0' || data.pabilo_enforce_method === 0 || data.pabilo_enforce_method === false);
    if (ubiiMethod) ubiiMethod.value = (data.ubii_method || 'pm').toLowerCase() === 'binance' ? 'binance' : 'pm';
    if (ubiiTextField) ubiiTextField.value = data.ubii_text_field || 'texto';
    if (ubiiAmountRegex) ubiiAmountRegex.value = data.ubii_amount_regex || 'Bs\\.\\s*([\\d\\.,]+)';
    if (ubiiReferenceRegex) ubiiReferenceRegex.value = data.ubii_reference_regex || 'referencia\\D*(\\d+)';
    if (ubiiWebhookSecret) ubiiWebhookSecret.value = data.ubii_webhook_secret || '';
    if (ubiiWebhookPath) ubiiWebhookPath.value = data.ubii_webhook_path || '/webhook-ubii';
    showPaymentVerificationProvider((data.payment_verification_provider || '').toLowerCase());
    showPaySection((payMethodSelect && payMethodSelect.value) || activePayMethodView || 'pm');
  }
  // Ensure global symbol exists for any external references
  window.savePayments = savePayments;

  // Save rate
  if (btnSaveRate) {
    btnSaveRate.addEventListener('click', async () => {
      try {
        btnSaveRate.disabled = true;
        await saveRate();
        toast('Tasa guardada');
      } catch (e) {
        toast(e.message || 'No se pudo guardar la tasa');
      } finally {
        btnSaveRate.disabled = false;
      }
    });
  }

  function openDrawer() {
    if (!adminDrawer) return;
    renderMobileTabs();
    adminDrawer.removeAttribute('hidden');
  }
  function closeDrawer() {
    if (!adminDrawer) return;
    adminDrawer.setAttribute('hidden', '');
  }

  if (adminHamburger) {
    adminHamburger.addEventListener('click', openDrawer);
  }
  if (adminDrawer) {
    adminDrawer.addEventListener('click', (e) => {
      if (e.target.classList.contains('drawer-backdrop')) {
        closeDrawer();
      }
    });
  }
  if (adminDrawerTabs) {
    adminDrawerTabs.addEventListener('click', (e) => {
      const btn = e.target.closest('.tab');
      if (!btn) return;
      const target = btn.dataset.target;
      selectTab(target);
      closeDrawer();
    });
  }

  function activateTab(targetSelector) {
    tabs.forEach(btn => btn.classList.remove('active'));
    panels.forEach(panel => { panel.classList.remove('active'); panel.setAttribute('hidden', ''); });

    const target = document.querySelector(targetSelector);
    if (target) {
      target.classList.add('active');
      target.removeAttribute('hidden');
    }

  }

  function loadTabData(target) {
    if (target === '#tab-orders') { fetchOrders(); fetchAffWithdrawalsForOrders(); }
    if (target === '#tab-images') { if (gallery) refreshGallery(); }
    if (target === '#tab-config') {
      fetchSiteName();
      fetchLogo();
      fetchMidBanner();
      fetchThanksImage();
      fetchBgVideo();
      fetchBgImage();
      fetchActiveLoginGame();
      fetchPayments();
      fetchRate();
      fetchMailInfo();
      fetchSessionInfo();
      hideMailAndSessionSections();
    }
    if (target === '#tab-affiliates') {
      fetchAffiliates();
      fetchAffWithdrawals();
      fetchMiniTiers();
      fetchMiniVideos();
      populatePackagesSelect();
      updatePkgSelectEnabled();
    }
    if (target === '#tab-packages') { fetchPackages(); }
    if (target === '#tab-rev-map') { fetchRevMappingData(revStorePackage ? revStorePackage.value : ''); }
    if (target === '#tab-minigames') { refreshMinigames(); }
    if (target === '#tab-gift-codes') { fetchGiftCodes(); }
    if (target === '#tab-stats') { fetchStatsPackages(); fetchGlobalStatsSummary(); }
    if (target === '#tab-smileone') { fetchSmileOneConnections(); }
    if (target === '#tab-rev-verify') { fetchRevVerify(); }
    if (target === '#tab-blocked') { fetchBlocked(); }
  }

  function selectTab(target) {
    if (!target) return;
    tabs.forEach(tab => {
      const isActive = tab.dataset.target === target;
      tab.classList.toggle('active', isActive);
      tab.setAttribute('aria-selected', isActive ? 'true' : 'false');
    });
    activateTab(target);
    if (adminDrawerTabs) {
      adminDrawerTabs.querySelectorAll('.tab').forEach(tab => {
        tab.classList.toggle('active', tab.dataset.target === target);
      });
    }
    loadTabData(target);
  }

  function syncActiveTab(target) {
    if (!target) return;
    tabs.forEach(tab => {
      const isActive = tab.dataset.target === target;
      tab.classList.toggle('active', isActive);
      tab.setAttribute('aria-selected', isActive ? 'true' : 'false');
    });
    activateTab(target);
    if (adminDrawerTabs) {
      adminDrawerTabs.querySelectorAll('.tab').forEach(tab => {
        tab.classList.toggle('active', tab.dataset.target === target);
      });
    }
  }

  // Wire tabs click (if not already wired by server)
  if (tabs && tabs.length) {
    tabs.forEach(btn => {
      btn.addEventListener('click', () => {
        selectTab(btn.dataset.target);
      });
    });
  }

  if (revStorePackage) {
    revStorePackage.addEventListener('change', () => {
      fetchRevMappingData(revStorePackage.value || '');
    });
  }

  if (revMapList) {
    revMapList.addEventListener('change', (event) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      const row = target.closest('.rev-map-row');
      if (!row) return;

      if (target instanceof HTMLSelectElement && target.classList.contains('rev-game-filter')) {
        const catalogSelect = row.querySelector('.rev-catalog-select');
        const remoteCatalog = Array.isArray(revMappingData?.remote_catalog) ? revMappingData.remote_catalog : [];
        const gameName = target.value;
        if (catalogSelect) {
          if (gameName) {
            populateCatalogSelect(catalogSelect, gameName, remoteCatalog);
            catalogSelect.style.display = '';
          } else {
            catalogSelect.style.display = 'none';
            catalogSelect.innerHTML = '<option value="">Manual (sin mapeo automático)</option>';
          }
        }
        // Al cambiar el juego remoto de una fila, esa fila queda pendiente de
        // elegir paquete: no es una orden de desmapear (eso solo lo marca el
        // usuario eligiendo "Manual" o limpiando el filtro de esta fila).
        row.removeAttribute('data-user-cleared');
        if (!gameName) {
          row.setAttribute('data-user-cleared', '1');
          markRevRowDirty(row);
        } else {
          renderRevCatalogMappingInfo(row, catalogSelect ? catalogSelect.value : '');
        }
        // Propagar el filtro de juego SOLO a filas todavía sin mapeo: cada ítem
        // puede apuntar a un juego remoto distinto (ej. FF 100 de un proveedor y
        // las tarjetas de otro), así que nunca se pisa lo ya sincronizado.
        const allRows = revMapList.querySelectorAll('.rev-map-row');
        allRows.forEach((otherRow) => {
          if (otherRow === row) return;
          const otherGameSelect = otherRow.querySelector('.rev-game-filter');
          const otherCatalogSelect = otherRow.querySelector('.rev-catalog-select');
          if (!otherGameSelect || !otherCatalogSelect) return;
          if (otherGameSelect.value === gameName) return; // already same
          const otherIsMapped = !!(otherCatalogSelect.value || otherRow.getAttribute('data-mapped-catalog-id'));
          if (otherIsMapped) return; // ya sincronizada: se respeta su juego remoto
          otherGameSelect.value = gameName;
          if (gameName) {
            populateCatalogSelect(otherCatalogSelect, gameName, remoteCatalog);
            otherCatalogSelect.style.display = '';
          } else {
            otherCatalogSelect.style.display = 'none';
            otherCatalogSelect.innerHTML = '<option value="">Manual (sin mapeo automático)</option>';
          }
          renderRevCatalogMappingInfo(otherRow, otherCatalogSelect.value || '');
        });
        return;
      }

      if (target instanceof HTMLSelectElement && target.classList.contains('rev-catalog-select')) {
        // Elegir "Manual" a mano sí es una orden explícita de quitar el mapeo
        if (target.value) {
          row.removeAttribute('data-user-cleared');
        } else {
          row.setAttribute('data-user-cleared', '1');
        }
        markRevRowDirty(row);
        return;
      }

      if (!(target instanceof HTMLInputElement)) return;
      if (!target.classList.contains('rev-direct-script') && !target.classList.contains('rev-auto-enabled')) return;
      markRevRowDirty(row);
      if (!target.classList.contains('rev-direct-script')) return;
      if (!target.checked) return;
      const autoChk = row.querySelector('.rev-auto-enabled');
      if (autoChk && autoChk instanceof HTMLInputElement) {
        autoChk.checked = true;
      }
    });
  }

  if (btnRevRefresh) {
    btnRevRefresh.addEventListener('click', () => {
      fetchRevMappingData(revStorePackage ? revStorePackage.value : '');
    });
  }

  if (btnRevSync) {
    btnRevSync.addEventListener('click', async () => {
      try {
        btnRevSync.disabled = true;
        const data = await syncRevCatalog();
        const gamesInfo = data.games ? Object.entries(data.games).map(([g, c]) => `${g}: ${c}`).join('\n') : '';
        toast(`Sincronizado: ${data.created || 0} nuevos, ${data.updated || 0} actualizados, ${data.active_in_db || 0} activos en DB\n${gamesInfo}`);
        await fetchRevMappingData(revStorePackage ? revStorePackage.value : '');
      } catch (e) {
        toast(e.message || 'Error al sincronizar');
      } finally {
        btnRevSync.disabled = false;
      }
    });
  }

  if (btnRevImport) {
    btnRevImport.addEventListener('click', async () => {
      const gid = revStorePackage ? revStorePackage.value : '';
      const remote = revImportProduct ? revImportProduct.value : '';
      if (!gid) { toast('Primero elige el juego de InefableStore'); return; }
      if (!remote) { toast('Elige el juego de Revendedores a importar'); return; }
      const destino = revStorePackage.options[revStorePackage.selectedIndex]?.text || 'el juego';
      const origen = revImportProduct.options[revImportProduct.selectedIndex]?.text || 'Revendedores';
      if (!confirm(`¿Importar a "${destino}" los paquetes de ${origen} que aún no tiene?`)) return;
      try {
        btnRevImport.disabled = true;
        const res = await fetch('/admin/revendedores/import-items', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ store_package_id: gid, remote_product_id: remote }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo importar');
        const extra = data.incompatible ? `, ${data.incompatible} omitido(s): piden Zona ID y este juego no` : '';
        toast(`Importados ${data.created || 0} paquete(s), ${data.skipped || 0} ya estaban${extra}. Llegan inactivos: pon el precio de venta y actívalos.`);
        await fetchRevMappingData(gid);
      } catch (e) {
        toast(e.message || 'Error al importar');
      } finally {
        btnRevImport.disabled = false;
      }
    });
  }

  if (btnRevSave) {
    btnRevSave.addEventListener('click', async () => {
      try {
        btnRevSave.disabled = true;
        const data = await saveRevMappings();
        if (data && data.nothing_to_save) {
          toast('No hay cambios que guardar');
          return;
        }
        const saved = data.saved || 0;
        const disabled = data.disabled || 0;
        toast(`Guardado: ${saved} ítem(s) mapeado(s)${disabled ? `, ${disabled} desmapeado(s)` : ''}`);
        await fetchRevMappingData(revStorePackage ? revStorePackage.value : '');
      } catch (e) {
        toast(e.message || 'Error al guardar mapeo');
      } finally {
        btnRevSave.disabled = false;
      }
    });
  }

  // =====================
  // Stats: helpers
  // =====================
  function fmtUSD(n) {
    try { return Number(n || 0).toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 2 }); }
    catch (_) { return `$${n}`; }
  }

  function renderStatsSummary(summary, scopeLabel, titleLabel) {
    if (!statsSummary || !statsTotalAfter) return;
    const statsCommEl = document.getElementById('stats-total-commission');
    const s = summary || {};
    statsSummary.style.display = 'block';
    if (statsSummaryTitle) statsSummaryTitle.textContent = titleLabel || 'Ganancias semanales';
    if (statsSummaryScope) statsSummaryScope.textContent = scopeLabel || 'Resumen global de la semana actual';
    statsTotalAfter.textContent = fmtUSD(s.total_profit_after_affiliates_usd || 0);
    if (statsCommEl) statsCommEl.textContent = fmtUSD(s.total_affiliate_commission_usd || 0);
  }

  async function fetchGlobalStatsSummary() {
    if (!statsSummary || !statsTotalAfter) return;
    try {
      const res = await fetch('/admin/stats/summary?period=weekly');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar resumen global');
      renderStatsSummary(data.summary || {}, 'Resumen global de la semana actual', 'Ganancias semanales');
    } catch (e) {
      renderStatsSummary({}, 'Resumen global de la semana actual', 'Ganancias semanales');
    }
    fetchProfitHistory();
  }

  // ---------- Profit History ----------
  async function fetchProfitHistory() {
    const container = document.getElementById('stats-history-list');
    if (!container) return;
    try {
      const res = await fetch('/admin/stats/history');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'Error');
      const hist = data.history || [];
      if (!hist.length) {
        container.innerHTML = '<div class="empty-state"><p>Sin historial aún.</p></div>';
        return;
      }
      container.innerHTML = '';
      hist.forEach(h => {
        const card = document.createElement('div');
        card.className = 'order-card';
        card.style.marginBottom = '8px';
        card.innerHTML = `
          <div class="order-head" style="display:flex; justify-content:space-between; align-items:center;">
            <div>
              <div class="order-id" style="font-size:13px;">${h.period_start} → ${h.period_end}</div>
              <div class="order-meta">
                <span>Ganancia: <strong style="color:#10b981;">${fmtUSD(h.profit_usd)}</strong></span>
                <span style="margin-left:12px;">Comisiones: <strong style="color:#f59e0b;">${fmtUSD(h.commission_usd)}</strong></span>
              </div>
            </div>
            <button class="btn btn-delete" data-snap-id="${h.id}" title="Eliminar" style="padding:4px 10px; font-size:16px; cursor:pointer;">✕</button>
          </div>
        `;
        card.querySelector('.btn-delete').addEventListener('click', () => deleteProfitSnapshot(h.id));
        container.appendChild(card);
      });
    } catch (e) {
      container.innerHTML = '<div class="empty-state"><p>Error cargando historial.</p></div>';
    }
  }

  async function deleteProfitSnapshot(id) {
    if (!confirm('¿Eliminar este registro del historial?')) return;
    try {
      const res = await fetch(`/admin/stats/history/${id}`, { method: 'DELETE' });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'Error');
      fetchProfitHistory();
    } catch (e) {
      alert(e.message || 'Error al eliminar');
    }
  }

  async function fetchStatsPackages() {
    if (!statsPkgSelect) return;
    try {
      const res = await fetch('/admin/stats/packages');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar paquetes');
      statsPkgSelect.innerHTML = '<option value="">— Selecciona un paquete —</option>';
      (data.packages || []).forEach(p => {
        const opt = document.createElement('option');
        opt.value = String(p.id);
        opt.textContent = `${p.name} (${p.category || '-'})`;
        statsPkgSelect.appendChild(opt);
      });
      if ((data.packages || []).length === 0) {
        if (statsItems) {
          statsItems.innerHTML = '<div class="empty-state"><h3>Sin paquetes</h3><p>Crea paquetes para ver estadísticas.</p></div>';
        }
        if (statsSummary) statsSummary.style.display = 'none';
      }
    } catch (e) {
      if (statsItems) {
        statsItems.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
      }
      if (statsSummary) statsSummary.style.display = 'none';
    }
  }

  async function fetchStatsForPackage(pkgId) {
    if (!statsItems || !pkgId) return;
    statsItems.innerHTML = '<div class="empty-state"><p>Cargando...</p></div>';
    try {
      const res = await fetch(`/admin/stats/package/${pkgId}?period=weekly`);
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar estadísticas');
      const items = data.items || [];
      if (!items.length) {
        statsItems.innerHTML = '<div class="empty-state"><h3>Sin datos</h3><p>Define una ganancia neta para los ítems de este paquete para que aparezcan aquí.</p></div>'; // texto legacy pero funcional
      } else {
        statsItems.innerHTML = '';
        items.forEach(it => {
          const row = document.createElement('div');
          row.className = 'stats-row';
          row.dataset.itemId = String(it.id);
          row.innerHTML = `
            <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; padding:8px 0; border-bottom:1px solid #e2e8f0;">
              <div style="flex:1; min-width:0;">
                <div style="font-weight:600; color:#0f172a; margin-bottom:2px;">${it.title}</div>
                <div style="font-size:12px; color:#64748b; display:flex; flex-wrap:wrap; gap:8px;">
                  <span>Precio web: <strong>${fmtUSD(it.price)}</strong></span>
                  <span>Unidades totales: <strong>${it.qty_total || 0}</strong></span>
                  <span>Sin influencer: <strong>${it.qty_normal || 0}</strong></span>
                  <span>Con influencer: <strong>${it.qty_with_affiliate || 0}</strong></span>
                </div>
              </div>
              <div style="display:flex; flex-direction:column; align-items:flex-end; gap:4px; min-width:190px;">
                <label style="font-size:12px; color:#475569;">Costo por unidad (USD)</label>
                <input type="number" step="0.01" min="0" class="stats-profit-input" value="${Number(it.cost_unit_usd || 0).toFixed(2)}" style="width:120px; padding:4px 6px; border:1px solid #cbd5e1; border-radius:4px;" />
                <div style="font-size:11px; color:#ffffff;">Ganancia estándar/unidad: <strong>Con descuento: ${fmtUSD(it.profit_unit_real_avg_usd || 0)}</strong> · <strong>Sin descuento: ${fmtUSD(it.profit_unit_std_usd || 0)}</strong></div>
                <div style="font-size:12px; color:#ffffff;">Ganancia total (semana actual): <strong>${fmtUSD(it.total_profit_net_usd || 0)}</strong></div>
              </div>
            </div>
          `;
          statsItems.appendChild(row);
        });
      }
      const pkgName = ((data.package || {}).name || '').trim();
      const scope = pkgName ? `Resumen semanal de ${pkgName}` : 'Resumen del paquete en la semana actual';
      renderStatsSummary(data.summary || {}, scope, 'Ganancias del paquete');
    } catch (e) {
      statsItems.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
      renderStatsSummary({}, 'Resumen del paquete en la semana actual', 'Ganancias del paquete');
    }
  }

  async function saveItemNetProfit(itemId, value) {
    // Enviar costo por unidad en USD; el backend lo guarda en la columna profit_net_usd
    const payload = { cost_unit_usd: value };
    const res = await fetch(`/admin/package/item/${itemId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      let msg = 'No se pudo guardar la ganancia';
      try { const d = await res.json(); msg = d.error || msg; } catch (_) {}
      throw new Error(msg);
    }
  }

  if (statsPkgSelect) {
    statsPkgSelect.addEventListener('change', () => {
      const val = statsPkgSelect.value || '';
      if (!val) {
        if (statsItems) {
          statsItems.innerHTML = '<div class="empty-state"><h3>Sin datos</h3><p>Selecciona un paquete para ver sus estadísticas.</p></div>';
        }
        // Mantener siempre visible el resumen global
        fetchGlobalStatsSummary();
        return;
      }
      fetchStatsForPackage(val);
    });
  }

  if (btnStatsSaveAll) {
    btnStatsSaveAll.addEventListener('click', async () => {
      if (!statsItems) return;
      const cards = statsItems.querySelectorAll('.stats-row');
      if (!cards || !cards.length) {
        toast && toast('No hay ítems para guardar');
        return;
      }
      try {
        btnStatsSaveAll.disabled = true;
        const tasks = [];
        cards.forEach(card => {
          const itemId = card.dataset.itemId;
          const input = card.querySelector('.stats-profit-input');
          if (!itemId || !input) return;
          let val = parseFloat(input.value || '0');
          if (Number.isNaN(val) || val < 0) val = 0;
          tasks.push(saveItemNetProfit(itemId, val));
        });
        if (tasks.length === 0) {
          toast && toast('No hay cambios para guardar');
        } else {
          await Promise.all(tasks);
          toast && toast('Ganancias guardadas');
          if (statsPkgSelect && statsPkgSelect.value) {
            await fetchStatsForPackage(statsPkgSelect.value);
          }
          // Actualizar resumen global después de guardar
          fetchGlobalStatsSummary();
        }
      } catch (err) {
        toast && toast(err.message || 'Error');
      } finally {
        btnStatsSaveAll.disabled = false;
      }
    });
  }

  // =====================
  // Config: site name get/set
  // =====================
  async function fetchSiteName() {
    try {
      const res = await fetch('/admin/config/site_name');
      const data = await res.json();
      if (inputSiteName && data && data.ok) {
        inputSiteName.value = data.site_name || 'InefableStore';
      }
      window.fetchSiteName = fetchSiteName;
    } catch (_) { /* ignore */ }
  }

  async function saveSiteName() {
    if (!inputSiteName) return;
    const site_name = inputSiteName.value.trim();
    if (!site_name) {
      throw new Error('El nombre del sitio no puede estar vacío');
    }
    const res = await fetch('/admin/config/site_name', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ site_name })
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar');
    }
    return res.json();
  }

  // =====================
  // Config: logo get/set
  // =====================
  async function fetchLogo() {
    try {
      const res = await fetch('/admin/config/logo');
      const data = await res.json();
      if (inputLogo) {
        inputLogo.value = data.logo_path || '';
        syncDropdown(inputLogo);
      }
window.fetchLogo = fetchLogo;
    } catch (_) { /* ignore */ }
  }

  async function saveLogo() {
    if (!inputLogo) return;
    const logo_path = inputLogo.value.trim();
    const res = await fetch('/admin/config/logo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ logo_path })
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar');
    }
    return res.json();
  }

  if (btnSaveSiteName) {
    btnSaveSiteName.addEventListener('click', async () => {
      try {
        btnSaveSiteName.disabled = true;
        await saveSiteName();
        toast('Nombre del sitio guardado');
      } catch (e) {
        toast(e.message);
      } finally {
        btnSaveSiteName.disabled = false;
      }
    });
  }

  if (btnSaveLogo) {
    btnSaveLogo.addEventListener('click', async () => {
      try {
        btnSaveLogo.disabled = true;
        await saveLogo();
        toast('Logo guardado');
      } catch (e) {
        toast(e.message);
      } finally {
        btnSaveLogo.disabled = false;
      }
    });
  }

  // Initial state
  const active = document.querySelector('#adminTabs .tab.active');
    if (active) selectTab(active.dataset.target);
  // Do not select a payment method by default on load
  showPaySection();
  // Always hide mail/session blocks (fallback)
  hideMailAndSessionSections();

  // Wire mail test button
  if (btnMailTest) btnMailTest.addEventListener('click', sendMailTest);
  if (btnMailSave) btnMailSave.addEventListener('click', saveMailDestination);

  // Wire save active login game
  if (btnSaveActiveLoginGame) {
    btnSaveActiveLoginGame.addEventListener('click', async () => {
      try {
        btnSaveActiveLoginGame.disabled = true;
        const resp = await saveActiveLoginGame();
        if (resp && resp.ok) {
          toast('Juego activo guardado');
          await fetchActiveLoginGame();
        } else {
          toast('Guardado, pero respuesta inesperada');
        }
      } catch (e) {
        toast(e.message || 'No se pudo guardar');
      } finally {
        btnSaveActiveLoginGame.disabled = false;
      }
    });
  }

  // =====================
  // Config: Blood Strike package ID (Smile.One verification)
  // =====================
  const inputBsPackageId = document.getElementById('bs-package-id');
  const inputBsServerId = document.getElementById('bs-server-id');
  const btnSaveBsPackageId = document.getElementById('btn-save-bs-package-id');

  async function fetchBsPackageId() {
    try {
      const [res1, res2] = await Promise.all([
        fetch('/admin/config/bs_package_id'),
        fetch('/admin/config/bs_server_id')
      ]);
      const data1 = await res1.json();
      const data2 = await res2.json();
      if (res1.ok && data1 && data1.ok && inputBsPackageId) {
        inputBsPackageId.value = data1.bs_package_id || '';
      }
      if (res2.ok && data2 && data2.ok && inputBsServerId) {
        inputBsServerId.value = data2.bs_server_id || '';
      }
    } catch (_) { /* ignore */ }
  }

  async function saveBsPackageId() {
    const pkgVal = inputBsPackageId ? String(inputBsPackageId.value || '').trim() : '';
    const srvVal = inputBsServerId ? String(inputBsServerId.value || '').trim() : '';
    await Promise.all([
      fetch('/admin/config/bs_package_id', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ bs_package_id: pkgVal })
      }),
      fetch('/admin/config/bs_server_id', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ bs_server_id: srvVal })
      })
    ]);
  }

  if (btnSaveBsPackageId) {
    btnSaveBsPackageId.addEventListener('click', async () => {
      try {
        btnSaveBsPackageId.disabled = true;
        await saveBsPackageId();
        toast('ID de paquete Blood Strike guardado');
      } catch (e) {
        toast(e.message || 'Error');
      } finally {
        btnSaveBsPackageId.disabled = false;
      }
    });
  }

  fetchBsPackageId();

  // =====================
  // Images: upload + list
  // =====================
  // Lightweight toast notifications
  function ensureToastHost() {
    let host = document.getElementById('toast-host');
    if (!host) {
      host = document.createElement('div');
      host.id = 'toast-host';
      host.style.position = 'fixed';
      host.style.right = '12px';
      host.style.bottom = '12px';
      host.style.display = 'grid';
      host.style.gap = '8px';
      host.style.zIndex = '9999';
      document.body.appendChild(host);
    }
    return host;
  }
  function toast(msg, type = 'info') {
    console.log(msg);
    const host = ensureToastHost();
    const el = document.createElement('div');
    el.textContent = String(msg || '').slice(0, 300);
    el.style.maxWidth = '320px';
    el.style.padding = '10px 12px';
    el.style.borderRadius = '10px';
    el.style.fontWeight = '700';
    el.style.boxShadow = '0 6px 18px rgba(0,0,0,0.25)';
    el.style.border = '1px solid';
    el.style.background = type === 'error' ? 'rgba(239,68,68,0.15)' : type === 'success' ? 'rgba(14,165,233,0.15)' : 'rgba(2,6,23,0.7)';
    el.style.color = type === 'error' ? '#fecaca' : type === 'success' ? '#bae6fd' : '#e5e7eb';
    el.style.borderColor = type === 'error' ? 'rgba(239,68,68,0.35)' : type === 'success' ? 'rgba(14,165,233,0.35)' : 'rgba(148,163,184,0.35)';
    host.appendChild(el);
    setTimeout(() => { el.remove(); }, 3500);
  }

  async function fetchImages() {
    const res = await fetch('/admin/images/list');
    if (!res.ok) throw new Error('No se pudo listar imÃ¡genes');
    return res.json();
  }

  function renderGallery(items) {
    if (!gallery || !tpl) return;
    gallery.innerHTML = '';
    // reset index
    imgIndex.byPath.clear();
    imgIndex.byTitle.clear();
    if (!items || items.length === 0) {
      gallery.innerHTML = '<div class="empty-state"><h3>Sin imÃ¡genes</h3><p>Sube imÃ¡genes para usarlas en el sitio.</p></div>';
      return;
    }
    items.forEach(img => {
      const node = tpl.content.cloneNode(true);
      const card = node.querySelector('.image-card');
      const thumb = node.querySelector('.thumb');
      const title = node.querySelector('.title');
      const path = node.querySelector('.path');
      const delBtn = node.querySelector('.btn-del');
      const delOv = node.querySelector('.btn-del-ov');
      if (thumb) thumb.src = img.path;
      if (title) title.textContent = img.title || '';
      if (path) path.textContent = img.path || '';
      const idStr = String(img.id);
      // index
      if (img.path) imgIndex.byPath.set(String(img.path), idStr);
      if (img.title) imgIndex.byTitle.set(String(img.title), idStr);
      if (card) { card.dataset.id = idStr; }
      if (delBtn) { delBtn.dataset.id = idStr; }
      if (delOv) { delOv.dataset.id = idStr; }
      if (title && title.setAttribute) { title.setAttribute('data-id', idStr); }
      if (path && path.setAttribute) { path.setAttribute('data-id', idStr); }
      const wrap = node.querySelector('.thumb-wrap');
      if (wrap && wrap.setAttribute) { wrap.setAttribute('data-id', idStr); }
      if (card) {
        // Extra attributes for robustness and debugging
        card.setAttribute('data-image-id', idStr);
        const meta = node.querySelector('.meta');
        if (meta && !meta.querySelector('.img-id')) {
          const sm = document.createElement('small');
          sm.className = 'img-id';
          sm.textContent = `ID: ${idStr}`;
          sm.style.display = 'block';
          sm.style.color = '#64748b';
          sm.style.marginTop = '2px';
          meta.insertBefore(sm, meta.firstChild);
        }
      }
      if (delBtn) {
        // Direct listener as a fallback in case delegation is interfered with
        delBtn.addEventListener('click', async (e) => {
          e.preventDefault();
          const id = delBtn.dataset.id || (card && card.dataset.id);
          console.log('[images] direct btn-del click', { id });
          await deleteImage(card, id, delBtn);
        });
      }
      if (delOv) {
        delOv.addEventListener('click', async (e) => {
          e.preventDefault();
          e.stopPropagation();
          const id = delOv.dataset.id || (card && card.dataset.id);
          console.log('[images] direct btn-del-ov click', { id });
          await deleteImage(card, id, delOv);
        });
      }
      gallery.appendChild(node);
    });
  }

  async function deleteImage(card, id, buttonEl) {
    try {
      // Primary: delete by path (more reliable in this UI)
      const pElPrimary = card && card.querySelector && card.querySelector('.path');
      const cardPathPrimary = pElPrimary && (pElPrimary.textContent || '').trim();
      if (cardPathPrimary) {
        try {
          console.log('[images] delete_by_path', { path: cardPathPrimary });
          const resP = await fetch('/admin/images/delete_by_path', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: cardPathPrimary })
          });
          const dP = await resP.json().catch(()=>({}));
          if (resP.ok && dP && dP.ok) {
            if (card) card.remove();
            await refreshGallery();
            toast('Imagen eliminada', 'success');
            return;
          }
        } catch (_) { /* ignore */ }
      }
      // Fallback: try ID-based deletion
      // Resolve missing ID by matching metadata if not provided
      if (!id) {
        try {
          const pEl = card && card.querySelector && card.querySelector('.path');
          const tEl = card && card.querySelector && card.querySelector('.title');
          const cardPath = pEl && (pEl.textContent || '').trim();
          const cardTitle = tEl && (tEl.textContent || '').trim();
          if (cardPath && imgIndex.byPath.has(cardPath)) id = imgIndex.byPath.get(cardPath);
          if (!id && cardTitle && imgIndex.byTitle.has(cardTitle)) id = imgIndex.byTitle.get(cardTitle);
          if (!id) {
            const imgEl = card && card.querySelector && card.querySelector('img.thumb');
            const src = imgEl && imgEl.src;
            if (src) {
              for (const [p, v] of imgIndex.byPath.entries()) { if (src.endsWith(p)) { id = v; break; } }
            }
          }
          if (!id) {
            const resList = await fetch('/admin/images/list');
            const list = await resList.json();
            const hit = (list || []).find(x => (cardPath && x.path === cardPath) || (cardTitle && x.title === cardTitle) || (card && card.querySelector('img.thumb') && (card.querySelector('img.thumb').src || '').endsWith(x.path)));
            if (hit) { id = String(hit.id); if (card && card.setAttribute) card.setAttribute('data-id', id); }
          }
          if (!id) {
            const idLabel = card && card.querySelector && card.querySelector('.img-id');
            if (idLabel && idLabel.textContent) { const m = idLabel.textContent.match(/ID:\s*(\d+)/i); if (m) { id = m[1]; if (card && card.setAttribute) card.setAttribute('data-id', id); } }
          }
        } catch (_) { /* ignore */ }
      }
      if (!id) { console.warn('[images] cannot resolve id for delete'); toast('No se pudo resolver la imagen', 'error'); return; }
      // For overlay button, skip confirm to avoid blocked dialogs on some setups
      if (!(buttonEl && buttonEl.classList && buttonEl.classList.contains('btn-del-ov'))) {
        const ok = true;
        if (!ok) return;
      }
      if (buttonEl) buttonEl.disabled = true;
      console.log('[images] sending delete', { id });
      let res = await fetch(`/admin/images/${id}`, { method: 'DELETE' });
      if (!res.ok) {
        // fallback via POST (some hosts block DELETE)
        res = await fetch(`/admin/images/${id}/delete`, { method: 'POST' });
      }
      if (!res.ok) {
        let msg = 'No se pudo eliminar';
        try { const d = await res.json(); msg = d.error || msg; } catch(_) { /* ignore */ }
        throw new Error(msg);
      }
      if (card) card.remove();
      await refreshGallery();
      toast('Imagen eliminada', 'success');
    } catch (err) {
      toast(err.message || 'Error al eliminar', 'error');
    } finally {
      if (buttonEl) buttonEl.disabled = false;
    }
  }

  async function refreshGallery() {
  const data = await fetchImages().catch(() => null);
  if (!data) {
    if (gallery) gallery.innerHTML = `<div class="empty-state"><p>Error</p></div>`;
    return;
  }
  renderGallery(data);
}
window.refreshGallery = refreshGallery;
window.refreshGallery = refreshGallery;

  async function uploadImage(file) {
    console.log('[images] uploadImage called for:', file.name);
    const fd = new FormData();
    fd.append('image', file);
    const res = await fetch('/admin/images/upload', { method: 'POST', body: fd });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo subir');
    console.log('[images] uploadImage completed for:', file.name);
    return data.image;
  }

  if (btnUpload && fileInput) {
    let lastOpenAt = 0;
    let lastFilesSig = '';
    let isUploading = false;

    const openPicker = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const now = Date.now();
      if (now - lastOpenAt < 800 || isUploading) {
        console.log('[images] picker suppressed (debounce/busy)');
        return;
      }
      lastOpenAt = now;
      btnUpload.disabled = true; // avoid double-open by extra clicks
      console.log('[images] opening file picker');
      fileInput.click();
      // Re-enable shortly in case user cancels dialog
      setTimeout(() => { btnUpload.disabled = false; }, 1000);
    };

    btnUpload.addEventListener('click', openPicker);

    const onFileChange = async () => {
      console.log('[images] onFileChange triggered, files:', fileInput.files?.length || 0, 'processingChange:', processingChange, 'isUploading:', isUploading);
      if (isUploading) { console.log('[images] change ignored: upload in progress'); return; }
      // Prevent multiple executions with a flag
      if (processingChange) { console.log('[images] change ignored: already processing'); return; }
      processingChange = true;
      console.log('[images] starting processing, setting processingChange=true');
      const files = Array.from(fileInput.files || []);
      const sig = files.map(f => `${f.name}|${f.size}|${f.lastModified}`).join(',');
      if (sig && sig === lastFilesSig) {
        console.log('[images] duplicate change ignored (same selection)');
        fileInput.value = '';
        processingChange = false;
        return;
      }
      lastFilesSig = sig;
      if (!files.length) {
        processingChange = false;
        return;
      }
      try {
        isUploading = true;
        btnUpload.disabled = true;
        const seen = new Set();
        const unique = files.filter(f => {
          const s = `${f.name}|${f.size}|${f.lastModified}`;
          if (seen.has(s)) return false;
          seen.add(s);
          return true;
        });
        for (let i = 0; i < unique.length; i++) {
          const f = unique[i];
          if (!f) continue;
          console.log(`[images] loop iteration ${i+1}/${unique.length} for ${f.name}`);
          toast(`Subiendo ${i+1}/${unique.length}: ${f.name}`);
          await uploadImage(f);
        }
        await refreshGallery();
        toast(`Se subieron ${unique.length} archivo(s)`, 'success');
      } catch (e) {
        toast(e.message || 'Error al subir', 'error');
      } finally {
        console.log('[images] entering finally block, resetting processingChange');
        btnUpload.disabled = false;
        fileInput.value = '';
        isUploading = false;
        processingChange = false;
        console.log('[images] processingChange reset to false');
        setTimeout(() => { lastOpenAt = 0; lastFilesSig = ''; }, 200);
      }
    };

    // Attach once at init
    fileInput.addEventListener('change', onFileChange);
  }

  if (btnRefresh) {
    btnRefresh.addEventListener('click', () => window.refreshGallery && window.refreshGallery());
  }

  if (gallery) {
    gallery.addEventListener('click', async (e) => {
      const btnCopy = e.target.closest('.btn-copy');
      const btnDel = e.target.closest('.btn-del');
      const btnDelOv = e.target.closest('.btn-del-ov');
      const card = e.target.closest('.image-card') || e.target.closest('[data-id]');
      if (!card) return;
      const withId = e.target.closest('[data-id]');
      const id = (btnDel && btnDel.dataset.id) || (btnDelOv && btnDelOv.dataset.id) || (withId && withId.getAttribute('data-id')) || card.getAttribute('data-id');
      const pathEl = card.querySelector('.path');
      if (btnCopy && pathEl) {
        try { await navigator.clipboard.writeText(pathEl.textContent || ''); toast('Copiado', 'success'); } catch (_) { toast('No se pudo copiar', 'error'); }
      }
      if (btnDel || btnDelOv) {
        console.log('[images] delegated btn-del click', { id });
        await deleteImage(card, id, (btnDel || btnDelOv));
      }
    });
  }

  // Si la pestaÃƒÆ’Ã‚Â±a de ImÃƒÆ’Ã‚Â¡genes ya estÃƒÆ’Ã‚Â¡ activa al cargar, refrescar
  if (document.querySelector('#tab-images.active')) {
    refreshGallery();
  }

  // DelegaciÃƒÆ’Ã‚Â³n global (respaldo) para botones de imÃƒÆ’Ã‚Â¡genes
  document.body.addEventListener('click', async (e) => {
    const del = e.target.closest('.btn-del');
    const delOv = e.target.closest('.btn-del-ov');
    const copy = e.target.closest('.btn-copy');
    if (!del && !delOv && !copy) return;
    const idHost = e.target.closest('[data-id]');
    const card = e.target.closest('.image-card') || idHost;
    const id = (del && del.dataset.id) || (delOv && delOv.dataset.id) || (idHost && idHost.getAttribute('data-id')) || (card && card.getAttribute('data-id'));
    if (copy && card) {
      const pathEl = card.querySelector('.path');
      if (pathEl) {
        try { await navigator.clipboard.writeText(pathEl.textContent || ''); toast('Copiado', 'success'); } catch (_) { toast('No se pudo copiar', 'error'); }
      }
    }
    if (del || delOv) {
      console.log('[images] body delegated btn-del click', { id });
      await deleteImage(card, id, (del || delOv));
    }
  });

  // Capturing listener as last resort to catch clicks before others cancel them
  document.addEventListener('click', async (e) => {
    const del = e.target.closest && e.target.closest('.btn-del');
    const delOv = e.target.closest && e.target.closest('.btn-del-ov');
    if (!del && !delOv) return;
    const idHost = e.target.closest && e.target.closest('[data-id]');
    const card = e.target.closest('.image-card') || idHost;
    const id = (del && del.dataset.id) || (delOv && delOv.dataset.id) || (idHost && idHost.getAttribute('data-id')) || (card && card.getAttribute('data-id'));
    console.log('[images] CAPTURE btn-del click', { id, target: e.target && e.target.className });
    e.preventDefault();
    await deleteImage(card, id, (del || delOv));
  }, true);

  // =====================
  // Affiliates: list + CRUD
  // =====================
  async function populatePackagesSelect() {
    if (!affPkgSelect) return;
    try {
      // Get all packages (both categories)
      const res = await fetch('/store/packages');
      const data = await res.json();
      const pkgs = (data && data.packages) || [];
      if (affPkgSelect) {
        const keep = affPkgSelect.querySelector('option[value=""]');
        affPkgSelect.innerHTML = '';
        if (keep) { keep.selected = true; affPkgSelect.appendChild(keep); }
        pkgs.forEach(p => {
          const opt = document.createElement('option');
          opt.value = String(p.id);
          opt.textContent = `${p.name || 'Paquete'} (ID ${p.id})`;
          affPkgSelect.appendChild(opt);
        });
      }
    } catch (_) {
      // keep minimal options
    }
  }

  function updatePkgSelectEnabled() {
    if (!affScope || !affPkgSelect) return;
    const need = (affScope.value === 'package');
    affPkgSelect.disabled = !need;
    if (!need) affPkgSelect.value = '';
  }
  if (affScope) affScope.addEventListener('change', updatePkgSelectEnabled);
  async function fetchAffiliates() {
    try {
      const res = await fetch('/admin/special/users');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar afiliados');
      renderAffiliates(data.users || []);
    } catch (e) {
      if (affList) affList.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
    }
  }

    function renderAffiliates(items) {
    if (!affList) return;
    affList.innerHTML = '';
    if (!items || items.length === 0) {
      affList.innerHTML = '<div class="empty-state"><h3>Sin afiliados</h3><p>Crea uno nuevo para comenzar.</p></div>';
      return;
    }
    const fmtUSD = (n) => {
      try { return Number(n||0).toLocaleString('en-US', { style:'currency', currency:'USD', maximumFractionDigits: 2 }); } catch(_) { return `$${n}`; }
    };
    items.forEach(u => {
      // <details> en vez de <div>: la fila se queda cerrada (solo correo y
      // saldo) y el click del navegador se encarga de desplegar el resto,
      // sin JS extra para el toggle.
      const card = document.createElement('details');
      card.className = 'aff-card aff-row';
      const isMini = (u.kind === 'mini');
      const profStatus = u.status || 'approved';
      const isPending = (profStatus === 'pending');
      if (isMini) card.classList.add('aff-card--mini');
      if (isPending) card.classList.add('aff-card--pending');
      // Pending profiles show their review state; the rest show their on/off switch
      const statusCls = isPending ? 'aff-status--pending' : (profStatus === 'rejected' ? 'aff-status--inactive' : (u.active ? 'aff-status--active' : 'aff-status--inactive'));
      const statusTxt = isPending ? 'Por aprobar' : (profStatus === 'rejected' ? 'Rechazado' : (u.active ? 'Activo' : 'Inactivo'));
      const scopeTxt = u.scope === 'package' ? `Juego #${u.scope_package_id || '?'}` : 'Todos';
      const channelCell = u.channel_url
        ? `<div class="aff-meta-item"><span class="aff-meta-label">Canal</span><a class="aff-meta-value aff-meta-link" href="${encodeURI(u.channel_url)}" target="_blank" rel="noopener noreferrer">Ver canal</a></div>`
        : '';
      const rankTxt = u.rank_current ? u.rank_current.name : 'Sin rango';
      const nextTxt = u.rank_next ? `faltan ${u.rank_uses_to_next} para ${u.rank_next.name}` : 'rango m\u00e1ximo';
      const miniCells = isMini ? `
          <div class="aff-meta-item"><span class="aff-meta-label">Usos del c\u00f3digo</span><span class="aff-meta-value">${u.code_uses || 0}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Rango</span><span class="aff-meta-value">${escAttr(rankTxt)}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Bonos pagados</span><span class="aff-meta-value">${fmtUSD(u.bonus_usd)}</span></div>
          ${channelCell}` : '';
      // Ranks the mini already unlocked but has not been paid for
      const unpaidRanks = (isMini && !isPending) ? (u.ranks_unpaid || []) : [];
      const rankBlock = (isMini && !isPending) ? `
        <div class="aff-rank-row">
          <span class="aff-rank-hint">Rango: <strong>${escAttr(rankTxt)}</strong> \u00b7 ${escAttr(nextTxt)}</span>
          ${unpaidRanks.map(r => `<button class="btn primary btn-aff-rank" data-id="${u.id}" data-rank="${escAttr(r.name)}" data-bonus="${r.bonus}" type="button">Pagar ${escAttr(r.name)} (${fmtUSD(r.bonus)})</button>`).join('')}
        </div>` : '';
      // Accept/reject panel for a self-registered profile awaiting review
      const reviewBlock = isPending ? `
        <div class="aff-review">
          <div class="aff-review-title">Definir condiciones y decidir</div>
          <div class="aff-edit-grid aff-edit-grid--3">
            <div class="aff-edit-field"><label>Descuento al usuario %</label><input class="aff-rev-discount" type="number" step="0.1" min="0" max="100" value="${u.discount_percent || 0}" /></div>
            <div class="aff-edit-field"><label>Comisi\u00f3n del mini %</label><input class="aff-rev-commission" type="number" step="0.1" min="0" max="100" value="${u.commission_percent || 5}" /></div>
            <div class="aff-edit-field"><label>Bono inicial (USD)</label><input class="aff-rev-bonus" type="number" step="0.01" min="0" value="0" /></div>
          </div>
          <div class="aff-review-actions">
            <button class="btn primary btn-aff-approve" data-id="${u.id}" type="button">Aceptar perfil</button>
            <button class="btn btn-aff-reject" data-id="${u.id}" type="button">Rechazar</button>
          </div>
        </div>` : '';
      // Quick bonus for an already active mini
      const bonusBlock = (isMini && !isPending) ? `
        <div class="aff-bonus-row">
          <input class="aff-bonus-amount" type="number" step="0.01" min="0" placeholder="Bono USD" />
          <button class="btn btn-aff-bonus" data-id="${u.id}" type="button">Dar bono</button>
        </div>` : '';
      card.innerHTML = `
        <summary class="aff-row-summary">
          <span class="aff-row-badges">
            ${isMini ? '<span class="aff-status aff-status--mini">Mini</span>' : ''}
            <span class="aff-status ${statusCls}">${statusTxt}</span>
            ${u.videos_pending ? `<span class="aff-status aff-status--pending">${u.videos_pending} video(s)</span>` : ''}
          </span>
          <span class="aff-row-email">${u.email || '-'}</span>
          <span class="aff-row-balance">${fmtUSD(u.balance)}</span>
        </summary>
        <div class="aff-row-body">
          <div class="aff-card-head">
            <div class="aff-card-info">
              <div class="aff-card-name">${u.name || 'Sin nombre'}</div>
            </div>
          </div>
          <div class="aff-card-meta">
            <div class="aff-meta-item"><span class="aff-meta-label">C\u00f3digo</span><span class="aff-meta-value">${u.code}</span></div>
            ${u.secondary_code ? `<div class="aff-meta-item"><span class="aff-meta-label">Adicional</span><span class="aff-meta-value">${u.secondary_code}</span></div>` : ''}
            <div class="aff-meta-item"><span class="aff-meta-label">Alcance</span><span class="aff-meta-value">${scopeTxt}</span></div>
            <div class="aff-meta-item"><span class="aff-meta-label">Descuento</span><span class="aff-meta-value">${u.discount_percent || 0}%</span></div>
            <div class="aff-meta-item"><span class="aff-meta-label">Comisi\u00f3n</span><span class="aff-meta-value">${u.commission_percent || 0}%</span></div>
            ${miniCells}
          </div>
          ${reviewBlock}
          ${rankBlock}
          ${bonusBlock}
          <div class="aff-edit-body">
            <div class="aff-edit-grid">
              <div class="aff-edit-field"><label>Nombre</label><input class="aff-edit-name" type="text" value="${u.name || ''}" /></div>
              <div class="aff-edit-field"><label>Email</label><input class="aff-edit-email" type="email" value="${u.email || ''}" /></div>
              <div class="aff-edit-field"><label>C\u00f3digo</label><input class="aff-edit-code" type="text" value="${u.code || ''}" /></div>
              <div class="aff-edit-field"><label>C\u00f3digo adicional</label><input class="aff-edit-secondary-code" type="text" value="${u.secondary_code || ''}" /></div>
              <div class="aff-edit-field"><label>Nueva contrase\u00f1a</label><input class="aff-edit-pass" type="password" value="" placeholder="Dejar vac\u00edo para no cambiar" /></div>
              <div class="aff-edit-field"><label>Saldo (USD)</label><input class="aff-edit-balance" type="number" step="0.01" min="0" value="${u.balance || 0}" /></div>
              <div class="aff-edit-field"><label>Link del canal</label><input class="aff-edit-channel" type="url" value="${(u.channel_url || '').replace(/"/g, '&quot;')}" placeholder="https://..." /></div>
            </div>
            <div class="aff-edit-grid aff-edit-grid--2">
              <div class="aff-edit-field"><label>Descuento al usuario %</label><input class="aff-edit-discount" type="number" step="0.1" min="0" max="100" value="${u.discount_percent || 0}" /></div>
              <div class="aff-edit-field"><label>Ganancia afiliado %</label><input class="aff-edit-commission" type="number" step="0.1" min="0" max="100" value="${u.commission_percent || 0}" /></div>
            </div>
            <div class="aff-edit-grid aff-edit-grid--3">
              <div class="aff-edit-field"><label>Alcance</label>
                <select class="aff-edit-scope">
                  <option value="all" ${u.scope !== 'package' ? 'selected' : ''}>Todos</option>
                  <option value="package" ${u.scope === 'package' ? 'selected' : ''}>Solo juego</option>
                </select>
              </div>
              <div class="aff-edit-field"><label>ID Juego</label><input class="aff-edit-pkgid" type="number" min="1" value="${u.scope_package_id || ''}" placeholder="Si aplica" /></div>
              <div class="aff-edit-field aff-edit-field--check"><label>Activo</label><label class="aff-toggle"><input class="aff-edit-active" type="checkbox" ${u.active ? 'checked' : ''} /><span class="aff-toggle-label">${u.active ? 'S\u00ed' : 'No'}</span></label></div>
            </div>
            <div class="aff-edit-actions">
              <button class="btn primary btn-aff-save" data-id="${u.id}" type="button">Guardar</button>
              <button class="btn btn-aff-del" data-id="${u.id}" type="button">Eliminar</button>
            </div>
          </div>
        </div>
      `;
      affList.appendChild(card);
    });
  }

  async function createAffiliate() {
    const payload = {
      name: (affName && affName.value.trim()) || '',
      email: (affEmail && affEmail.value.trim()) || '',
      code: (affCode && affCode.value.trim()) || '',
      secondary_code: (affSecondaryCode && affSecondaryCode.value.trim()) || '',
      password: (affPass && affPass.value) || '',
      discount_percent: (affDiscount && parseFloat(affDiscount.value || '0')) || 0,
      commission_percent: (affCommission && parseFloat(affCommission.value || '0')) || 0,
      scope: (affScope && affScope.value) || 'all',
      scope_package_id: (affPkgSelect && affPkgSelect.value ? parseInt(affPkgSelect.value, 10) : null),
      balance: (affBalance && parseFloat(affBalance.value || '0')) || 0,
      active: affActive ? !!affActive.checked : true
    };
    if (!payload.code) { toast('CÃƒÆ’Ã‚Â³digo requerido'); return; }
    const res = await fetch('/admin/special/users', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    if (!res.ok) {
      const txt = await res.text(); throw new Error(txt || 'No se pudo crear afiliado');
    }
    return res.json();
  }

  if (btnAffCreate) {
    btnAffCreate.addEventListener('click', async () => {
      try {
        btnAffCreate.disabled = true;
        await createAffiliate();
        toast('Afiliado creado');
        if (affName) affName.value = '';
        if (affEmail) affEmail.value = '';
        if (affCode) affCode.value = '';
        if (affSecondaryCode) affSecondaryCode.value = '';
        if (affPass) affPass.value = '';
        if (affDiscount) affDiscount.value = '';
        if (affCommission) affCommission.value = '';
        if (affScope) affScope.value = 'all';
        if (affPkgSelect) affPkgSelect.value = '';
        if (affBalance) affBalance.value = '0';
        if (affActive) affActive.checked = true;
        const createDetails = btnAffCreate.closest('details.aff-create-card');
        if (createDetails) createDetails.open = false;
        await fetchAffiliates();
      } catch (e) {
        toast(e.message || 'Error');
      } finally {
        btnAffCreate.disabled = false;
      }
    });
  }
  // =====================
  // Mini influencer reward tiers (reference table, payout stays manual)
  // =====================
  function addTierRow(t) {
    if (!tierViewRows) return;
    const row = document.createElement('div');
    row.className = 'tier-row';
    row.innerHTML = `
      <input class="tier-min" type="number" min="0" step="1" value="${t && t.min != null ? t.min : ''}" placeholder="1000" />
      <input class="tier-max" type="number" min="0" step="1" value="${t && t.max != null ? t.max : ''}" placeholder="o más" />
      <input class="tier-reward" type="number" min="0" step="0.01" value="${t && t.reward != null ? t.reward : ''}" placeholder="0.00" />
      <button class="tier-del" type="button" title="Quitar">✕</button>
    `;
    tierViewRows.appendChild(row);
  }

  function addRankRow(r) {
    if (!tierRankRows) return;
    const row = document.createElement('div');
    row.className = 'tier-row';
    row.innerHTML = `
      <input class="rank-name" type="text" value="${escAttr(r && r.name ? r.name : '')}" placeholder="Bronce" />
      <input class="rank-uses" type="number" min="1" step="1" value="${r && r.uses != null ? r.uses : ''}" placeholder="100" />
      <input class="rank-bonus" type="number" min="0" step="0.01" value="${r && r.bonus != null ? r.bonus : ''}" placeholder="5.00" />
      <button class="tier-del" type="button" title="Quitar">✕</button>
    `;
    tierRankRows.appendChild(row);
  }

  async function fetchMiniTiers() {
    if (!tierViewRows && !tierRankRows) return;
    try {
      const res = await fetch('/admin/mini/tiers');
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar la tabla');
      if (tierViewRows) {
        tierViewRows.innerHTML = '';
        (data.view_tiers || []).forEach(addTierRow);
      }
      if (tierRankRows) {
        tierRankRows.innerHTML = '';
        (data.ranks || []).forEach(addRankRow);
      }
      if (miniVideosEnabledToggle) miniVideosEnabledToggle.checked = data.videos_enabled !== false;
    } catch (e) {
      toast(e.message || 'Error');
    }
  }

  async function saveMiniTiers() {
    const view_tiers = [];
    if (tierViewRows) {
      tierViewRows.querySelectorAll('.tier-row').forEach(row => {
        const min = row.querySelector('.tier-min')?.value;
        const max = row.querySelector('.tier-max')?.value;
        const reward = row.querySelector('.tier-reward')?.value;
        if (min === '' && reward === '') return;
        view_tiers.push({
          min: parseInt(min || '0', 10) || 0,
          max: (max === '' || max == null) ? null : (parseInt(max, 10) || 0),
          reward: parseFloat(reward || '0') || 0
        });
      });
    }
    const ranks = [];
    if (tierRankRows) {
      tierRankRows.querySelectorAll('.tier-row').forEach(row => {
        const name = row.querySelector('.rank-name')?.value.trim();
        const uses = row.querySelector('.rank-uses')?.value;
        const bonus = row.querySelector('.rank-bonus')?.value;
        if (!name) return;
        ranks.push({
          name,
          uses: parseInt(uses || '0', 10) || 0,
          bonus: parseFloat(bonus || '0') || 0
        });
      });
    }
    if (!view_tiers.length) { toast('Agrega al menos un tramo de vistas'); return; }
    if (!ranks.length) { toast('Agrega al menos un rango'); return; }
    try {
      if (btnTiersSave) btnTiersSave.disabled = true;
      const res = await fetch('/admin/mini/tiers', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ view_tiers, ranks })
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar');
      toast('Tabla de recompensas guardada');
      await fetchMiniTiers();
      await fetchMiniVideos();
      await fetchAffiliates();
    } catch (e) {
      toast(e.message || 'Error');
    } finally {
      if (btnTiersSave) btnTiersSave.disabled = false;
    }
  }

  if (miniVideosEnabledToggle) {
    miniVideosEnabledToggle.addEventListener('change', async () => {
      const enabled = miniVideosEnabledToggle.checked;
      try {
        const res = await fetch('/admin/mini/videos/toggle-enabled', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar');
        toast(enabled
          ? 'Los minis ya pueden enviar videos'
          : 'Videos y bonos por vistas ocultos para los minis');
      } catch (e) {
        miniVideosEnabledToggle.checked = !enabled;
        toast(e.message || 'No se pudo guardar', 'error');
      }
    });
  }

  if (btnTierAdd) btnTierAdd.addEventListener('click', () => addTierRow(null));
  if (btnRankAdd) btnRankAdd.addEventListener('click', () => addRankRow(null));
  if (btnTiersSave) btnTiersSave.addEventListener('click', saveMiniTiers);
  [tierViewRows, tierRankRows].forEach(container => {
    if (!container) return;
    container.addEventListener('click', (e) => {
      const del = e.target.closest('.tier-del');
      if (del) del.closest('.tier-row').remove();
    });
  });

  // =====================
  // Mini influencer videos moderation
  // =====================
  function escAttr(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // Kept in memory so the suggested bonus can follow the views the admin types
  let miniViewTiersCache = [];

  function tierForViews(views) {
    const v = Number(views || 0);
    return miniViewTiersCache.find(t => v >= t.min && (t.max === null || t.max === undefined || v <= t.max)) || null;
  }

  function tierLabel(t) {
    if (!t) return 'Sin tramo';
    const fmt = (n) => Number(n || 0).toLocaleString('es-VE');
    return (t.max === null || t.max === undefined) ? `${fmt(t.min)} o más` : `${fmt(t.min)} - ${fmt(t.max)}`;
  }

  async function fetchMiniVideos() {
    if (!miniVidList) return;
    const status = miniVidFilter ? miniVidFilter.value : 'pending';
    try {
      const res = await fetch(`/admin/mini/videos${status ? `?status=${encodeURIComponent(status)}` : ''}`);
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar videos');
      miniViewTiersCache = data.view_tiers || [];
      renderMiniVideos(data.items || []);
    } catch (e) {
      miniVidList.innerHTML = `<div class="empty-state"><p>${escAttr(e.message || 'Error')}</p></div>`;
    }
  }

  function renderMiniVideos(items) {
    if (!miniVidList) return;
    miniVidList.innerHTML = '';
    if (!items || items.length === 0) {
      miniVidList.innerHTML = '<div class="empty-state"><h3>Sin videos</h3><p>No hay videos con este filtro.</p></div>';
      return;
    }
    const fmtUSD = (n) => {
      try { return Number(n||0).toLocaleString('en-US', { style:'currency', currency:'USD', maximumFractionDigits: 2 }); } catch(_) { return `$${n}`; }
    };
    items.forEach(v => {
      const tile = document.createElement('div');
      tile.className = 'aff-wd-card';
      const when = v.created_at ? fechaVE(v.created_at) : '-';
      const statusCls = v.status === 'approved' ? 'aff-status--active' : v.status === 'rejected' ? 'aff-status--inactive' : 'aff-status--pending';
      const statusTxt = v.status === 'approved' ? 'Aprobado' : v.status === 'rejected' ? 'Rechazado' : 'Pendiente';
      const views = Number(v.views_declared || 0).toLocaleString('es-VE');
      tile.innerHTML = `
        <div class="aff-wd-head">
          <div class="aff-wd-info">
            <div class="aff-wd-name">${escAttr(v.affiliate_name)}</div>
            <span class="aff-status ${statusCls}">${statusTxt}</span>
          </div>
          <div class="aff-wd-amount">${views} vistas</div>
        </div>
        <div class="aff-card-meta">
          <div class="aff-meta-item"><span class="aff-meta-label">Código</span><span class="aff-meta-value">${escAttr(v.affiliate_code)}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Plataforma</span><span class="aff-meta-value">${escAttr((v.platform || 'otro').toUpperCase())}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Fecha</span><span class="aff-meta-value">${when}</span></div>
          <div class="aff-meta-item"><span class="aff-meta-label">Video</span><a class="aff-meta-value aff-meta-link" href="${encodeURI(v.url)}" target="_blank" rel="noopener noreferrer">Abrir video</a></div>
          ${Number(v.reward_usd || 0) > 0 ? `<div class="aff-meta-item"><span class="aff-meta-label">Bono pagado</span><span class="aff-meta-value">${fmtUSD(v.reward_usd)}</span></div>` : ''}
          ${v.note ? `<div class="aff-meta-item"><span class="aff-meta-label">Nota</span><span class="aff-meta-value">${escAttr(v.note)}</span></div>` : ''}
        </div>
        ${v.status === 'pending' ? `
        <div class="aff-vid-review">
          <div class="aff-edit-grid aff-edit-grid--3">
            <div class="aff-edit-field"><label>Vistas verificadas</label><input class="vid-views" type="number" min="0" step="1" value="${Number(v.views_declared || 0)}" /></div>
            <div class="aff-edit-field"><label>Bono a pagar (USD)</label><input class="vid-reward" type="number" min="0" step="0.01" value="${Number(v.tier_reward_usd || 0)}" /></div>
            <div class="aff-edit-field"><label>Nota (opcional)</label><input class="vid-note" type="text" placeholder="Motivo o comentario" /></div>
          </div>
          <div class="aff-vid-suggested">Tramo <span class="vid-tier-label">${escAttr(v.tier_label || 'Sin tramo')}</span> → sugerido <span class="vid-tier-amount">${fmtUSD(v.tier_reward_usd)}</span>. Puedes cambiar el monto antes de aprobar.</div>
          <div class="aff-wd-actions">
            <button class="btn primary btn-vid-approve" data-id="${v.id}" type="button">Aprobar y pagar</button>
            <button class="btn btn-vid-reject" data-id="${v.id}" type="button">Rechazar</button>
          </div>
        </div>` : ''}
      `;
      miniVidList.appendChild(tile);
    });
  }

  if (miniVidList) {
    // Retyping the verified views re-suggests the bonus from the tier table
    miniVidList.addEventListener('input', (e) => {
      const viewsInput = e.target.closest('.vid-views');
      if (!viewsInput) return;
      const card = viewsInput.closest('.aff-wd-card');
      const t = tierForViews(viewsInput.value);
      const amount = t ? Number(t.reward || 0) : 0;
      const label = card.querySelector('.vid-tier-label');
      const amountEl = card.querySelector('.vid-tier-amount');
      const rewardInput = card.querySelector('.vid-reward');
      if (label) label.textContent = tierLabel(t);
      if (amountEl) amountEl.textContent = `$${amount.toFixed(2)}`;
      // Only overwrite while the admin has not typed their own figure
      if (rewardInput && !rewardInput.dataset.touched) rewardInput.value = amount;
    });
    miniVidList.addEventListener('input', (e) => {
      const rewardInput = e.target.closest('.vid-reward');
      if (rewardInput) rewardInput.dataset.touched = '1';
    });

    miniVidList.addEventListener('click', async (e) => {
      const app = e.target.closest('.btn-vid-approve');
      const rej = e.target.closest('.btn-vid-reject');
      if (!app && !rej) return;
      const trigger = app || rej;
      const id = trigger.getAttribute('data-id');
      const card = trigger.closest('.aff-wd-card');
      const payload = {
        status: app ? 'approved' : 'rejected',
        views: parseInt(card.querySelector('.vid-views')?.value || '0', 10) || 0,
        note: card.querySelector('.vid-note')?.value.trim() || '',
      };
      if (app) payload.reward_usd = parseFloat(card.querySelector('.vid-reward')?.value || '0') || 0;
      try {
        trigger.disabled = true;
        const res = await fetch(`/admin/mini/videos/${id}/review`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo actualizar');
        toast(app ? 'Video aprobado' : 'Video rechazado');
        await fetchMiniVideos();
        await fetchAffiliates(); // balances/bonos changed
      } catch (err) {
        toast(err.message || 'Error');
        trigger.disabled = false;
      }
    });
  }

  if (btnMiniVidRefresh) btnMiniVidRefresh.addEventListener('click', fetchMiniVideos);
  if (miniVidFilter) miniVidFilter.addEventListener('change', fetchMiniVideos);

  if (btnAffRefresh) btnAffRefresh.addEventListener('click', fetchAffiliates);
  if (btnAffWdRefresh) btnAffWdRefresh.addEventListener('click', fetchAffWithdrawals);
  if (btnOrdersWdRefresh) btnOrdersWdRefresh.addEventListener('click', fetchAffWithdrawalsForOrders);
  if (affList) {
    affList.addEventListener('click', async (e) => {
      const btnSave = e.target.closest('.btn-aff-save');
      const btnDel = e.target.closest('.btn-aff-del');
      const btnApprove = e.target.closest('.btn-aff-approve');
      const btnReject = e.target.closest('.btn-aff-reject');
      const btnBonus = e.target.closest('.btn-aff-bonus');

      // Accept a pending mini influencer profile with the terms typed on the card
      if (btnApprove || btnReject) {
        const trigger = btnApprove || btnReject;
        const id = trigger.getAttribute('data-id');
        const container = trigger.closest('.aff-card');
        if (btnReject && !confirm('¿Rechazar este perfil? Su código no se activará.')) return;
        const payload = { status: btnApprove ? 'approved' : 'rejected' };
        if (btnApprove) {
          payload.discount_percent = parseFloat(container.querySelector('.aff-rev-discount')?.value || '0') || 0;
          payload.commission_percent = parseFloat(container.querySelector('.aff-rev-commission')?.value || '0') || 0;
          payload.bonus_usd = parseFloat(container.querySelector('.aff-rev-bonus')?.value || '0') || 0;
        }
        try {
          trigger.disabled = true;
          const res = await fetch(`/admin/special/users/${id}/status`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo actualizar');
          toast(btnApprove ? 'Perfil aceptado' : 'Perfil rechazado');
          await fetchAffiliates();
        } catch (err) {
          toast(err.message || 'Error');
          trigger.disabled = false;
        }
        return;
      }

      // Pay the bonus of an unlocked rank (amount confirmed by the admin)
      const btnRank = e.target.closest('.btn-aff-rank');
      if (btnRank) {
        const id = btnRank.getAttribute('data-id');
        const rank = btnRank.getAttribute('data-rank');
        const suggested = btnRank.getAttribute('data-bonus');
        const typed = prompt(`Bono por el rango ${rank} (USD):`, suggested);
        if (typed === null) return;
        const amount = parseFloat(typed) || 0;
        if (amount <= 0) { toast('Monto inválido'); return; }
        try {
          btnRank.disabled = true;
          const res = await fetch(`/admin/special/users/${id}/rank-award`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ rank, amount_usd: amount })
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo pagar el rango');
          toast(`Bono de ${rank} acreditado`);
          await fetchAffiliates();
        } catch (err) {
          toast(err.message || 'Error');
          btnRank.disabled = false;
        }
        return;
      }

      // Grant a bonus on top of the current balance
      if (btnBonus) {
        const id = btnBonus.getAttribute('data-id');
        const container = btnBonus.closest('.aff-card');
        const input = container.querySelector('.aff-bonus-amount');
        const amount = parseFloat(input?.value || '0') || 0;
        if (amount <= 0) { toast('Escribe el monto del bono'); return; }
        try {
          btnBonus.disabled = true;
          const res = await fetch(`/admin/special/users/${id}/bonus`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ amount_usd: amount })
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo dar el bono');
          toast('Bono acreditado');
          await fetchAffiliates();
        } catch (err) {
          toast(err.message || 'Error');
          btnBonus.disabled = false;
        }
        return;
      }

      if (btnSave) {
        const id = btnSave.getAttribute('data-id');
        const container = btnSave.closest('.aff-card');
        const name = container.querySelector('.aff-edit-name')?.value.trim() || '';
        const code = container.querySelector('.aff-edit-code')?.value.trim() || '';
        const secondary_code = container.querySelector('.aff-edit-secondary-code')?.value.trim() || '';
        const email = container.querySelector('.aff-edit-email')?.value.trim() || '';
        const password = container.querySelector('.aff-edit-pass')?.value || '';
        const discount_percent = parseFloat(container.querySelector('.aff-edit-discount')?.value || '0') || 0;
        const commission_percent = parseFloat(container.querySelector('.aff-edit-commission')?.value || '0') || 0;
        const scope = container.querySelector('.aff-edit-scope')?.value || 'all';
        const scope_package_id = container.querySelector('.aff-edit-pkgid')?.value ? parseInt(container.querySelector('.aff-edit-pkgid').value, 10) : null;
        const balance = parseFloat(container.querySelector('.aff-edit-balance')?.value || '0') || 0;
        const channel_url = container.querySelector('.aff-edit-channel')?.value.trim() || '';
        const active = !!container.querySelector('.aff-edit-active')?.checked;
        try {
          btnSave.disabled = true;
          const res = await fetch(`/admin/special/users/${id}`, {
            method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, code, secondary_code, email, password, discount_percent, commission_percent, scope, scope_package_id, balance, channel_url, active })
          });
          if (!res.ok) throw new Error('No se pudo guardar');
          await fetchAffiliates();
        } catch (err) {
          toast(err.message || 'Error al guardar');
        } finally {
          btnSave.disabled = false;
        }
      }
      if (btnDel) {
        const id = btnDel.getAttribute('data-id');
        try {
          btnDel.disabled = true;
          const res = await fetch(`/admin/special/users/${id}`, { method: 'DELETE' });
          if (!res.ok) throw new Error('No se pudo eliminar');
          await fetchAffiliates();
        } catch (err) {
          toast(err.message || 'Error al eliminar');
        } finally {
          btnDel.disabled = false;
        }
      }
    });
  }

  // =====================
  // Orders: list + actions
  // =====================
  function renderOrdersPagination(meta) {
    if (!ordersPagination) return;
    const pagination = meta || {};
    const totalPages = Math.max(parseInt(pagination.total_pages || 1, 10) || 1, 1);
    const page = Math.min(Math.max(parseInt(pagination.page || 1, 10) || 1, 1), totalPages);
    const totalOrders = parseInt(pagination.total_orders || 0, 10) || 0;

    if (totalOrders <= ordersPerPage) {
      ordersPagination.innerHTML = '';
      return;
    }

    const pageButtons = [];
    const start = Math.max(1, page - 2);
    const end = Math.min(totalPages, start + 4);
    for (let current = start; current <= end; current += 1) {
      pageButtons.push(`
        <button class="btn btn-orders-page${current === page ? ' primary' : ''}" data-page="${current}" type="button" ${current === page ? 'disabled' : ''}>${current}</button>
      `);
    }

    ordersPagination.innerHTML = `
      <button class="btn btn-orders-page-nav" data-page="${page - 1}" type="button" ${page <= 1 ? 'disabled' : ''}>Anterior</button>
      <span style="color:#cbd5e1;font-size:13px;">Página ${page} de ${totalPages} · ${totalOrders} órdenes</span>
      ${pageButtons.join('')}
      <button class="btn btn-orders-page-nav" data-page="${page + 1}" type="button" ${page >= totalPages ? 'disabled' : ''}>Siguiente</button>
    `;
  }

  function renderOrdersSearchInfo(pagination) {
    if (!ordersSearchInfo) return;
    if (!ordersQuery) {
      ordersSearchInfo.setAttribute('hidden', '');
      ordersSearchInfo.textContent = '';
      return;
    }
    const total = parseInt(pagination.total_orders || 0, 10) || 0;
    ordersSearchInfo.textContent = total === 0
      ? `Sin resultados para "${ordersQuery}"`
      : `${total} ${total === 1 ? 'orden encontrada' : 'órdenes encontradas'} para "${ordersQuery}"`;
    ordersSearchInfo.removeAttribute('hidden');
  }

  async function fetchOrders(page = ordersCurrentPage) {
    try {
      const normalizedPage = Math.max(parseInt(page || 1, 10) || 1, 1);
      const params = new URLSearchParams({ page: normalizedPage, per_page: ordersPerPage });
      if (ordersQuery) params.set('q', ordersQuery);
      if (ordersStatusFilter) params.set('status', ordersStatusFilter);
      if (ordersSoloIA) params.set('origen', 'ia');
      const res = await fetch(`/admin/orders?${params.toString()}`);
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo listar');
      const pagination = data.pagination || {};
      ordersCurrentPage = Math.max(parseInt(pagination.page || normalizedPage, 10) || normalizedPage, 1);
      renderOrders(data.orders || []);
      (data.orders || []).forEach((o) => {
        const oid = parseInt(o && o.id, 10);
        if (Number.isFinite(oid) && oid > lastKnownMaxOrderId) lastKnownMaxOrderId = oid;
      });
      renderOrdersPagination(pagination);
      renderOrdersSearchInfo(pagination);
    } catch (e) {
      if (ordersList) ordersList.innerHTML = `<div class="empty-state"><p>${e.message || 'Error'}</p></div>`;
      if (ordersPagination) ordersPagination.innerHTML = '';
    }
  }

  // La busqueda siempre vuelve a la primera pagina
  function runOrdersSearch() {
    const value = ordersSearch ? ordersSearch.value.trim() : '';
    if (value === ordersQuery) return;
    ordersQuery = value;
    if (ordersSearchClear) {
      if (value) ordersSearchClear.removeAttribute('hidden');
      else ordersSearchClear.setAttribute('hidden', '');
    }
    ordersCurrentPage = 1;
    fetchOrders(1);
  }

  let ordersSearchTimer = null;
  if (ordersSearch) {
    ordersSearch.addEventListener('input', () => {
      clearTimeout(ordersSearchTimer);
      ordersSearchTimer = setTimeout(runOrdersSearch, 350);
    });
    ordersSearch.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        clearTimeout(ordersSearchTimer);
        runOrdersSearch();
      }
    });
  }
  if (btnOrdersSearch) {
    btnOrdersSearch.addEventListener('click', () => {
      clearTimeout(ordersSearchTimer);
      runOrdersSearch();
    });
  }
  if (ordersSearchClear) {
    ordersSearchClear.addEventListener('click', () => {
      if (ordersSearch) ordersSearch.value = '';
      clearTimeout(ordersSearchTimer);
      runOrdersSearch();
    });
  }

  // Suiche de estado (Todas / Pendientes / ...) — siempre vuelve a la primera pagina
  if (ordersStatusFilterWrap) {
    ordersStatusFilterWrap.addEventListener('click', (e) => {
      const btn = e.target.closest('.orders-status-btn');
      if (!btn) return;
      const status = (btn.getAttribute('data-status') || '').trim();
      if (status === ordersStatusFilter) return;
      ordersStatusFilter = status;
      ordersStatusFilterWrap.querySelectorAll('.orders-status-btn').forEach(b => {
        b.classList.toggle('primary', b === btn);
      });
      ordersCurrentPage = 1;
      fetchOrders(1);
    });
  }

  const btnOrdersIA = document.getElementById('btn-orders-ia');
  if (btnOrdersIA) {
    btnOrdersIA.addEventListener('click', () => {
      ordersSoloIA = !ordersSoloIA;
      btnOrdersIA.classList.toggle('primary', ordersSoloIA);
      ordersCurrentPage = 1;
      fetchOrders(1);
    });
  }

  // ── Auto-actualización de órdenes nuevas ──
  // Detecta órdenes nuevas comparando el id más alto visto y refresca la lista
  // sola (sin recargar la página). Solo actúa con la pestaña de órdenes activa y
  // sin que el admin esté editando un campo o con un diálogo de confirmación abierto.
  function ordersTabActive() {
    const panel = document.querySelector('#tab-orders');
    return !!panel && panel.classList.contains('active');
  }
  function adminBusyEditingOrder() {
    if (window.__adminDialogOpen) return true;
    const ae = document.activeElement;
    if (!ae || !ordersList || !ordersList.contains(ae)) return false;
    const tag = ae.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
  }
  async function pollForNewOrders() {
    if (!ordersTabActive() || adminBusyEditingOrder()) return;
    try {
      const res = await fetch('/admin/orders?page=1&per_page=1', { cache: 'no-store' });
      const data = await res.json();
      if (!res.ok || !data.ok) return;
      const first = Array.isArray(data.orders) ? data.orders[0] : null;
      const latest = first ? parseInt(first.id, 10) : 0;
      if (Number.isFinite(latest) && latest > lastKnownMaxOrderId) {
        lastKnownMaxOrderId = latest;
        await fetchOrders(ordersCurrentPage);
        toast(`🆕 Nueva orden #${latest}`, 'info');
      }
    } catch (e) {
      // silencioso: el siguiente ciclo lo reintenta
    }
  }
  setInterval(pollForNewOrders, 15000);

  function renderOrders(items) {
    function fixMb(s){ s = String(s==null?'':s); return s.replace(/ÃƒÆ’Ã‚Â¡|ÃƒÂ¡/g,'Ã¡').replace(/ÃƒÆ’Ã‚Â©|ÃƒÂ©/g,'Ã©').replace(/ÃƒÆ’Ã‚Â­|ÃƒÂ­/g,'Ã­').replace(/ÃƒÆ’Ã‚Â³|ÃƒÂ³/g,'Ã³').replace(/ÃƒÆ’Ã‚Âº|ÃƒÂº/g,'Ãº').replace(/ÃƒÆ’Ã‚Â±|ÃƒÂ±/g,'Ã±').replace(/Ãƒâ€šÃ‚Â·/g,'Â·').replace(/ÃƒÂ¢Ã¢â€šÂ¬Ã¢â‚¬ï¿½/g,'-').replace(/ÃƒÂ¢Ã¢â€šÂ¬Ã‚Â¢/g,'â€¢'); }
    function formatOrderAmount(amount, currency) {
      const numericAmount = Number(amount || 0);
      const currencyCode = String(currency || '').toUpperCase();
      if (!Number.isFinite(numericAmount)) return `0 ${currencyCode}`.trim();
      if (currencyCode === 'USD') return `${numericAmount.toFixed(2)} USD`;
      if (currencyCode === 'BSD' || currencyCode === 'VES' || currencyCode === 'BS') {
        return `${Math.round(numericAmount)} ${currencyCode}`.trim();
      }
      const fixedAmount = Number.isInteger(numericAmount) ? numericAmount.toFixed(0) : numericAmount.toFixed(2);
      return `${fixedAmount} ${currencyCode}`.trim();
    }
    if (!ordersList) return;
    ordersList.innerHTML = '';
    if (!items || items.length === 0) {
      ordersList.innerHTML = '<div class="empty-state"><h3>Sin Ã³rdenes</h3><p>Cuando los clientes confirmen pagos, sus Ã³rdenes aparecerÃ¡n aquÃ­.</p></div>';
      return;
    }
    items.forEach(o => {
      const tile = document.createElement('div');
      tile.className = 'order-tile';
      tile.setAttribute('data-customer-name', o.customer_name || '');
      const autoSummary = o.auto_recharge_summary || {};
      const payVerify = o.payment_verify || {};
      const pabiloRequest = o.pabilo_request || {};
      const pabiloEligibility = o.pabilo_eligibility || {};
      const totalAutoUnits = parseInt(autoSummary.total_units || 0, 10) || 0;
      const completedAutoUnits = parseInt(autoSummary.completed_units || 0, 10) || 0;
      const processingAutoUnits = parseInt(autoSummary.processing_units || 0, 10) || 0;
      const retryableAutoUnits = parseInt(autoSummary.retryable_units || 0, 10) || 0;
      const isAutoMapped = totalAutoUnits > 0;
      const autoActionUnits = retryableAutoUnits > 0 ? retryableAutoUnits : totalAutoUnits;
      const approveLabel = isAutoMapped
        ? `${completedAutoUnits > 0 ? 'Continuar' : 'Procesar'} ${autoActionUnits} recarga${autoActionUnits === 1 ? '' : 's'}`
        : 'Aprobar';
      // Aprobada pero con la recarga automática fallida (p.ej. «Saldo insuficiente» en
      // Revendedores): se marca en rojo y se deja reenviar desde aquí.
      const rechargeFailed = !!o.recharge_failed && o.status === 'approved';
      const approveDisabled = rechargeFailed
        ? !(retryableAutoUnits > 0 && processingAutoUnits === 0)
        : (o.status !== 'pending' || (isAutoMapped && processingAutoUnits > 0 && retryableAutoUnits === 0));
      const rejectDisabled = o.status !== 'pending' || (isAutoMapped && processingAutoUnits > 0);
      const autoSummaryText = isAutoMapped
        ? `Auto: ${completedAutoUnits}/${totalAutoUnits} completadas${processingAutoUnits ? ` · ${processingAutoUnits} verificando` : ''}${retryableAutoUnits ? ` · ${retryableAutoUnits} por reenviar` : ''}${rechargeFailed && o.recharge_error ? ` · ⚠ ${String(o.recharge_error).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))}` : ''}`
        : '';
      const pabiloEligible = (typeof pabiloEligibility.eligible === 'boolean')
        ? !!pabiloEligibility.eligible
        : !!o.pabilo_eligible;
      const pabiloVerified = !!payVerify.verified;
      const payProvider = String(payVerify.provider || '').toLowerCase();
      const activeVerifyProvider = String(o.payment_verification_provider_active || '').toLowerCase();
      const payProviderLabel = payProvider === 'ubii' ? 'Ubii' : (payProvider === 'bdv' || (!payProvider && activeVerifyProvider === 'bdv') ? 'BDV' : 'Pabilo');
      const pabiloRequestable = (typeof pabiloRequest.requestable === 'boolean')
        ? !!pabiloRequest.requestable
        : pabiloEligible;
      let pabiloStateText = '';
      let pabiloStateColor = '#cbd5e1';
      if (payProvider === 'ubii') {
        pabiloStateText = pabiloVerified
          ? `Pago verificado en ${payProviderLabel}${payVerify.verification_id ? ` · Ref ${payVerify.verification_id}` : ''}`
          : (payVerify.message ? `${payProviderLabel}: ${payVerify.message}` : '');
        pabiloStateColor = pabiloVerified ? '#6ee7b7' : '#fca5a5';
      } else if (activeVerifyProvider === 'ubii') {
        pabiloStateText = pabiloVerified
          ? `Pago verificado en Ubii${payVerify.verification_id ? ` · Ref ${payVerify.verification_id}` : ''}`
          : 'Ubii activo: esperando webhook con ultimos 4 digitos de referencia y monto mayor o igual a la orden';
        pabiloStateColor = pabiloVerified ? '#6ee7b7' : '#86efac';
      } else if (pabiloEligible) {
        pabiloStateText = pabiloVerified
          ? `Pago verificado en ${payProviderLabel}${payVerify.verification_id ? ` · ID ${payVerify.verification_id}` : ''}`
          : `Pago no verificado en ${payProviderLabel}${payVerify.message ? ` · ${payVerify.message}` : ''}`;
        pabiloStateColor = pabiloVerified ? '#6ee7b7' : '#fca5a5';
      } else if (pabiloRequestable) {
        pabiloStateText = `Solicitud ${payProviderLabel} permitida${payVerify.message ? ` · ${payVerify.message}` : ''}`;
      } else if (pabiloRequest.reason && pabiloRequest.reason !== 'Pabilo esta desactivado') {
        pabiloStateText = `${payProviderLabel} no consulta: ${pabiloRequest.reason}`;
      } else if (pabiloEligibility.reason && pabiloEligibility.reason !== 'Pabilo esta desactivado') {
        pabiloStateText = `${payProviderLabel} no aplica: ${pabiloEligibility.reason}`;
      }
      tile.setAttribute('data-is-auto', isAutoMapped ? '1' : '0');
      const when = fechaVE(o.created_at);
      const itemsArr = Array.isArray(o.items) ? o.items : [];
      const qtyTotal = itemsArr.length
        ? itemsArr.reduce((sum, it) => sum + parseInt(it.qty||1,10), 0)
        : 1;
      const diam = itemsArr.length
        ? itemsArr.map(it => `${parseInt(it.qty||1,10)}x ${fixMb(it.title||'')}`).join(' · ')
        : ((qtyTotal > 1 ? `${qtyTotal}x ` : '') + (fixMb(o.item_title) || ''));
      // Multi-ID: si los ítems llevan distintos IDs de jugador, se listan por ID.
      let multiIdText = '';
      if (itemsArr.length) {
        const byId = new Map();
        itemsArr.forEach(it => {
          const k = String(it.customer_id || o.customer_id || '-') + (it.customer_zone ? '/' + it.customer_zone : (it.customer_id ? '' : (o.customer_zone ? '/' + o.customer_zone : '')));
          const lines = byId.get(k) || [];
          lines.push(`${parseInt(it.qty||1,10)}× ${fixMb(it.title||'')}`);
          byId.set(k, lines);
        });
        if (byId.size > 1) {
          multiIdText = Array.from(byId.entries()).map(([k, v]) => `ID ${k}: ${v.join(', ')}`).join(' · ');
        }
      }
      const amountDisp = formatOrderAmount(o.amount, o.currency);
      const affiliateTag = o.affiliate_code ? ` <span class="aff-code">(${fixMb(o.affiliate_code)})</span>` : '';
      const statusIcon = rechargeFailed ? 'Recarga fallida' : o.status === 'approved' ? 'Aprobado' : o.status === 'rejected' ? 'Rechazado' : o.status === 'delivered' ? 'Entregado' : 'Pendiente';
      const statusClass = rechargeFailed ? 'rej' : (o.status === 'approved' || o.status === 'delivered') ? 'ok' : o.status === 'rejected' ? 'rej' : 'pend';
      const playerId = fixMb(o.customer_id || '-');
      const txRef = fixMb(o.reference || '-');
      const gameName = fixMb(o.package_name || '');
      const playerNick = fixMb(o.customer_name || '');
      const isGift = (o.package_category || '').toLowerCase() === 'gift';
      const canEditReference = o.status === 'pending';
      tile.innerHTML = `
        <div class="row-head">
          <div class="box-left">
            <div class="game-name">${gameName} <span class="state ${statusClass}">${statusIcon}</span>${String(o.name || '').includes('ORDEN IA') ? ' <span class="state" title="Orden creada por Flop IA" style="background:rgba(62,224,127,.15);color:#3ee07f;border:1px solid rgba(62,224,127,.45);">🤖 IA</span>' : ''}</div>
            <div class="package-name">${diam || ''}</div>
            ${multiIdText ? `<div class="package-name" style="color:#fcd34d;font-size:12px;">Varios IDs · ${multiIdText}</div>` : ''}
            ${playerNick && playerNick !== (o.name||'').trim() && playerNick !== (o.email||'').trim() ? `<div class="package-name" style="color:#86efac;font-size:12px;">👤 ${playerNick}</div>` : ''}
            ${autoSummaryText ? `<div class="package-name" style="color:#93c5fd;font-size:12px;">${autoSummaryText}</div>` : ''}
            ${pabiloStateText ? `<div class="package-name" style="color:${pabiloStateColor};font-size:12px;">${pabiloStateText}</div>` : ''}
            <div class="quantity-label">Cantidad: <span class="quantity-value">${itemsArr.length ? qtyTotal : 1}</span></div>
            <div class="ref-section">
              <div class="ref-label">REFERENCIA</div>
              <div class="ref-value">${txRef}</div>
              ${canEditReference ? `<button class="btn btn-edit-reference" data-id="${o.id}" type="button" style="margin-top:6px;background:rgba(59,130,246,0.18);border:1px solid rgba(59,130,246,0.45);color:#bfdbfe;font-size:11px;padding:5px 10px;border-radius:8px;">Editar referencia</button>` : ''}
            </div>
          </div>
          ${(() => {
            if (isAutoMapped) return `<div class="box-right">
            <div class="id-section">
              <div class="id-label">${o.customer_zone ? 'ID - ZONA ID' : 'ID'} <a href="#" class="btn-show-id" style="color:#22c55e;font-weight:800;text-decoration:underline;font-size:12px;margin-left:6px;">Ver</a></div>
              <code class="hex" style="display:none;">${playerId}${o.customer_zone ? ' - ' + o.customer_zone : ''}</code>
              <button class="btn-copy" type="button" data-copy="${playerId}" style="display:none;">Copiar</button>
            </div>
          </div>`;
            return `<div class="box-right">
            <div class="id-section">
              <div class="id-label">${o.customer_zone ? 'ID - ZONA ID' : 'ID'}</div>
              <code class="hex">${playerId}${o.customer_zone ? ' - ' + o.customer_zone : ''}</code>
              <button class="btn-copy" type="button" data-copy="${playerId}">Copiar</button>
            </div>
          </div>`;
          })()}
        </div>
        <div class="row-foot">
          <div class="amount">${amountDisp}${affiliateTag}</div>
          <div>${when}</div>
          <div class="customer">${o.name || o.email || 'Cliente'}${o.phone ? ' - ' + o.phone : ''}</div>
        </div>
        ${o.payment_capture_url ? `<div style="padding:6px 12px 2px;"><button type="button" class="btn btn-sm" style="background:rgba(16,185,129,0.15);border:1px solid rgba(16,185,129,0.4);color:#6ee7b7;font-size:11px;padding:4px 12px;border-radius:8px;cursor:pointer;width:100%;" onclick="openCaptureModal('${o.payment_capture_url.replace(/'/g, "\\'")}')">📷 Ver comprobante</button></div>` : ''}
        ${isGift ? `
        <div class="row-actions">
          ${(itemsArr.length && qtyTotal > 1)
            ? `<textarea class="input gift-codes" data-id="${o.id}" placeholder="Un c\u00f3digo por l\u00ednea" rows="${Math.min(6, Math.max(2, qtyTotal))}" style="flex:1; min-width:260px; resize:vertical;"></textarea>`
            : `<input class="input gift-code" data-id="${o.id}" type="text" placeholder="C\u00f3digo para el cliente" value="${o.delivery_code || ''}" style="flex:1; min-width:220px;" />`
          }
        </div>` : ''}
        <div class="row-actions" style="justify-content:space-between;">
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            ${payProvider !== 'ubii' && pabiloRequestable && ['pending', 'approved', 'delivered'].includes(o.status) && !pabiloVerified ? `<button class="btn btn-verify-payment" data-id="${o.id}">Verificar pago</button>` : ''}
            ${activeVerifyProvider === 'ubii' && ['pending', 'approved', 'delivered'].includes(o.status) && !pabiloVerified ? `<button class="btn btn-verify-ubii" data-id="${o.id}">Verificar Ubii</button>` : ''}
            <button class="btn btn-approve" data-id="${o.id}" ${approveDisabled ? 'disabled' : ''}>${approveLabel}</button>
            ${isAutoMapped && processingAutoUnits > 0 ? `<button class="btn btn-verify-recharge" data-id="${o.id}">Verificar ${processingAutoUnits}</button>` : ''}
            ${isAutoMapped && (rechargeFailed || o.status === 'pending') && processingAutoUnits === 0 && o.customer_id ? `<button class="btn btn-fix-player-id" data-id="${o.id}" data-player="${playerId}" data-zone="${fixMb(o.customer_zone || '')}" type="button" style="background:rgba(234,179,8,0.18);border:1px solid rgba(234,179,8,0.5);color:#fde68a;">Corregir ID</button>` : ''}
          </div>
          <button class="btn btn-reject" data-id="${o.id}" ${rejectDisabled ? 'disabled' : ''} style="background:#dc2626;">Rechazar</button>
        </div>
      `;
      ordersList.appendChild(tile);
    });
  }

  if (btnOrdersRefresh) btnOrdersRefresh.addEventListener('click', fetchOrders);
  if (ordersList) {
    ordersList.addEventListener('click', async (e) => {
      const showId = e.target.closest('.btn-show-id');
      if (showId) {
        e.preventDefault();
        const section = showId.closest('.id-section');
        if (section) {
          const code = section.querySelector('.hex');
          const copyBtn = section.querySelector('.btn-copy');
          if (code) code.style.display = code.style.display === 'none' ? '' : 'none';
          if (copyBtn) copyBtn.style.display = copyBtn.style.display === 'none' ? '' : 'none';
          showId.textContent = code && code.style.display === 'none' ? 'Ver' : 'Ocultar';
        }
        return;
      }

      const copy = e.target.closest('.btn-copy');
      if (copy) {
        const value = copy.getAttribute('data-copy') || '';
        try { await navigator.clipboard.writeText(value); toast('Copiado'); } catch(_) { toast('No se pudo copiar'); }
        return;
      }

      function _pollVerifyRecharge(orderId, btnEl) {
        let attempts = 0;
        const maxAttempts = 12;
        function _doPoll() {
          attempts++;
          fetch(`/admin/orders/${orderId}/verify-recharge`, { method: 'POST' })
            .then(r => r.json())
            .then(d => {
              if (d.result === 'completed') {
                const done = d.summary && d.summary.total_units ? `${d.summary.completed_units}/${d.summary.total_units}` : 'completada';
                toast(`✅ Cola completada: ${done} recargas listas${d.player_name ? `. Jugador: ${d.player_name}` : ''}`, 'success');
                if (btnEl) { btnEl.textContent = 'Completada'; btnEl.style.background = '#22c55e'; }
                setTimeout(() => fetchOrders(), 1500);
              } else if (d.result === 'processing') {
                const processing = d.summary && d.summary.processing_units ? d.summary.processing_units : attempts;
                if (btnEl) btnEl.textContent = `Cola activa ${processing}... (${attempts})`;
                if (attempts < maxAttempts) setTimeout(_doPoll, 5000);
                else {
                  if (btnEl) { btnEl.textContent = 'Reintentar verificar'; btnEl.disabled = false; }
                  btnEl.onclick = function(ev) { ev.preventDefault(); ev.stopPropagation(); attempts = 0; btnEl.disabled = true; btnEl.textContent = 'Verificando...'; _doPoll(); };
                }
              } else if (d.can_approve) {
                toast(d.message || 'Recarga no completada. Puedes reintentar.', 'warning');
                if (btnEl) { btnEl.disabled = false; btnEl.textContent = 'Verificar'; btnEl.onclick = null; }
                fetchOrders();
              } else {
                if (btnEl) btnEl.textContent = 'Error verificando';
                if (attempts < maxAttempts) setTimeout(_doPoll, 5000);
              }
            })
            .catch(() => {
              if (attempts < maxAttempts) setTimeout(_doPoll, 5000);
              else if (btnEl) { btnEl.textContent = 'Verificar'; btnEl.disabled = false; btnEl.onclick = null; }
            });
        }
        setTimeout(_doPoll, 2000);
      }

      const btnV = e.target.closest('.btn-verify-recharge');
      if (btnV) {
        const id = btnV.getAttribute('data-id');
        if (!id) return;
        btnV.disabled = true;
        btnV.textContent = 'Verificando...';
        _pollVerifyRecharge(id, btnV);
        return;
      }

      const btnP = e.target.closest('.btn-verify-payment');
      if (btnP) {
        const id = btnP.getAttribute('data-id');
        if (!id) return;
        try {
          btnP.disabled = true;
          btnP.textContent = 'Verificando...';
          const res = await fetch(`/admin/orders/${id}/verify-payment`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' }
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            const requestReason = (data.request && data.request.reason) ? ` (${data.request.reason})` : '';
            const eligReason = (!requestReason && data.eligibility && data.eligibility.reason) ? ` (${data.eligibility.reason})` : '';
            throw new Error((data.error || 'No se pudo verificar el pago') + requestReason + eligReason);
          }
          const pv = data.payment_verify || {};
          if (pv.verified) {
            toast(`✅ Pago verificado en Pabilo${pv.verification_id ? ` · ${pv.verification_id}` : ''}`, 'success');
          } else {
            toast(pv.message || 'Pago no verificado todavía', 'warning');
          }
          await fetchOrders();
        } catch (err) {
          toast(err.message || 'Error verificando pago');
        } finally {
          btnP.disabled = false;
          btnP.textContent = 'Verificar pago';
        }
        return;
      }

      const btnUbii = e.target.closest('.btn-verify-ubii');
      if (btnUbii) {
        const id = btnUbii.getAttribute('data-id');
        if (!id) return;
        const notificationText = window.prompt('Pega el texto real de la notificacion de Ubii para verificar esta orden', '');
        if (notificationText === null) return;
        if (!String(notificationText || '').trim()) {
          toast('Debes pegar el texto de la notificacion de Ubii');
          return;
        }
        try {
          btnUbii.disabled = true;
          btnUbii.textContent = 'Verificando Ubii...';
          const res = await fetch(`/admin/orders/${id}/verify-ubii`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              texto: String(notificationText || '').trim()
            })
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            throw new Error(data.error || (data.payment_verify && data.payment_verify.message) || 'No se pudo verificar con Ubii');
          }
          const pv = data.payment_verify || {};
          if (pv.verified) {
            toast(pv.message || `✅ Verificacion manual Ubii${pv.verification_id ? ` · ${pv.verification_id}` : ''}`, 'success');
          } else {
            toast(pv.message || 'Pago no verificado todavía', 'warning');
          }
          await fetchOrders();
        } catch (err) {
          toast(err.message || 'Error verificando Ubii');
        } finally {
          btnUbii.disabled = false;
          btnUbii.textContent = 'Verificar Ubii';
        }
        return;
      }

      const btnFixId = e.target.closest('.btn-fix-player-id');
      if (btnFixId) {
        const id = btnFixId.getAttribute('data-id');
        const oldId = btnFixId.getAttribute('data-player') || '';
        const oldZone = btnFixId.getAttribute('data-zone') || '';
        const nextId = window.prompt(`ID de jugador correcto para la orden #${id}\n(ahora: ${oldId})`, oldId);
        if (nextId === null) return;
        const body = { player_id: String(nextId || '').replace(/\s+/g, ''), old_player_id: oldId };
        if (oldZone) {
          const nextZone = window.prompt('Zona ID', oldZone);
          if (nextZone === null) return;
          body.player_zone = String(nextZone || '').replace(/\s+/g, '');
        }
        if (body.player_id === oldId && (!oldZone || body.player_zone === oldZone)) { toast('El ID no cambió.', 'warning'); return; }
        if (!window.confirm(`¿Cambiar el ID ${oldId} por ${body.player_id}${body.player_zone ? ' (' + body.player_zone + ')' : ''} y reenviar la recarga?`)) return;
        try {
          btnFixId.disabled = true;
          btnFixId.textContent = 'Reenviando...';
          const res = await fetch(`/admin/orders/${id}/player-id`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo cambiar el ID');
          const wr = data.webb_recarga || {};
          const sm = wr.summary || {};
          if (!data.dispatched) toast(data.error_envio ? `ID cambiado, pero el reenvío falló: ${data.error_envio}` : 'ID cambiado. La recarga se enviará al procesar la orden.', data.error_envio ? 'error' : 'success');
          else if (sm.total_units && sm.completed_units >= sm.total_units) toast('ID cambiado y recarga completada ✅', 'success');
          else if (wr.pending_verification) toast('ID cambiado. Recarga enviada, verificando…', 'success');
          else toast(`ID cambiado, pero la recarga falló: ${wr.error || 'revisa la orden'}`, 'error');
          await fetchOrders(ordersCurrentPage);
        } catch (err) {
          toast(err.message || 'Error cambiando el ID');
        } finally {
          btnFixId.disabled = false;
          btnFixId.textContent = 'Corregir ID';
        }
        return;
      }

      const btnEditRef = e.target.closest('.btn-edit-reference');
      if (btnEditRef) {
        const id = btnEditRef.getAttribute('data-id');
        const tile = btnEditRef.closest('.order-tile');
        const currentRef = tile ? ((tile.querySelector('.ref-value')?.textContent || '').trim()) : '';
        const nextRef = window.prompt('Ingresa la referencia correcta para esta orden', currentRef === '-' ? '' : currentRef);
        if (nextRef === null) return;
        try {
          btnEditRef.disabled = true;
          btnEditRef.textContent = 'Guardando...';
          const res = await fetch(`/admin/orders/${id}/reference`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reference: String(nextRef || '').trim() })
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo actualizar la referencia');
          toast(data.changed ? 'Referencia actualizada. Ya puedes verificar el pago.' : 'La referencia no cambió.', data.changed ? 'success' : 'warning');
          await fetchOrders(ordersCurrentPage);
        } catch (err) {
          toast(err.message || 'Error actualizando referencia');
        } finally {
          btnEditRef.disabled = false;
          btnEditRef.textContent = 'Editar referencia';
        }
        return;
      }

      const btnA = e.target.closest('.btn-approve');
      const btnR = e.target.closest('.btn-reject');
      const btn = btnA || btnR;
      if (!btn) return;
      const id = btn.getAttribute('data-id');
      const status = btnA ? 'approved' : 'rejected';
      let allowManualOverride = false;
      if (btnA) {
        const tile = btn.closest('.order-tile');
        const isAutoTile = tile && tile.getAttribute('data-is-auto') === '1';
        if (isAutoTile) {
          const _game = tile ? (tile.querySelector('.game-name')?.textContent || '').trim() : '';
          const _pid = tile ? (tile.querySelector('.hex')?.textContent || '').trim() : '';
          const _ref = tile ? (tile.querySelector('.ref-value')?.textContent || '').trim() : '';
          const _nick = tile ? (tile.getAttribute('data-customer-name') || '') : '';
          const msg = `⚠️ RECARGA AUTOMÁTICA E IRREVERSIBLE\n\n` +
            `Juego: ${_game}\n` +
            `ID: ${_pid}\n` +
            (_nick ? `Nombre: ${_nick}\n` : '') +
            `Referencia: ${_ref}\n\n` +
            `Si la verificación de pago falla, esta aprobación continuará manualmente sin volver a preguntar.\n\n` +
            `¿Confirmar envío?`;
          allowManualOverride = await showAdminConfirmDialog({
            title: 'Confirmar recarga',
            message: msg,
            confirmText: 'Enviar recarga',
            cancelText: 'Cancelar',
            danger: true,
          });
          if (!allowManualOverride) return;
        }
      }
      let keepDisabled = false;
      try {
        btn.disabled = true;
        const payload = { status };
        if (status === 'approved') {
          const codeInput = ordersList.querySelector(`.gift-code[data-id="${id}"]`);
          const codesArea = ordersList.querySelector(`.gift-codes[data-id="${id}"]`);
          if (codesArea) {
            const lines = codesArea.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
            if (lines.length) payload.delivery_codes = lines;
          } else if (codeInput && codeInput.value.trim()) {
            payload.delivery_code = codeInput.value.trim();
          }
        }
        const res = await fetch(`/admin/orders/${id}/status`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          // If Pabilo verification failed (409), offer manual override
          if (res.status === 409 && data.payment_verify && !data.payment_verify.verified) {
            const pvMsg = data.payment_verify.message || data.error || 'Pago no verificado';
            const override = allowManualOverride ? true : await showAdminConfirmDialog({
              title: 'Verificacion Pabilo fallida',
              message: `${pvMsg}\n\n¿Deseas aprobar esta orden manualmente sin verificacion de Pabilo?`,
              confirmText: 'Aprobar manualmente',
              cancelText: 'Cancelar',
              danger: true,
            });
            if (override) {
              const pin = await showAdminPinDialog({
                title: 'PIN requerido',
                message: 'Ingresa el PIN de administrador para aprobar esta orden manualmente sin verificación de Pabilo.',
              });
              if (!pin) return;
              payload.skip_payment_verification = true;
              payload.manual_approve_pin = pin;
              const res2 = await fetch(`/admin/orders/${id}/status`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
              });
              const data2 = await res2.json();
              if (!res2.ok || !data2.ok) {
                if (res2.status === 403 && data2.pin_required) {
                  toast('PIN incorrecto', 'error');
                  return;
                }
                throw new Error(data2.error || 'No se pudo aprobar manualmente');
              }
              // Handle auto-recharge response same as normal flow
              if (data2.webb_recarga) {
                if (data2.webb_recarga.ok) {
                  const summary = data2.webb_recarga.summary || {};
                  const done = summary.total_units ? `${summary.completed_units}/${summary.total_units}` : '1/1';
                  toast(`✅ Cola completada al instante: ${done}`, 'success');
                } else if (data2.webb_recarga.pending_verification) {
                  const summary = data2.webb_recarga.summary || {};
                  const processing = summary.processing_units || 0;
                  toast(`⚠️ Cola iniciada: ${processing} recarga(s) en proceso.`, 'error');
                  keepDisabled = true;
                  btn.disabled = true;
                  btn.textContent = 'Verificando...';
                  _pollVerifyRecharge(data2.webb_recarga.order_id, btn);
                  await fetchOrders();
                  return;
                }
              }
              toast('Orden aprobada manualmente', 'success');
              await fetchOrders();
              return;
            }
            return;
          }
          throw new Error(data.error || 'No se pudo actualizar');
        }
        if (data.webb_recarga) {
          if (data.webb_recarga.ok) {
            const summary = data.webb_recarga.summary || {};
            const done = summary.total_units ? `${summary.completed_units}/${summary.total_units}` : '1/1';
            toast(`✅ Cola completada al instante: ${done}`, 'success');
          } else if (data.webb_recarga.pending_verification) {
            const summary = data.webb_recarga.summary || {};
            const processing = summary.processing_units || 0;
            toast(`⚠️ Cola iniciada: ${processing} recarga(s) en proceso. La siguiente saldrá sola al completarse.${data.webb_recarga.error ? ` ${data.webb_recarga.error}` : ''}`, 'error');
            keepDisabled = true;
            btn.disabled = true;
            btn.textContent = 'Verificando...';
            _pollVerifyRecharge(data.webb_recarga.order_id, btn);
            return;
          } else {
            const summary = data.webb_recarga.summary || {};
            const retryable = summary.retryable_units || 0;
            toast(`⚠️ Quedan ${retryable} recarga(s) por reenviar${data.webb_recarga.error ? `: ${data.webb_recarga.error}` : ''}.`, 'error');
          }
        }
        await fetchOrders();
      } catch (err) {
        toast(err.message || 'Error');
      } finally {
        if (!keepDisabled) btn.disabled = false;
      }
    });
  }
  if (ordersPagination) {
    ordersPagination.addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-page]');
      if (!btn) return;
      const page = parseInt(btn.getAttribute('data-page') || '1', 10) || 1;
      await fetchOrders(page);
    });
  }

  // =====================
  // Config: rate get/set
  // =====================
  async function fetchRate() {
  try {
    const res = await fetch('/admin/config/rate');
    const data = await res.json();
    if (data && data.ok && inputRate) inputRate.value = data.rate_bsd_per_usd || '';
  } catch (_) { /* ignore */ }
}
window.fetchRate = fetchRate;window.fetchRate = fetchRate;
  }

  async function saveRate() {
    if (!inputRate) return;
    const payload = { rate_bsd_per_usd: inputRate.value.trim() };
    const res = await fetch('/admin/config/rate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar la tasa');
    }
    return res.json();
  }

  // =====================
  // Config: hero get/set
  // =====================
  async function fetchHero() {
    try {
      const res = await fetch('/admin/config/hero');
      const data = await res.json();
      if (data && data.ok) {
        if (hero1) { hero1.value = data.hero_1 || ''; syncDropdown(hero1); }
        if (hero2) { hero2.value = data.hero_2 || ''; syncDropdown(hero2); }
        if (hero3) { hero3.value = data.hero_3 || ''; syncDropdown(hero3); }
        if (hero4) { hero4.value = data.hero_4 || ''; syncDropdown(hero4); }
        for (let n = 1; n <= 4; n++) {
          ['tag', 'title', 'sub'].forEach((field) => {
            const input = bannerTextInput(n, field);
            if (input) input.value = data['banner_' + n + '_' + field] || '';
          });
        }
      }
window.fetchHero = fetchHero;
    } catch (_) { /* ignore */ }
  }

  async function saveHero() {
    const payload = {
      hero_1: hero1 ? hero1.value.trim() : '',
      hero_2: hero2 ? hero2.value.trim() : '',
      hero_3: hero3 ? hero3.value.trim() : '',
      hero_4: hero4 ? hero4.value.trim() : ''
    };
    for (let n = 1; n <= 4; n++) {
      ['tag', 'title', 'sub'].forEach((field) => {
        const input = bannerTextInput(n, field);
        payload['banner_' + n + '_' + field] = input ? input.value.trim() : '';
      });
    }
    const res = await fetch('/admin/config/hero', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || 'No se pudo guardar hero');
    }
    return res.json();
  }

  function renderGallery(items) {
    if (!gallery) return;
    gallery.innerHTML = '';
    if (!items || items.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.innerHTML = '<h3>Sin imÃ¡genes</h3><p>Sube una imagen para comenzar.</p>';
      gallery.appendChild(empty);
      return;
    }
    for (const it of items) {
      const node = tpl.content.firstElementChild.cloneNode(true);
      const img = node.querySelector('.thumb');
      const title = node.querySelector('.title');
      const path = node.querySelector('.path');
      img.src = it.path;
      img.alt = it.alt_text || it.title || 'Imagen';
      title.textContent = it.title || '';
      path.textContent = it.path || '';
      gallery.appendChild(node);
    }
  }

  // Duplicate uploadImage function and event listeners removed - using the ones above

  if (btnRefresh) {
    btnRefresh.addEventListener('click', () => window.refreshGallery && window.refreshGallery());
  }

  // Copy path button (event delegation)
  if (gallery) {
    gallery.addEventListener('click', async (e) => {
      const btn = e.target.closest('.btn-copy');
      if (!btn) return;
      const meta = btn.closest('.meta');
      const pathEl = meta && meta.querySelector('.path');
      const text = pathEl ? pathEl.textContent : '';
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        toast('Ruta copiada al portapapeles');
      } catch (_) {
        toast('No se pudo copiar la ruta');
      }
    });
  }

  // =====================
  // Image thumbnail dropdown (used everywhere)
  // =====================
  let _imgDropdownCache = null;
  async function getImageList() {
    if (_imgDropdownCache) return _imgDropdownCache;
    try {
      const res = await fetch('/admin/images/list');
      _imgDropdownCache = await res.json();
    } catch (_) { _imgDropdownCache = []; }
    return _imgDropdownCache || [];
  }
  function invalidateImageCache() { _imgDropdownCache = null; }

  function createImageDropdown(currentPath, onSelect) {
    const wrap = document.createElement('div');
    wrap.className = 'img-dropdown-wrap';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'img-dropdown-btn';
    const preview = document.createElement('img');
    preview.className = 'img-dropdown-preview';
    preview.src = currentPath || '';
    preview.alt = '';
    if (!currentPath) preview.style.display = 'none';
    const label = document.createElement('span');
    label.className = 'img-dropdown-label';
    label.textContent = currentPath ? 'Cambiar imagen' : 'Elegir imagen';
    const arrow = document.createElement('span');
    arrow.className = 'img-dropdown-arrow';
    arrow.textContent = '\u25BC';
    btn.append(preview, label, arrow);

    const panel = document.createElement('div');
    panel.className = 'img-dropdown-panel';

    wrap.append(btn, panel);
    wrap._hiddenInput = null;
    wrap._currentPath = currentPath || '';

    function closePanel() { panel.classList.remove('open'); }

    btn.addEventListener('click', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (panel.classList.contains('open')) { closePanel(); return; }
      // Close any other open dropdowns
      document.querySelectorAll('.img-dropdown-panel.open').forEach(p => p.classList.remove('open'));
      panel.innerHTML = '';
      const imgs = await getImageList();
      if (!imgs.length) { panel.innerHTML = '<div style="padding:12px;color:#94a3b8;font-size:12px;grid-column:1/-1;">Sin im\u00e1genes</div>'; }
      imgs.forEach(it => {
        const opt = document.createElement('div');
        opt.className = 'img-dropdown-option';
        if (it.path === wrap._currentPath) opt.classList.add('selected');
        const img = document.createElement('img');
        img.src = it.path;
        img.alt = it.title || '';
        img.loading = 'lazy';
        opt.appendChild(img);
        opt.addEventListener('click', (ev) => {
          ev.stopPropagation();
          wrap._currentPath = it.path;
          preview.src = it.path;
          preview.style.display = '';
          label.textContent = 'Cambiar imagen';
          if (wrap._hiddenInput) wrap._hiddenInput.value = it.path;
          if (onSelect) onSelect(it.path);
          closePanel();
        });
        panel.appendChild(opt);
      });
      panel.classList.add('open');
    });

    document.addEventListener('click', (e) => {
      if (!wrap.contains(e.target)) closePanel();
    });

    return wrap;
  }

  // Helper: mount a config image dropdown into a slot, wiring it to a hidden input
  function mountConfigDropdown(slotId, hiddenInput, onSelect) {
    const slot = document.getElementById(slotId);
    if (!slot || !hiddenInput) return;
    const dd = createImageDropdown(hiddenInput.value || '', (path) => {
      hiddenInput.value = path;
      if (onSelect) onSelect(path);
    });
    dd._hiddenInput = hiddenInput;
    slot.appendChild(dd);
    // Keep dropdown in sync when value loaded async
    hiddenInput._imgDropdown = dd;
  }
  function syncDropdown(input) {
    if (input && input._imgDropdown) {
      const dd = input._imgDropdown;
      dd._currentPath = input.value || '';
      const prev = dd.querySelector('.img-dropdown-preview');
      const lbl = dd.querySelector('.img-dropdown-label');
      if (prev) { prev.src = input.value || ''; prev.style.display = input.value ? '' : 'none'; }
      if (lbl) lbl.textContent = input.value ? 'Cambiar imagen' : 'Elegir imagen';
    }
  }

  // Mount config image dropdowns (Logo auto-saves on pick)
  mountConfigDropdown('slot-logo', inputLogo, async (path) => {
    try {
      const res = await fetch('/admin/config/logo', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ logo_path: path }) });
      if (!res.ok) throw new Error();
      toast('Logo actualizado');
    } catch (_) { toast('No se pudo guardar el logo', 'error'); }
  });
  // Mid-Banner auto-saves on pick
  mountConfigDropdown('slot-mid-banner', inputMidBanner, async (path) => {
    try {
      const res = await fetch('/admin/config/mid_banner', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mid_banner_path: path }) });
      if (!res.ok) throw new Error();
      toast('Banner actualizado');
    } catch (_) { toast('No se pudo guardar el banner', 'error'); }
  });
  mountConfigDropdown('slot-thanks-image', inputThanksImage);
  // Imagen de fondo del home — auto-guarda al elegir
  mountConfigDropdown('slot-bg-image', inputBgImage, async (path) => {
    try {
      const res = await fetch('/admin/config/bg_image', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ bg_image_path: path }) });
      if (!res.ok) throw new Error();
      toast('Imagen de fondo actualizada');
    } catch (_) { toast('No se pudo guardar la imagen de fondo', 'error'); }
  });
  mountConfigDropdown('slot-hero-1', hero1);
  mountConfigDropdown('slot-hero-2', hero2);
  mountConfigDropdown('slot-hero-3', hero3);
  mountConfigDropdown('slot-hero-4', hero4);
  mountConfigDropdown('slot-pm-image', pmImage);
  mountConfigDropdown('slot-binance-image', binImage);
  mountConfigDropdown('slot-pm-qr-image', pmQrImage);
  mountConfigDropdown('slot-binance-qr-image', binQrImage);

  // Package creation form dropdown
  {
    const slot = document.getElementById('pkg-image-dropdown-slot');
    if (slot && pkgImage) {
      const dd = createImageDropdown('', (path) => { pkgImage.value = path; });
      dd._hiddenInput = pkgImage;
      slot.appendChild(dd);
      pkgImage._imgDropdown = dd;
    }
  }

  // Save payments
  if (btnSavePayments) {
    btnSavePayments.addEventListener('click', async () => {
      try {
        btnSavePayments.disabled = true;
        const resp = await savePayments();
        if (resp && resp.ok) {
          if (resp.saved) applyPaymentsData(resp.saved);
          toast('Métodos de pago guardados', 'success');
          showPaySection(activePayMethodView || 'pm');
        } else {
          toast('Guardado, pero respuesta inesperada');
        }
      } catch (e) {
        toast(e.message || 'No se pudo guardar');
      } finally {
        btnSavePayments.disabled = false;
      }
    });
  }

  // Save hero (carousel)
  if (btnSaveHero) {
    btnSaveHero.addEventListener('click', async () => {
      try {
        btnSaveHero.disabled = true;
        const resp = await saveHero();
        if (resp && resp.ok) {
          toast('Carrusel guardado');
          await fetchHero();
        } else {
          toast('Guardado, pero respuesta inesperada');
        }
      } catch (e) {
        toast(e.message || 'No se pudo guardar hero');
      } finally {
        btnSaveHero.disabled = false;
      }
    });
  }
  // Packages CRUD
  // =====================
  function renderPackagesList(items) {
    if (!pkgList) return;
    const grpSpec = pkgList.querySelector('#pkg-group-special');
    const grpNorm = pkgList.querySelector('#pkg-group-normal');
    const accSpec = grpSpec && grpSpec.querySelector('.pkg-accordion');
    const accNorm = grpNorm && grpNorm.querySelector('.pkg-accordion');
    if (accSpec) accSpec.innerHTML = '';
    if (accNorm) accNorm.innerHTML = '';
    if (!items || items.length === 0) {
      const target = accNorm || pkgList;
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.innerHTML = '<h3>Sin paquetes</h3><p>Crea uno nuevo para comenzar.</p>';
      target.appendChild(empty);
      if (grpSpec) grpSpec.hidden = true;
      return;
    }

    let specCount = 0;
    items.forEach(p => {
      const category = (p.category || 'mobile');
      const isGift = category === 'gift';
      const card = document.createElement('div');
      card.className = 'pkg-card';
      card.dataset.id = String(p.id || '');
      let catClass = 'pkg-badge--mobile';
      let catLabel = 'MOBILE';
      if (isGift) {
        catClass = 'pkg-badge--gift';
        catLabel = 'GIFT CARD';
      } else if (category === 'other') {
        catLabel = 'OTROS SERVICIOS';
      }
      const activeClass = p.active ? 'pkg-badge--active' : 'pkg-badge--inactive';
      const activeTxt = p.active ? 'Activo' : 'Inactivo';
      card.innerHTML = `
        <div class="pkg-card-head">
          <img class="pkg-card-thumb" src="${p.image_path}" alt="${p.name}">
          <div class="pkg-card-info">
            <div class="pkg-card-name">${p.name}</div>
            <div class="pkg-card-badges">
              <span class="pkg-badge ${catClass}">${catLabel}</span>
              <span class="pkg-badge ${activeClass}">${activeTxt}</span>
            </div>
          </div>
          <div class="pkg-card-actions">
            <button class="btn btn-drag" data-id="${p.id}" type="button" title="Arrastrar">\u2195</button>
            <button class="btn btn-delete" data-id="${p.id}" type="button">Eliminar</button>
          </div>
        </div>
        <details class="pkg-card-edit">
          <summary class="pkg-edit-toggle">Editar</summary>
          <div class="pkg-edit-body">
            <input class="edit-special-desc" type="hidden" value="${(p.special_description || '').replace(/"/g, '&quot;')}">
            <div class="pkg-edit-section-label">Datos del paquete</div>
            <div class="pkg-edit-grid">
              <div class="pkg-edit-field"><label>Nombre</label><input class="edit-name" type="text" value="${p.name}" /></div>
              <div class="pkg-edit-field"><label>Categor\u00eda</label>
                <select class="edit-category">
                  <option value="mobile" ${p.category === 'mobile' ? 'selected' : ''}>Juegos Mobile</option>
                  <option value="gift" ${p.category === 'gift' ? 'selected' : ''}>Gift Cards</option>
                  <option value="other" ${p.category === 'other' ? 'selected' : ''}>Otros Servicios</option>
                </select>
              </div>
            </div>
            <div class="pkg-edit-grid pkg-edit-grid--1">
              <div class="pkg-edit-field"><label>Descripci\u00f3n</label><textarea class="edit-desc" rows="2">${p.description || ''}</textarea></div>
            </div>
            <div class="pkg-edit-grid pkg-edit-grid--2">
              <div class="pkg-edit-field"><label>Subcat A</label><input class="edit-subcat-a" type="text" value="${(p.subcat_label_a || 'Diamantes')}" placeholder="Diamantes" /></div>
              <div class="pkg-edit-field"><label>Subcat B</label><input class="edit-subcat-b" type="text" value="${(p.subcat_label_b || 'Tarjetas')}" placeholder="Tarjetas" /></div>
            </div>
            <div class="pkg-edit-grid pkg-edit-grid--3">
              <div class="pkg-edit-field"><label>Imagen</label>
                <div class="pkg-img-dropdown-slot"></div>
                <input class="edit-image" type="hidden" value="${p.image_path}" />
              </div>
              <div class="pkg-edit-field" style="display:flex;flex-direction:column;justify-content:center;">
                <label>Activo</label>
                <label class="pkg-toggle"><input class="edit-active" type="checkbox" ${p.active ? 'checked' : ''} /><span class="pkg-toggle-label">${p.active ? 'S\u00ed' : 'No'}</span></label>
              </div>
              <div class="pkg-edit-field" style="display:flex;flex-direction:column;justify-content:center;">
                <label>Zona ID</label>
                <label class="pkg-toggle"><input class="edit-requires-zone" type="checkbox" ${p.requires_zone_id ? 'checked' : ''} /><span class="pkg-toggle-label">Requerida</span></label>
              </div>
              <div class="pkg-edit-field" style="display:flex;flex-direction:column;justify-content:center;">
                <label>Entrega PIN</label>
                <label class="pkg-toggle"><input class="edit-direct-pin" type="checkbox" ${p.direct_to_pin ? 'checked' : ''} /><span class="pkg-toggle-label">Entrega directa de PIN (Gift Card)</span></label>
              </div>
            </div>

            <div class="pkg-edit-section-label">Items de este paquete</div>
            <div class="game-items" data-gid="${p.id}">
              <div class="items-list"></div>
              <div class="pkg-new-item">
                <div class="pkg-edit-field"><label>T\u00edtulo</label><input class="new-item-title" type="text" placeholder="Nuevo item" /></div>
                <div class="pkg-edit-field"><label>Subtítulo (opc.)</label><input class="new-item-subtitle" type="text" placeholder="+10 Extra" /></div>
                <div class="pkg-edit-field"><label>Precio</label><input class="new-item-price" type="number" step="0.01" min="0" placeholder="0.00" /></div>
                <div class="pkg-edit-field"><label>Puntos</label><input class="new-item-points" type="number" step="1" min="0" placeholder="0" /></div>
                <div class="pkg-edit-field" style="display:flex;align-items:end;"><button class="btn btn-item-create" type="button">+ Agregar</button></div>
                <div class="pkg-new-item-extras">
                  <div class="pkg-edit-field" style="flex:1;min-width:180px;"><label>Icono (opc.)</label>
                    <div class="item-icon-dropdown-slot"></div><input class="new-item-icon" type="hidden">
                  </div>
                  <label class="pkg-edit-field" style="flex:0 auto;"><span>Subcat B</span>
                    <input class="new-item-subcat-b" type="checkbox" />
                  </label>
                </div>
              </div>
            </div>

            <div class="pkg-edit-actions">
              <button class="btn primary btn-save-all" data-id="${p.id}" type="button">Guardar todo</button>
              <button class="btn btn-delete" data-id="${p.id}" type="button">Eliminar paquete</button>
            </div>
          </div>
        </details>
      `;
      // Bind image dropdown for package image
      const imgInput = card.querySelector('.edit-image');
      const imgSlot = card.querySelector('.pkg-img-dropdown-slot');
      if (imgSlot && imgInput) {
        const dd = createImageDropdown(p.image_path, (path) => { imgInput.value = path; });
        dd._hiddenInput = imgInput;
        imgSlot.appendChild(dd);
      }
      // Bind icon dropdown for new item form
      const newIconSlot = card.querySelector('.pkg-new-item-extras .item-icon-dropdown-slot');
      const newIconInput = card.querySelector('.new-item-icon');
      if (newIconSlot && newIconInput) {
        const dd2 = createImageDropdown('', (path) => { newIconInput.value = path; });
        dd2._hiddenInput = newIconInput;
        newIconSlot.appendChild(dd2);
      }
      // Enable drag via handle and persist on drop
      const dragHandle = card.querySelector('.btn-drag');
      if (dragHandle) {
        dragHandle.addEventListener('mousedown', () => { try { card.setAttribute('draggable', 'true'); } catch(_) {} });
        ['mouseup','mouseleave','blur'].forEach(ev => dragHandle.addEventListener(ev, () => { try { card.removeAttribute('draggable'); } catch(_) {} }));
      }
      card.addEventListener('dragstart', (ev) => {
        card.classList.add('dragging');
        try { ev.dataTransfer.setData('text/plain', card.dataset.id || ''); } catch(_) {}
      });
      card.addEventListener('dragend', async () => {
        card.classList.remove('dragging');
        try { card.removeAttribute('draggable'); } catch(_) {}
        try { await savePkgOrder(); toast('Orden guardado'); } catch(e) { toast('No se pudo guardar el orden', 'error'); }
      });
      // Auto-load items when <details> opens
      const detailsEl = card.querySelector('details.pkg-card-edit');
      if (detailsEl) {
        detailsEl.addEventListener('toggle', () => {
          if (detailsEl.open) {
            const game = card.querySelector('.game-items');
            if (game) loadGameItems(game, game.getAttribute('data-gid'));
          }
        });
      }
      if (isGift && accSpec) { accSpec.appendChild(card); specCount++; }
      else if (accNorm) { accNorm.appendChild(card); }
      else { pkgList.appendChild(card); }
    });
    if (grpSpec) grpSpec.hidden = specCount === 0;
    const containers = [accSpec, accNorm, pkgList].filter(Boolean);
    containers.forEach(container => {
      container.addEventListener('dragover', (e) => {
        e.preventDefault();
        const dragging = document.querySelector('.pkg-card.dragging');
        if (!dragging) return;
        const afterEl = getDragAfterElement(container, e.clientY);
        if (afterEl == null) container.appendChild(dragging);
        else container.insertBefore(dragging, afterEl);
      });
    });
  }

// Save hero (carousel)
if (btnSaveHero) {
  btnSaveHero.addEventListener('click', async () => {
    try {
      btnSaveHero.disabled = true;
      const resp = await saveHero();
      if (resp && resp.ok) {
        toast('Carrusel guardado');
        await fetchHero();
      } else {
        toast('Guardado, pero respuesta inesperada');
      }
    } catch (e) {
      toast(e.message || 'No se pudo guardar hero');
    } finally {
      btnSaveHero.disabled = false;
    }
  });
}

  // Fetch and render packages
  async function fetchPackages() {
    try {
      const res = await fetch('/admin/packages');
      const data = await res.json();
      if (data && data.ok) renderPackagesList(data.packages);
      else renderPackagesList([]);
    } catch (_) {
      if (pkgList) pkgList.innerHTML = '<div class="empty-state"><p>Error</p></div>';
    }
  }

  // =====================
  // Config: Mobile Legends package ID (Smile.One verification)
  // =====================
  const inputMlPackageId = document.getElementById('ml-package-id');
  const inputMlSmilePid = document.getElementById('ml-smile-pid');
  const btnSaveMlPackageId = document.getElementById('btn-save-ml-package-id');

  async function fetchMlPackageId() {
    try {
      const [res1, res2] = await Promise.all([
        fetch('/admin/config/ml_package_id'),
        fetch('/admin/config/ml_smile_pid')
      ]);
      const data1 = await res1.json();
      const data2 = await res2.json();
      if (res1.ok && data1 && data1.ok && inputMlPackageId) {
        inputMlPackageId.value = data1.ml_package_id || '';
      }
      if (res2.ok && data2 && data2.ok && inputMlSmilePid) {
        inputMlSmilePid.value = data2.ml_smile_pid || '';
      }
    } catch (_) { /* ignore */ }
  }

  async function saveMlPackageId() {
    const pkgVal = inputMlPackageId ? String(inputMlPackageId.value || '').trim() : '';
    const pidVal = inputMlSmilePid ? String(inputMlSmilePid.value || '').trim() : '';
    await Promise.all([
      fetch('/admin/config/ml_package_id', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ml_package_id: pkgVal })
      }),
      fetch('/admin/config/ml_smile_pid', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ml_smile_pid: pidVal })
      })
    ]);
  }

  if (btnSaveMlPackageId) {
    btnSaveMlPackageId.addEventListener('click', async () => {
      try {
        btnSaveMlPackageId.disabled = true;
        await saveMlPackageId();
        toast('Configuración de Mobile Legends guardada');
      } catch (e) {
        toast(e.message || 'Error');
      } finally {
        btnSaveMlPackageId.disabled = false;
      }
    });
  }

  fetchMlPackageId();

  // =====================
  // Smile.One Connections CRUD
  // =====================
  const soName = document.getElementById('so-name');
  const soPageUrl = document.getElementById('so-page-url');
  const soStorePkg = document.getElementById('so-store-pkg');
  const soSmilePid = document.getElementById('so-smile-pid');
  const soServerId = document.getElementById('so-server-id');
  const soProductSlug = document.getElementById('so-product-slug');
  const soRequiresZone = document.getElementById('so-requires-zone');
  const btnSoCreate = document.getElementById('btn-so-create');
  const btnSoRefresh = document.getElementById('btn-so-refresh');
  const soList = document.getElementById('so-list');

  let _soConnections = [];

  // =====================
  // Verificación de ID por Revendedores (pestaña propia)
  // =====================
  const rvStorePkg = document.getElementById('rv-store-pkg');
  const rvGame = document.getElementById('rv-game');
  const rvList = document.getElementById('rv-list');
  const rvTestGame = document.getElementById('rv-test-game');
  const rvTestUid = document.getElementById('rv-test-uid');
  const rvTestZid = document.getElementById('rv-test-zid');
  const rvTestResult = document.getElementById('rv-test-result');
  let _rvTypes = [];

  const rvEsc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // Sugiere el tipo según el nombre del juego (se puede cambiar a mano)
  function rvGuessType(name) {
    const n = String(name || '').toLowerCase();
    if (/blood/.test(n)) return 'bloodstrike';
    if (/mobile|legends|\bml\b|mlbb/.test(n)) return 'mobilelegends';
    if (/free\s*fire|\bff\b/.test(n)) return 'freefire';
    return '';
  }

  function rvFillTypes(sel) {
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = _rvTypes.map(t => `<option value="${rvEsc(t.key)}">${rvEsc(t.label)}${t.requires_zone ? ' (con Zona ID)' : ''}</option>`).join('');
    if (prev) sel.value = prev;
  }

  function renderRevVerify(data) {
    _rvTypes = data.types || [];
    rvFillTypes(rvGame);
    rvFillTypes(rvTestGame);
    const warn = document.getElementById('rv-warning');
    if (warn) warn.style.display = data.configured ? 'none' : 'block';
    if (!rvList) return;
    const games = data.games || [];
    if (!games.length) {
      rvList.innerHTML = '<div class="empty-state"><h3>Ningún juego activo</h3><p>Elige un juego arriba y pulsa Activar.</p></div>';
      return;
    }
    rvList.innerHTML = games.map(g => `
      <div class="order-item" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">
        <div>
          <div class="order-id">${rvEsc(g.name)} <span class="badge approved">ACTIVA</span></div>
          <div style="color:#94a3b8;font-size:13px;">Juego #${g.store_package_id} · verifica como ${rvEsc(g.game_label)}${g.requires_zone ? ' (pide Zona ID)' : ''}</div>
        </div>
        <button class="btn btn-rv-off" type="button" data-gid="${g.store_package_id}" data-name="${rvEsc(g.name)}">Desactivar</button>
      </div>`).join('');
  }

  async function fetchRevVerify() {
    try {
      const [rvRes, pkRes] = await Promise.all([fetch('/admin/rev-verify'), fetch('/admin/packages')]);
      const data = await rvRes.json();
      const pk = await pkRes.json().catch(() => ({}));
      if (!rvRes.ok || !data.ok) throw new Error(data.error || 'No se pudo cargar');
      if (rvStorePkg && pk && pk.ok) {
        const prev = rvStorePkg.value;
        rvStorePkg.innerHTML = '<option value="">— Selecciona un juego —</option>' + (pk.packages || [])
          .map(p => `<option value="${p.id}">${rvEsc(p.name)}${p.active ? '' : ' (inactivo)'}</option>`).join('');
        if (prev) rvStorePkg.value = prev;
      }
      renderRevVerify(data);
    } catch (e) {
      if (rvList) rvList.innerHTML = `<div class="empty-state"><p>${rvEsc(e.message || 'Error')}</p></div>`;
    }
  }

  if (rvStorePkg) {
    rvStorePkg.addEventListener('change', () => {
      const txt = rvStorePkg.options[rvStorePkg.selectedIndex]?.text || '';
      const guess = rvGuessType(txt);
      if (guess && rvGame) rvGame.value = guess;
    });
  }

  const btnRvActivate = document.getElementById('btn-rv-activate');
  if (btnRvActivate) {
    btnRvActivate.addEventListener('click', async () => {
      const gid = rvStorePkg ? rvStorePkg.value : '';
      const game = rvGame ? rvGame.value : '';
      if (!gid) { toast('Elige el juego de la tienda'); return; }
      if (!game) { toast('Elige el tipo de verificación'); return; }
      try {
        btnRvActivate.disabled = true;
        const res = await fetch('/admin/rev-verify', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ store_package_id: Number(gid), game }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo activar');
        renderRevVerify(data);
        toast('Verificación activada');
      } catch (e) {
        toast(e.message || 'Error');
      } finally {
        btnRvActivate.disabled = false;
      }
    });
  }

  if (rvList) {
    rvList.addEventListener('click', async (ev) => {
      const btn = ev.target.closest('.btn-rv-off');
      if (!btn) return;
      if (!confirm(`¿Desactivar la verificación de ID en "${btn.dataset.name}"?`)) return;
      try {
        btn.disabled = true;
        const res = await fetch(`/admin/rev-verify/${btn.dataset.gid}`, { method: 'DELETE' });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || 'No se pudo desactivar');
        renderRevVerify(data);
        toast('Verificación desactivada');
      } catch (e) {
        btn.disabled = false;
        toast(e.message || 'Error');
      }
    });
  }

  if (rvTestGame && rvTestZid) {
    rvTestGame.addEventListener('change', () => {
      const t = _rvTypes.find(x => x.key === rvTestGame.value);
      rvTestZid.style.display = t && t.requires_zone ? '' : 'none';
    });
  }

  const btnRvTest = document.getElementById('btn-rv-test');
  if (btnRvTest) {
    btnRvTest.addEventListener('click', async () => {
      const uid = (rvTestUid ? rvTestUid.value : '').trim();
      if (!uid) { toast('Escribe un ID'); return; }
      if (rvTestResult) { rvTestResult.style.color = '#94a3b8'; rvTestResult.textContent = 'Consultando... (la primera vez puede tardar hasta 45 s)'; }
      try {
        btnRvTest.disabled = true;
        const res = await fetch('/admin/rev-verify/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ game: rvTestGame ? rvTestGame.value : '', uid, zid: rvTestZid ? rvTestZid.value.trim() : '' }),
        });
        const data = await res.json().catch(() => ({}));
        if (rvTestResult) {
          rvTestResult.style.color = data.ok ? '#86efac' : '#fca5a5';
          rvTestResult.textContent = data.ok ? `✔ ${data.nick}` : `✖ ${data.error || 'Error'}`;
        }
      } catch (e) {
        if (rvTestResult) { rvTestResult.style.color = '#fca5a5'; rvTestResult.textContent = e.message || 'Error'; }
      } finally {
        btnRvTest.disabled = false;
      }
    });
  }

  const btnRvRefresh = document.getElementById('btn-rv-refresh');
  if (btnRvRefresh) btnRvRefresh.addEventListener('click', fetchRevVerify);

  async function fetchSmileOneConnections() {
    try {
      const res = await fetch('/admin/smileone/connections');
      const data = await res.json();
      if (!res.ok || !data.ok) return;
      _soConnections = data.connections || [];
      renderSmileOneConnections();
    } catch (_) { /* ignore */ }
  }

  function renderSmileOneConnections() {
    if (!soList) return;
    if (!_soConnections.length) {
      soList.innerHTML = '<div class="empty-state"><h3>Sin conexiones</h3><p>Agrega conexiones a Smile.One para verificar IDs de jugadores automáticamente.</p></div>';
      return;
    }
    soList.innerHTML = _soConnections.map(c => {
      const badge = c.active
        ? '<span style="color:#22c55e; font-weight:700;">Activa</span>'
        : '<span style="color:#ef4444; font-weight:700;">Inactiva</span>';
      const zoneBadge = c.requires_zone
        ? '<span style="background:rgba(59,130,246,0.15); color:#93c5fd; padding:2px 8px; border-radius:4px; font-size:11px;">Zona ID</span>'
        : '';
      return `
        <div class="order-tile" data-so-id="${c.id}" style="margin-bottom:10px;">
          <div class="row-head" style="cursor:pointer;" onclick="this.parentElement.classList.toggle('open')">
            <div>
              <div class="order-id" style="font-size:15px;">${c.name} ${zoneBadge}</div>
              <div class="order-meta">
                <span>Paquete tienda: <strong>#${c.store_package_id}</strong></span>
                <span style="margin-left:12px;">PID: <strong>${c.smile_pid || '—'}</strong></span>
                <span style="margin-left:12px;">Slug: <strong>${c.product_slug || '—'}</strong></span>
                <span style="margin-left:12px;">${badge}</span>
              </div>
            </div>
          </div>
          <div class="row-body" style="display:none; padding:12px 16px; border-top:1px solid rgba(255,255,255,0.06);">
            <div style="font-size:13px; color:#94a3b8; margin-bottom:10px; word-break:break-all;">
              URL: <code>${c.page_url}</code><br>
              Server ID: <code>${c.server_id || '-1'}</code>
            </div>
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
              <button class="btn" type="button" onclick="toggleSmileOneActive(${c.id}, ${!c.active})">${c.active ? 'Desactivar' : 'Activar'}</button>
              <button class="btn" type="button" style="border-color:rgba(239,68,68,0.5); color:#fca5a5;" onclick="deleteSmileOneConn(${c.id})">Eliminar</button>
            </div>
          </div>
        </div>`;
    }).join('');
    // Toggle open/close
    soList.querySelectorAll('.order-tile').forEach(tile => {
      const head = tile.querySelector('.row-head');
      const body = tile.querySelector('.row-body');
      if (head && body) {
        head.addEventListener('click', () => {
          const open = body.style.display !== 'none';
          body.style.display = open ? 'none' : 'block';
        });
      }
    });
  }

  window.toggleSmileOneActive = async function(id, active) {
    try {
      await fetch(`/admin/smileone/connections/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ active })
      });
      toast(active ? 'Conexión activada' : 'Conexión desactivada');
      fetchSmileOneConnections();
    } catch (e) { toast(e.message || 'Error'); }
  };

  window.deleteSmileOneConn = async function(id) {
    if (!confirm('¿Eliminar esta conexión?')) return;
    try {
      await fetch(`/admin/smileone/connections/${id}`, { method: 'DELETE' });
      toast('Conexión eliminada');
      fetchSmileOneConnections();
    } catch (e) { toast(e.message || 'Error'); }
  };

  if (btnSoCreate) {
    btnSoCreate.addEventListener('click', async () => {
      const name = soName ? soName.value.trim() : '';
      const pageUrl = soPageUrl ? soPageUrl.value.trim() : '';
      const storePkg = soStorePkg ? soStorePkg.value.trim() : '';
      const smilePid = soSmilePid ? soSmilePid.value.trim() : '';
      const serverId = soServerId ? soServerId.value.trim() : '-1';
      const productSlug = soProductSlug ? soProductSlug.value.trim() : '';
      const requiresZone = soRequiresZone ? soRequiresZone.checked : false;
      if (!name || !pageUrl || !storePkg) {
        toast('Nombre, URL y Paquete son requeridos');
        return;
      }
      try {
        btnSoCreate.disabled = true;
        const res = await fetch('/admin/smileone/connections', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, page_url: pageUrl, store_package_id: storePkg, smile_pid: smilePid, server_id: serverId, product_slug: productSlug, requires_zone: requiresZone })
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          toast(data.error || 'Error al crear');
          return;
        }
        toast('Conexión creada');
        if (soName) soName.value = '';
        if (soPageUrl) soPageUrl.value = '';
        if (soStorePkg) soStorePkg.value = '';
        if (soSmilePid) soSmilePid.value = '';
        if (soServerId) soServerId.value = '-1';
        if (soProductSlug) soProductSlug.value = '';
        if (soRequiresZone) soRequiresZone.checked = false;
        fetchSmileOneConnections();
      } catch (e) {
        toast(e.message || 'Error');
      } finally {
        btnSoCreate.disabled = false;
      }
    });
  }

  if (btnSoRefresh) btnSoRefresh.addEventListener('click', fetchSmileOneConnections);

  function filterPackagesBySelect() {
    const sel = pkgSelect ? String(pkgSelect.value || '') : '';
    const items = pkgList ? pkgList.querySelectorAll('.pkg-card') : [];
    if (!items || items.length === 0) return;
    if (!sel) {
      // Hide all until user selects
      items.forEach(el => { el.style.display = 'none'; el.classList.remove('open'); });
      return;
    }
    items.forEach(el => {
      const match = (el.dataset && el.dataset.id) === sel;
      el.style.display = match ? '' : 'none';
      if (match) {
        el.classList.add('open');
        try { el.scrollIntoView({ behavior: 'auto', block: 'start' }); } catch(_) {}
      } else {
        el.classList.remove('open');
      }
    });
  }
  if (pkgSelect) {
    pkgSelect.addEventListener('change', filterPackagesBySelect);
  }

  // Create a new store package
  async function createPackage() {
    const name = (pkgName && pkgName.value.trim()) || '';
    const image_path = (pkgImage && pkgImage.value.trim()) || '';
    const category = (pkgCategory && pkgCategory.value) || 'mobile';
    const description = (pkgDesc && pkgDesc.value.trim()) || '';
    const requires_zone_id = !!(pkgRequires && pkgRequires.checked);
    const direct_to_pin = !!(pkgDirectPin && pkgDirectPin.checked);
    const subcat_label_a = (pkgSubcatA && pkgSubcatA.value.trim()) || 'Diamantes';
    const subcat_label_b = (pkgSubcatB && pkgSubcatB.value.trim()) || 'Tarjetas';
    if (!name || !image_path) {
      toast('Nombre e imagen requeridos');
      throw new Error('Nombre e imagen requeridos');
    }
    const res = await fetch('/admin/packages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, image_path, category, description, requires_zone_id, direct_to_pin, subcat_label_a, subcat_label_b })
    });
    const text = await res.text();
    let data;
    try { data = JSON.parse(text); } catch (_) { throw new Error('Respuesta inválida: ' + text.substring(0, 100)); }
    if (!res.ok || !data.ok) {
      throw new Error(data.error || ('Error ' + res.status));
    }
    return data;
  }

  if (btnPackagesRefresh) {
    btnPackagesRefresh.addEventListener('click', fetchPackages);
  }
  if (btnCreatePkg) {
    btnCreatePkg.addEventListener('click', async () => {
      try {
        btnCreatePkg.disabled = true;
        await createPackage();
        toast('Paquete creado', 'success');
        if (pkgName) pkgName.value = '';
        if (pkgImage) { pkgImage.value = ''; syncDropdown(pkgImage); }
        if (pkgDesc) pkgDesc.value = '';
        if (pkgRequires) pkgRequires.checked = false;
        if (pkgDirectPin) pkgDirectPin.checked = false;
        await fetchPackages();
      } catch (e) {
        toast(e.message || 'No se pudo crear', 'error');
      } finally {
        btnCreatePkg.disabled = false;
      }
    });
  }
  if (pkgList) {
    pkgList.addEventListener('click', async (e) => {
      const btnDel = e.target.closest('.btn-delete');
      const btnSaveAll = e.target.closest('.btn-save-all');
      const btnItemCreate = e.target.closest('.btn-item-create');
      const btnItemDelete = e.target.closest('.btn-item-delete');
      const btnSpecialDescSave = e.target.closest('.btn-special-desc-save');

      // Save single special description for the package
      if (btnSpecialDescSave) {
        const pkg = btnSpecialDescSave.closest('.pkg-card');
        const game = btnSpecialDescSave.closest('.game-items');
        const gid = (pkg && pkg.getAttribute('data-id')) || (game && game.getAttribute('data-gid'));
        if (!gid) { toast('No se encontr\u00f3 el ID del juego'); return; }
        const textEl = (pkg || game).querySelector('.special-desc');
        const editSpecDesc = pkg ? pkg.querySelector('.edit-special-desc') : null;
        const special_description = textEl ? textEl.value.trim() : '';
        try {
          btnSpecialDescSave.disabled = true;
          const res = await fetch(`/admin/packages/${gid}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ special_description })
          });
          if (!res.ok) throw new Error('No se pudo guardar');
          if (editSpecDesc) editSpecDesc.value = special_description;
          toast('Descripci\u00f3n guardada');
        } catch (err) {
          toast(err.message || 'Error al guardar descripci\u00f3n');
        } finally {
          btnSpecialDescSave.disabled = false;
        }
        return;
      }
      if (btnDel) {
        const id = btnDel.getAttribute('data-id');
        if (!id) return;
        try {
          btnDel.disabled = true;
          const res = await fetch(`/admin/packages/${id}`, { method: 'DELETE' });
          if (!res.ok) throw new Error('No se pudo eliminar');
          await fetchPackages();
        } catch (err) {
          toast(err.message || 'Error al eliminar');
        } finally {
          btnDel.disabled = false;
        }
        return;
      }

      // === SAVE ALL: package info + all items in one go ===
      if (btnSaveAll) {
        const id = btnSaveAll.getAttribute('data-id');
        if (!id) return;
        const card = btnSaveAll.closest('.pkg-card');
        if (!card) return;
        const nameEl = card.querySelector('.edit-name');
        const catEl = card.querySelector('.edit-category');
        const imgEl = card.querySelector('.edit-image');
        const descEl = card.querySelector('.edit-desc');
        const activeEl = card.querySelector('.edit-active');
        const rzEl = card.querySelector('.edit-requires-zone');
        const dpEl = card.querySelector('.edit-direct-pin');
        const specDescEl = card.querySelector('.edit-special-desc');
        const specialDescTextarea = card.querySelector('.special-desc');
        const subcatAEl = card.querySelector('.edit-subcat-a');
        const subcatBEl = card.querySelector('.edit-subcat-b');
        const pkgPayload = {
          name: nameEl ? nameEl.value.trim() : '',
          category: catEl ? catEl.value : 'mobile',
          image_path: imgEl ? imgEl.value.trim() : '',
          description: descEl ? descEl.value.trim() : '',
          requires_zone_id: rzEl ? !!rzEl.checked : false,
          direct_to_pin: dpEl ? !!dpEl.checked : false,
          active: activeEl ? !!activeEl.checked : true,
          subcat_label_a: subcatAEl ? subcatAEl.value.trim() : 'Diamantes',
          subcat_label_b: subcatBEl ? subcatBEl.value.trim() : 'Tarjetas'
        };
        if (specialDescTextarea) {
          pkgPayload.special_description = specialDescTextarea.value.trim();
        } else if (specDescEl) {
          pkgPayload.special_description = specDescEl.value;
        }
        // Collect all item rows
        const itemRows = card.querySelectorAll('.pkg-item-row');
        const itemsPayload = [];
        let posicion = 0;
        itemRows.forEach(row => {
          const itemId = row.getAttribute('data-id');
          if (!itemId) return;
          const titleEl = row.querySelector('.it-title');
          const subtitleEl = row.querySelector('.it-subtitle');
          const priceEl = row.querySelector('.it-price');
          const pointsEl = row.querySelector('.it-points');
          const specialEl = row.querySelector('.it-special');
          const noDiscountEl = row.querySelector('.it-no-discount');
          const iconEl = row.querySelector('.it-icon');
          const subcatBEl = row.querySelector('.it-subcat-b');
          const activeEl = row.querySelector('.it-active');
          itemsPayload.push({
            id: parseInt(itemId, 10),
            title: titleEl ? titleEl.value.trim() : '',
            subtitle: subtitleEl ? subtitleEl.value.trim() : '',
            price: priceEl ? parseFloat(priceEl.value || '0') : 0,
            points_reward: pointsEl ? (parseInt(pointsEl.value || '0', 10) || 0) : 0,
            sticker: specialEl && specialEl.checked ? 'special' : '',
            no_discount: noDiscountEl ? !!noDiscountEl.checked : false,
            is_subcat_b: subcatBEl ? !!subcatBEl.checked : false,
            icon_path: iconEl ? iconEl.value.trim() : '',
            ...(activeEl ? { active: !!activeEl.checked } : {}),
            sort_order: ++posicion
          });
        });
        try {
          btnSaveAll.disabled = true;
          // Save package info
          const resPkg = await fetch(`/admin/packages/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(pkgPayload)
          });
          if (!resPkg.ok) throw new Error('No se pudo guardar el paquete');
          // Bulk save items
          if (itemsPayload.length > 0) {
            const resItems = await fetch(`/admin/package/${id}/items/bulk`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ items: itemsPayload })
            });
            if (!resItems.ok) throw new Error('No se pudieron guardar los items');
          }
          toast('Todo guardado', 'success');
          await fetchPackages();
        } catch (err) {
          toast(err.message || 'Error al guardar');
        } finally {
          btnSaveAll.disabled = false;
        }
        return;
      }

      // Create new item
      if (btnItemCreate) {
        const game = btnItemCreate.closest('.game-items');
        const gid = game && game.getAttribute('data-gid');
        const titleEl = game && game.querySelector('.new-item-title');
        const subtitleEl = game && game.querySelector('.new-item-subtitle');
        const priceEl = game && game.querySelector('.new-item-price');
        const pointsEl = game && game.querySelector('.new-item-points');
        const iconEl = game && game.querySelector('.new-item-icon');
        const subcatBEl = game && game.querySelector('.new-item-subcat-b');
        const title = titleEl ? titleEl.value.trim() : '';
        const subtitle = subtitleEl ? subtitleEl.value.trim() : '';
        const price = priceEl ? parseFloat(priceEl.value || '0') : 0;
        const points_reward = pointsEl ? (parseInt(pointsEl.value || '0', 10) || 0) : 0;
        const icon_path = iconEl ? iconEl.value.trim() : '';
        const is_subcat_b = subcatBEl ? !!subcatBEl.checked : false;
        if (!gid || !title) { toast('T\u00edtulo requerido'); return; }
        try {
          btnItemCreate.disabled = true;
          const res = await fetch(`/admin/package/${gid}/items`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title, subtitle, price, points_reward, icon_path, is_subcat_b })
          });
          if (!res.ok) throw new Error('No se pudo crear');
          if (titleEl) titleEl.value = '';
          if (subtitleEl) subtitleEl.value = '';
          if (priceEl) priceEl.value = '';
          if (pointsEl) pointsEl.value = '';
          if (iconEl) iconEl.value = '';
          await loadGameItems(game, gid);
        } catch (err) {
          toast(err.message || 'Error al crear');
        } finally {
          btnItemCreate.disabled = false;
        }
        return;
      }
      // Delete item
      if (btnItemDelete) {
        const row = btnItemDelete.closest('.pkg-item-row');
        const id = row && row.getAttribute('data-id');
        if (!id) return;
        try {
          btnItemDelete.disabled = true;
          const res = await fetch(`/admin/package/item/${id}`, { method: 'DELETE' });
          if (!res.ok) throw new Error('No se pudo eliminar');
          const game = btnItemDelete.closest('.game-items');
          const gid = game && game.getAttribute('data-gid');
          await loadGameItems(game, gid);
        } catch (err) {
          toast(err.message || 'Error al eliminar');
        } finally {
          btnItemDelete.disabled = false;
        }
        return;
      }
    });
  }

  // Helpers for game items rendering
  // Mover un paquete arriba/abajo entre las filas de su juego. El orden se guarda con 'Guardar'.
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest('.btn-item-move');
    if (!btn) return;
    const row = btn.closest('.pkg-item-row');
    if (!row || !row.getAttribute('data-id')) return;
    const hermano = (el, dir) => {
      let x = dir === 'up' ? el.previousElementSibling : el.nextElementSibling;
      while (x && !(x.classList.contains('pkg-item-row') && x.getAttribute('data-id'))) {
        x = dir === 'up' ? x.previousElementSibling : x.nextElementSibling;
      }
      return x;
    };
    const dir = btn.getAttribute('data-dir');
    const destino = hermano(row, dir);
    if (!destino) return;
    if (dir === 'up') destino.before(row); else destino.after(row);
    row.style.outline = '1px solid #10b981';
    setTimeout(() => { row.style.outline = ''; }, 600);
    if (typeof toast === 'function') toast('Orden cambiado. Pulsa Guardar para aplicarlo en la tienda.');
  });

  async function loadGameItems(gameContainer, gid) {
    if (!gameContainer || !gid) return;
    const list = gameContainer.querySelector('.items-list');
    if (!list) return;
    list.innerHTML = '<div class="empty-state"><p>Cargando...</p></div>';
    try {
      const res = await fetch(`/admin/package/${gid}/items`);
      const data = await res.json();
      if (!data || !data.ok) throw new Error('No se pudo cargar');
      renderItemsList(list, data.items || []);
    } catch (err) {
      list.innerHTML = `<div class="empty-state"><p>${err.message || 'Error'}</p></div>`;
    }
  }

  function renderItemsList(list, items) {
    list.innerHTML = '';
    if (!items || items.length === 0) {
      list.innerHTML = '<div class="empty-state"><p>Sin paquetes para este juego.</p></div>';
      return;
    }
    const specials = items.filter(it => (it.sticker || '').toLowerCase() === 'special');
    const normals = items.filter(it => (it.sticker || '').toLowerCase() !== 'special');
    const addRow = (it) => {
      const row = document.createElement('div');
      row.className = 'pkg-item-row';
      row.setAttribute('data-id', it.id);
      row.innerHTML = `
        <label class="pkg-edit-field"><span>T\u00edtulo</span>
          <input class="it-title" type="text" value="${it.title || ''}" placeholder="T\u00edtulo" />
        </label>
        <label class="pkg-edit-field"><span>Subtítulo</span>
          <input class="it-subtitle" type="text" value="${it.subtitle || ''}" placeholder="+10 Extra" />
        </label>
        <label class="pkg-edit-field"><span>Precio</span>
          <input class="it-price" type="number" step="0.01" min="0" value="${Number(it.price || 0)}" placeholder="Precio" />
        </label>
        <label class="pkg-edit-field"><span>Puntos</span>
          <input class="it-points" type="number" step="1" min="0" value="${Number(it.points_reward || 0)}" placeholder="0" title="Puntos que gana el comprador con este paquete" />
        </label>
        <div class="pkg-item-extras">
          <div class="pkg-edit-field" style="flex:0 auto;"><span>Posición</span>
            <div style="display:flex;gap:4px;">
              <button class="btn btn-item-move" type="button" data-dir="up" title="Subir" aria-label="Subir paquete">↑</button>
              <button class="btn btn-item-move" type="button" data-dir="down" title="Bajar" aria-label="Bajar paquete">↓</button>
            </div>
          </div>
          <label class="pkg-edit-field" style="flex:0 auto;" title="Si está desmarcado, el paquete no se muestra en la tienda"><span>Activo</span>
            <input class="it-active" type="checkbox" ${it.active !== false ? 'checked' : ''}/>
          </label>
          <label class="pkg-edit-field" style="flex:0 auto;"><span>Especial</span>
            <input class="it-special" type="checkbox" ${(it.sticker||'').toLowerCase()==='special' ? 'checked' : ''}/>
          </label>
          <label class="pkg-edit-field" style="flex:0 auto;"><span>No desc.</span>
            <input class="it-no-discount" type="checkbox" ${it.no_discount ? 'checked' : ''}/>
          </label>
          <label class="pkg-edit-field" style="flex:0 auto;"><span>Subcat B</span>
            <input class="it-subcat-b" type="checkbox" ${it.is_subcat_b ? 'checked' : ''}/>
          </label>
          <label class="pkg-edit-field" style="flex:1;"><span>Icono</span>
            <div class="it-icon-wrap">
              <div class="item-icon-dropdown-slot"></div>
              <input class="it-icon" type="hidden" value="${it.icon_path || ''}">
            </div>
          </label>
          <button class="btn btn-item-delete" type="button" style="align-self:flex-end;">Eliminar</button>
        </div>
      `;
      return row;
    };
    if (specials.length > 0) specials.forEach(it => list.appendChild(addRow(it)));
    if (specials.length > 0) {
      const pkgRoot = list.closest('.pkg-card');
      const pkgDescInput = pkgRoot ? pkgRoot.querySelector('.edit-special-desc') : null;
      const wrap = document.createElement('div');
      wrap.className = 'pkg-item-row';
      wrap.innerHTML = `
        <div class="pkg-edit-section-label">Descripci\u00f3n para paquetes especiales</div>
        <textarea class="special-desc" style="width:100%; min-height:90px;">${pkgDescInput ? (pkgDescInput.value || '') : ''}</textarea>
        <div style="margin-top:6px;">
          <button class="btn btn-special-desc-save" type="button">Guardar descripci\u00f3n</button>
        </div>
      `;
      list.appendChild(wrap);
    }
    if (normals.length > 0) {
      if (specials.length > 0) {
        const sep = document.createElement('div');
        sep.className = 'pkg-edit-section-label';
        sep.textContent = 'Items normales';
        list.appendChild(sep);
      }
      normals.forEach(it => list.appendChild(addRow(it)));
    }
    // Initialize icon dropdowns for all item rows
    list.querySelectorAll('.item-icon-dropdown-slot').forEach(slot => {
      const hiddenInput = slot.parentElement && slot.parentElement.querySelector('.it-icon');
      if (!hiddenInput) return;
      const dd = createImageDropdown(hiddenInput.value || '', (path) => { hiddenInput.value = path; });
      dd._hiddenInput = hiddenInput;
      slot.appendChild(dd);
    });
  }
});

// ── Capture modal (comprobante viewer) ──────────────────────────────────────
function openCaptureModal(url) {
  var modal = document.getElementById('captureModal');
  var img = document.getElementById('capturePreviewImg');
  if (!modal || !img) return;
  // Mover el modal al body para que position:fixed no sea afectado por transform en padres
  if (modal.parentElement !== document.body) {
    document.body.appendChild(modal);
  }
  img.src = url;
  modal.style.display = 'flex';
}
function closeCaptureModal() {
  var modal = document.getElementById('captureModal');
  var img = document.getElementById('capturePreviewImg');
  if (img) img.src = '';
  if (modal) modal.style.display = 'none';
}

// ── Usuarios registrados (datos + puntos) y Ruleta de puntos ────────────────
document.addEventListener('DOMContentLoaded', function () {
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // ===== Usuarios =====
  var usersList = document.getElementById('users-list');
  var usersSearch = document.getElementById('users-search');
  var btnUsersRefresh = document.getElementById('btn-users-refresh');
  var usersLoaded = false;

  function fmtDate(iso) {
    if (!iso) return '';
    var d = new Date(iso.endsWith('Z') || /[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + 'Z');
    if (isNaN(d.getTime())) return '';
    return d.toLocaleDateString('es-VE', { timeZone: 'America/Caracas', day: '2-digit', month: '2-digit', year: '2-digit' });
  }

  async function fetchUsers() {
    if (!usersList) return;
    var q = usersSearch ? usersSearch.value.trim() : '';
    usersList.innerHTML = '<div class="empty-state"><p>Cargando usuarios...</p></div>';
    try {
      var res = await fetch('/admin/users' + (q ? ('?q=' + encodeURIComponent(q)) : ''));
      var data = await res.json();
      if (!data || !data.ok) throw new Error((data && data.error) || 'No se pudo cargar');
      renderUsers(data.users || []);
    } catch (err) {
      usersList.innerHTML = '<div class="empty-state"><p>' + esc(err.message || 'Error') + '</p></div>';
    }
  }

  function renderUsers(users) {
    if (!users.length) {
      usersList.innerHTML = '<div class="empty-state"><p>No hay usuarios que coincidan.</p></div>';
      return;
    }
    var head = '<div style="display:grid; grid-template-columns: 2fr 1.5fr 1.2fr 90px 80px 90px; gap:8px; padding:8px 10px; font-size:11px; font-weight:800; text-transform:uppercase; letter-spacing:.04em; color:#64748b;">' +
      '<div>Correo</div><div>Nombre</div><div>Teléfono</div><div>Puntos</div><div>Registro</div><div></div></div>';
    var rows = users.map(function (u) {
      return '<div class="user-admin-row" data-id="' + u.id + '" style="display:grid; grid-template-columns: 2fr 1.5fr 1.2fr 90px 80px 90px; gap:8px; align-items:center; padding:8px 10px; border:1px solid rgba(148,163,184,.18); border-radius:10px; margin-bottom:6px;">' +
        '<input class="ua-email" type="email" value="' + esc(u.email) + '" style="width:100%; padding:6px 8px; border:1px solid #cbd5e1; border-radius:6px; min-width:0;" />' +
        '<input class="ua-name" type="text" value="' + esc(u.name) + '" placeholder="Sin nombre" style="width:100%; padding:6px 8px; border:1px solid #cbd5e1; border-radius:6px; min-width:0;" />' +
        '<input class="ua-phone" type="text" value="' + esc(u.phone) + '" placeholder="—" style="width:100%; padding:6px 8px; border:1px solid #cbd5e1; border-radius:6px; min-width:0;" />' +
        '<input class="ua-points" type="number" min="0" step="1" value="' + (u.points || 0) + '" style="width:100%; padding:6px 8px; border:1px solid #cbd5e1; border-radius:6px; min-width:0;" title="Puntos para la ruleta" />' +
        '<div style="font-size:12px; color:#64748b;">' + esc(fmtDate(u.created_at)) + '</div>' +
        '<button class="btn btn-user-save" type="button">Guardar</button>' +
        '</div>';
    }).join('');
    usersList.innerHTML = '<div style="overflow-x:auto; min-width:0;"><div style="min-width:720px;">' + head + rows + '</div></div>';
  }

  if (usersList) {
    usersList.addEventListener('click', async function (e) {
      var btn = e.target.closest('.btn-user-save');
      if (!btn) return;
      var row = btn.closest('.user-admin-row');
      var id = row && row.getAttribute('data-id');
      if (!id) return;
      var payload = {
        email: (row.querySelector('.ua-email') || {}).value || '',
        name: (row.querySelector('.ua-name') || {}).value || '',
        phone: (row.querySelector('.ua-phone') || {}).value || '',
        points: parseInt((row.querySelector('.ua-points') || {}).value || '0', 10) || 0
      };
      btn.disabled = true;
      btn.textContent = '...';
      try {
        var res = await fetch('/admin/users/' + id, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        var data = await res.json().catch(function () { return {}; });
        if (!res.ok || !data.ok) throw new Error((data && data.error) || 'No se pudo guardar');
        btn.textContent = '✓ Listo';
        setTimeout(function () { btn.textContent = 'Guardar'; btn.disabled = false; }, 1400);
      } catch (err) {
        btn.textContent = 'Guardar';
        btn.disabled = false;
        alert(err.message || 'No se pudo guardar el usuario');
      }
    });
  }

  if (btnUsersRefresh) btnUsersRefresh.addEventListener('click', fetchUsers);
  if (usersSearch) {
    usersSearch.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); fetchUsers(); }
    });
  }
  // Cargar al abrir la pestaña por primera vez
  document.querySelectorAll('[data-target="#tab-users"]').forEach(function (tabBtn) {
    tabBtn.addEventListener('click', function () {
      if (!usersLoaded) { usersLoaded = true; fetchUsers(); }
    });
  });

  // ===== Ruleta de puntos (una por juego) =====
  var rlTargetGame = document.getElementById('rl-target-game');
  var rlEnabled = document.getElementById('rl-enabled');
  var rlCost = document.getElementById('rl-cost-input');
  var rlSpins = document.getElementById('rl-spins-input');
  var rlGameSelect = document.getElementById('rl-game-select');
  var rlItemSelect = document.getElementById('rl-item-select');
  var btnAddPrize = document.getElementById('btn-rl-add-prize');
  var rlPrizesList = document.getElementById('rl-prizes-list');
  var rlCounterInfo = document.getElementById('rl-counter-info');
  var btnSaveRuleta = document.getElementById('btn-save-ruleta');
  var btnResetCounter = document.getElementById('btn-rl-reset-counter');
  var rlSaveStatus = document.getElementById('rl-save-status');
  var rlLoaded = false;
  var rlPrizes = []; // [{item_id, title, game}]

  function renderRuletaPrizes() {
    if (!rlPrizesList) return;
    if (!rlPrizes.length) {
      rlPrizesList.innerHTML = '<span style="color:#64748b; font-size:13px;">Sin premios todavía.</span>';
      return;
    }
    rlPrizesList.innerHTML = rlPrizes.map(function (p, i) {
      return '<div style="display:flex; align-items:center; gap:8px; border:1px solid rgba(148,163,184,.25); border-radius:8px; padding:6px 10px;">' +
        '<span style="flex:1; min-width:0; font-size:13px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">' +
        esc(p.title) + (p.game ? ' <span style="color:#64748b;">· ' + esc(p.game) + '</span>' : '') +
        '</span>' +
        '<button class="btn btn-rl-remove" data-index="' + i + '" type="button" style="padding:2px 10px;">✕</button>' +
        '</div>';
    }).join('');
  }

  if (rlPrizesList) {
    rlPrizesList.addEventListener('click', function (e) {
      var btn = e.target.closest('.btn-rl-remove');
      if (!btn) return;
      var idx = parseInt(btn.getAttribute('data-index') || '-1', 10);
      if (idx >= 0) {
        rlPrizes.splice(idx, 1);
        renderRuletaPrizes();
      }
    });
  }

  async function loadRuletaItems(gid) {
    if (!rlItemSelect) return;
    rlItemSelect.innerHTML = '<option value="">— Elegir paquete —</option>';
    if (!gid) return;
    try {
      var res = await fetch('/admin/package/' + gid + '/items');
      var data = await res.json();
      (data && data.items || []).forEach(function (it) {
        var opt = document.createElement('option');
        opt.value = it.id;
        opt.textContent = it.title + (it.subtitle ? (' ' + it.subtitle) : '');
        rlItemSelect.appendChild(opt);
      });
    } catch (e) { /* silencioso */ }
  }

  var rlSavedList = document.getElementById('rl-saved-list');
  var rlSavedPager = document.getElementById('rl-saved-pager');
  var rlSavedAll = [];
  var rlSavedPage = 1;
  var RL_SAVED_PER_PAGE = 10;

  function renderSavedRuletasPage() {
    if (!rlSavedList) return;
    if (!rlSavedAll.length) {
      rlSavedList.innerHTML = '<span style="color:#64748b; font-size:13px;">Ningún juego tiene ruleta configurada todavía.</span>';
      if (rlSavedPager) rlSavedPager.innerHTML = '';
      return;
    }
    var totalPages = Math.max(1, Math.ceil(rlSavedAll.length / RL_SAVED_PER_PAGE));
    if (rlSavedPage > totalPages) rlSavedPage = totalPages;
    if (rlSavedPage < 1) rlSavedPage = 1;
    var start = (rlSavedPage - 1) * RL_SAVED_PER_PAGE;
    var rows = rlSavedAll.slice(start, start + RL_SAVED_PER_PAGE);
    rlSavedList.innerHTML = rows.map(function (r) {
      var estado = r.enabled
        ? '<span style="color:#16a34a; font-weight:800;">Activa</span>'
        : '<span style="color:#94a3b8; font-weight:800;">Apagada</span>';
      var premios = (r.prizes && r.prizes.length) ? r.prizes.map(esc).join(' · ') : 'Sin premios';
      return '<div style="border:1px solid rgba(148,163,184,.25); border-radius:10px; padding:8px 10px; display:grid; gap:4px; min-width:0;">' +
        '<div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">' +
        '<strong style="font-size:13px;">' + esc(r.game) + '</strong>' + estado +
        '<span style="color:#64748b; font-size:12px;">' + r.cost_points + ' pts/giro · gana 1 de ' + r.spins_to_win + ' · lleva ' + r.spin_counter + ' giros</span>' +
        '<button class="btn btn-rl-edit" data-gid="' + r.gid + '" type="button" style="margin-left:auto; padding:2px 10px;">Editar</button>' +
        '</div>' +
        '<div style="color:#475569; font-size:12px; overflow:hidden; text-overflow:ellipsis;">Premios: ' + premios + '</div>' +
        '</div>';
    }).join('');
    if (rlSavedPager) {
      rlSavedPager.innerHTML = totalPages > 1
        ? '<div style="display:flex; align-items:center; gap:8px; justify-content:flex-end; flex-wrap:wrap;">' +
          '<button class="btn" type="button" data-rlspage="prev"' + (rlSavedPage <= 1 ? ' disabled' : '') + '>« Anterior</button>' +
          '<span style="font-size:12px; color:#94a3b8;">Página ' + rlSavedPage + ' de ' + totalPages + ' · ' + rlSavedAll.length + ' ruletas</span>' +
          '<button class="btn" type="button" data-rlspage="next"' + (rlSavedPage >= totalPages ? ' disabled' : '') + '>Siguiente »</button>' +
          '</div>'
        : '';
    }
  }

  if (rlSavedPager) {
    rlSavedPager.addEventListener('click', function (e) {
      var btn = e.target.closest('[data-rlspage]');
      if (!btn || btn.disabled) return;
      rlSavedPage += (btn.getAttribute('data-rlspage') === 'next' ? 1 : -1);
      renderSavedRuletasPage();
    });
  }

  async function loadSavedRuletas() {
    if (!rlSavedList) return;
    try {
      var res = await fetch('/admin/config/ruleta/all');
      var data = await res.json();
      rlSavedAll = (data && data.ruletas) || [];
      rlSavedPage = 1;
      renderSavedRuletasPage();
    } catch (e) {
      rlSavedList.innerHTML = '<span style="color:#64748b; font-size:13px;">No se pudo cargar el resumen.</span>';
      if (rlSavedPager) rlSavedPager.innerHTML = '';
    }
  }

  if (rlSavedList) {
    rlSavedList.addEventListener('click', function (e) {
      var btn = e.target.closest('.btn-rl-edit');
      if (!btn) return;
      var gid = btn.getAttribute('data-gid');
      if (rlTargetGame) rlTargetGame.value = gid;
      loadRuletaForGame(gid);
      if (rlSaveStatus) rlSaveStatus.textContent = '';
    });
  }

  async function loadRuleta() {
    loadSavedRuletas();
    // Poblar los selects de juegos (juego de la ruleta + juego del premio)
    try {
      var res = await fetch('/admin/packages');
      var data = await res.json();
      var pkgs = (data && data.packages) || [];
      [rlTargetGame, rlGameSelect].forEach(function (sel) {
        if (!sel) return;
        sel.innerHTML = '<option value="">— Elegir juego —</option>';
        pkgs.forEach(function (p) {
          var opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name;
          sel.appendChild(opt);
        });
      });
    } catch (e) { /* silencioso */ }
  }

  async function loadRuletaForGame(gid) {
    rlPrizes = [];
    renderRuletaPrizes();
    if (rlEnabled) rlEnabled.checked = false;
    if (rlCost) rlCost.value = '';
    if (rlSpins) rlSpins.value = '';
    if (rlCounterInfo) rlCounterInfo.textContent = '';
    if (!gid) return;
    try {
      var res = await fetch('/admin/config/ruleta?gid=' + gid);
      var cfg = await res.json();
      if (!cfg || !cfg.ok) return;
      if (rlEnabled) rlEnabled.checked = !!cfg.enabled;
      if (rlCost) rlCost.value = cfg.cost_points != null ? cfg.cost_points : '';
      if (rlSpins) rlSpins.value = cfg.spins_to_win != null ? cfg.spins_to_win : '';
      if (rlCounterInfo) rlCounterInfo.textContent = 'Giros desde el último premio en este juego: ' + (cfg.spin_counter || 0) + '.';
      rlPrizes = (cfg.prizes || []).map(function (p) {
        return { item_id: p.item_id, title: p.title || ('Item ' + p.item_id), game: p.game || '' };
      });
      renderRuletaPrizes();
      // Por comodidad, el selector de premios arranca en el mismo juego
      if (rlGameSelect && !rlGameSelect.value) {
        rlGameSelect.value = String(gid);
        loadRuletaItems(gid);
      }
    } catch (e) { /* silencioso */ }
  }

  if (rlTargetGame) {
    rlTargetGame.addEventListener('change', function () {
      loadRuletaForGame(rlTargetGame.value);
    });
  }

  if (rlGameSelect) {
    rlGameSelect.addEventListener('change', function () {
      loadRuletaItems(rlGameSelect.value);
    });
  }

  if (btnAddPrize) {
    btnAddPrize.addEventListener('click', function () {
      var itemId = rlItemSelect ? parseInt(rlItemSelect.value || '0', 10) : 0;
      if (!itemId) {
        if (rlSaveStatus) rlSaveStatus.textContent = 'Elige un juego y un paquete para agregarlo.';
        return;
      }
      if (rlPrizes.some(function (p) { return Number(p.item_id) === itemId; })) {
        if (rlSaveStatus) rlSaveStatus.textContent = 'Ese premio ya está en la lista.';
        return;
      }
      var itemText = rlItemSelect.options[rlItemSelect.selectedIndex].textContent || ('Item ' + itemId);
      var gameText = (rlGameSelect && rlGameSelect.selectedIndex > 0)
        ? rlGameSelect.options[rlGameSelect.selectedIndex].textContent : '';
      rlPrizes.push({ item_id: itemId, title: itemText, game: gameText });
      renderRuletaPrizes();
      if (rlSaveStatus) rlSaveStatus.textContent = 'Recuerda guardar la ruleta.';
    });
  }

  async function saveRuleta(extra) {
    var gid = rlTargetGame ? parseInt(rlTargetGame.value || '0', 10) : 0;
    if (!gid) {
      if (rlSaveStatus) rlSaveStatus.textContent = 'Elige primero el juego de la ruleta.';
      return false;
    }
    var payload = {
      gid: gid,
      enabled: rlEnabled ? rlEnabled.checked : false,
      cost_points: rlCost ? (parseInt(rlCost.value || '0', 10) || 0) : 0,
      spins_to_win: rlSpins ? (parseInt(rlSpins.value || '0', 10) || 0) : 0,
      prize_item_ids: rlPrizes.map(function (p) { return p.item_id; })
    };
    if (extra) Object.assign(payload, extra);
    if (payload.enabled && !payload.prize_item_ids.length) {
      if (rlSaveStatus) rlSaveStatus.textContent = 'Agrega al menos un premio antes de activarla.';
      return false;
    }
    if (rlSaveStatus) rlSaveStatus.textContent = 'Guardando...';
    try {
      var res = await fetch('/admin/config/ruleta', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      var data = await res.json().catch(function () { return {}; });
      if (!res.ok || !data.ok) throw new Error((data && data.error) || 'No se pudo guardar');
      if (rlSaveStatus) rlSaveStatus.textContent = '✓ Ruleta guardada';
      setTimeout(function () { if (rlSaveStatus) rlSaveStatus.textContent = ''; }, 2500);
      loadRuletaForGame(payload.gid);
      loadSavedRuletas();
      return true;
    } catch (err) {
      if (rlSaveStatus) rlSaveStatus.textContent = err.message || 'Error al guardar';
      return false;
    }
  }

  if (btnSaveRuleta) {
    btnSaveRuleta.addEventListener('click', async function () {
      btnSaveRuleta.disabled = true;
      await saveRuleta(null);
      btnSaveRuleta.disabled = false;
    });
  }

  if (btnResetCounter) {
    btnResetCounter.addEventListener('click', async function () {
      btnResetCounter.disabled = true;
      await saveRuleta({ reset_counter: true });
      btnResetCounter.disabled = false;
    });
  }

  // Cargar la config al abrir la pestaña Minijuegos (donde vive la suite)
  document.querySelectorAll('[data-target="#tab-minigames"]').forEach(function (tabBtn) {
    tabBtn.addEventListener('click', function () {
      if (!rlLoaded) { rlLoaded = true; loadRuleta(); }
    });
  });

  // ===== Suite de Ruletas (modal con Ruleta Gracias + Ruleta de Puntos) =====
  var suiteModal = document.getElementById('ruleta-suite-modal');
  var btnOpenSuite = document.getElementById('btn-open-ruleta-suite');
  var btnCloseSuite = document.getElementById('ruleta-suite-close');

  function openRuletaSuite() {
    if (!suiteModal) return;
    // Mover el modal al body: position:fixed se rompe con transform/opacity en padres
    if (suiteModal.parentElement !== document.body) {
      document.body.appendChild(suiteModal);
    }
    suiteModal.style.display = 'flex';
    if (!rlLoaded) { rlLoaded = true; loadRuleta(); }
    else loadSavedRuletas();
  }

  function closeRuletaSuite() {
    if (suiteModal) suiteModal.style.display = 'none';
  }

  if (btnOpenSuite) btnOpenSuite.addEventListener('click', openRuletaSuite);
  if (btnCloseSuite) btnCloseSuite.addEventListener('click', closeRuletaSuite);
  if (suiteModal) {
    suiteModal.addEventListener('click', function (e) {
      if (e.target === suiteModal) closeRuletaSuite();
    });
  }
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && suiteModal && suiteModal.style.display === 'flex') closeRuletaSuite();
  });

  document.querySelectorAll('.suite-tab').forEach(function (tabBtn) {
    tabBtn.addEventListener('click', function () {
      document.querySelectorAll('.suite-tab').forEach(function (b) {
        b.classList.toggle('primary', b === tabBtn);
      });
      var target = tabBtn.getAttribute('data-pane');
      ['#suite-pane-gracias', '#suite-pane-puntos', '#suite-pane-sorteo'].forEach(function (sel) {
        var pane = document.querySelector(sel);
        // .minigame-grid fija display:grid, así que el atributo hidden no basta
        if (pane) pane.style.display = (sel === target) ? '' : 'none';
      });
      if (target === '#suite-pane-sorteo') loadSorteo();
    });
  });

  // ===== Sorteo diario =====
  var soEnabled = document.getElementById('so-enabled');
  var soGame = document.getElementById('so-game');
  var soItem = document.getElementById('so-item');
  var soWinners = document.getElementById('so-winners');
  var soHour = document.getElementById('so-hour');
  var soStatus = document.getElementById('so-status');
  var soEntries = document.getElementById('so-entries');
  var soDraws = document.getElementById('so-draws');
  var soCurrentLabel = document.getElementById('so-current-label');
  var btnSoSave = document.getElementById('btn-so-save');
  var btnSoDrawNow = document.getElementById('btn-so-draw-now');
  var btnSoRefresh = document.getElementById('btn-so-refresh');
  var soGamesLoaded = false;

  function soSetStatus(t) { if (soStatus) soStatus.textContent = t || ''; }

  async function loadSorteoItems(gid, selected) {
    if (!soItem) return;
    soItem.innerHTML = '<option value="">— Elegir paquete —</option>';
    if (!gid) return;
    try {
      var res = await fetch('/admin/package/' + gid + '/items');
      var data = await res.json();
      (data && data.items || []).forEach(function (it) {
        var opt = document.createElement('option');
        opt.value = it.id;
        opt.textContent = it.title + (it.subtitle ? (' ' + it.subtitle) : '');
        soItem.appendChild(opt);
      });
      if (selected) soItem.value = String(selected);
    } catch (e) { /* silencioso */ }
  }

  async function loadSorteo() {
    try {
      if (!soGamesLoaded && soGame) {
        var pr = await fetch('/admin/packages');
        var pd = await pr.json();
        soGame.innerHTML = '<option value="">— Elegir juego —</option>';
        ((pd && pd.packages) || []).forEach(function (p) {
          var opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name;
          soGame.appendChild(opt);
        });
        soGamesLoaded = true;
      }
      var res = await fetch('/admin/config/sorteo');
      var cfg = await res.json();
      if (cfg && cfg.ok) {
        if (soEnabled) soEnabled.checked = !!cfg.enabled;
        if (soGame) soGame.value = cfg.gid ? String(cfg.gid) : '';
        if (soWinners) soWinners.value = cfg.winners;
        if (soHour) soHour.value = cfg.hour;
        if (soCurrentLabel) soCurrentLabel.textContent = '· ' + cfg.draw_label + ' · ' + cfg.participants + ' registrados';
        await loadSorteoItems(cfg.gid, cfg.prize_item_id);
      }
    } catch (e) { soSetStatus('No se pudo cargar la configuración'); }
    loadSorteoData();
  }

  async function loadSorteoData() {
    try {
      var res = await fetch('/admin/sorteo/data');
      var data = await res.json();
      if (!data || !data.ok) return;
      if (soEntries) {
        soEntries.innerHTML = data.entries.length ? data.entries.map(function (e) {
          return '<div style="display:flex; gap:10px; align-items:center; border:1px solid rgba(148,163,184,.25); border-radius:8px; padding:6px 10px; font-size:13px;">' +
            '<span style="flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;"><strong>' + esc(e.nickname || '—') + '</strong> · ' + esc(e.player_id) + (e.zone_id ? ' (' + esc(e.zone_id) + ')' : '') + '</span>' +
            '<span style="color:#64748b;">' + esc(e.date) + '</span></div>';
        }).join('') : '<span style="color:#64748b; font-size:13px;">Nadie se ha registrado todavía.</span>';
      }
      if (soDraws) {
        soDraws.innerHTML = data.draws.length ? data.draws.map(function (d) {
          var st = d.status === 'running' ? '⏳ En curso' : (d.status === 'empty' ? 'Sin participantes' : '✓ Realizado');
          var rows = (d.winners || []).map(function (w) {
            return '<div style="display:flex; gap:10px; font-size:13px; padding:4px 0; border-top:1px solid rgba(148,163,184,.15);">' +
              '<span style="width:28px; color:#22c55e; font-weight:700;">' + w.pos + 'º</span>' +
              '<span style="flex:1; min-width:0;">' + esc(w.nickname || '—') + ' · ' + esc(w.player_id) + (w.zone_id ? ' (' + esc(w.zone_id) + ')' : '') + '</span>' +
              '<span>' + (w.order_id ? 'Orden #' + w.order_id : 'Sin orden') + '</span>' +
              '<span style="width:90px; text-align:right; color:' + (w.delivered ? '#22c55e' : '#f59e0b') + ';">' + (w.delivered ? 'Entregado' : 'Pendiente') + '</span></div>';
          }).join('');
          return '<div style="border:1px solid rgba(148,163,184,.25); border-radius:8px; padding:8px 10px;">' +
            '<div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; font-size:13px; margin-bottom:4px;">' +
            '<strong>' + esc(d.label) + ' · ' + esc(d.prize) + '</strong>' +
            '<span style="color:#94a3b8;">' + st + ' · ' + d.participants + ' participantes' + (d.drawn_at ? ' · ' + esc(d.drawn_at) : '') + '</span></div>' +
            rows + '</div>';
        }).join('') : '<span style="color:#64748b; font-size:13px;">Todavía no hay sorteos realizados.</span>';
      }
    } catch (e) { /* silencioso */ }
  }

  if (soGame) soGame.addEventListener('change', function () { loadSorteoItems(soGame.value); });
  if (btnSoRefresh) btnSoRefresh.addEventListener('click', loadSorteo);

  if (btnSoSave) {
    btnSoSave.addEventListener('click', async function () {
      btnSoSave.disabled = true;
      soSetStatus('Guardando...');
      try {
        var res = await fetch('/admin/config/sorteo', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            enabled: soEnabled ? soEnabled.checked : false,
            gid: soGame ? parseInt(soGame.value || '0', 10) : 0,
            prize_item_id: soItem ? parseInt(soItem.value || '0', 10) : 0,
            winners: soWinners ? parseInt(soWinners.value || '3', 10) : 3,
            hour: soHour ? parseInt(soHour.value === '' ? '20' : soHour.value, 10) : 20
          })
        });
        var data = await res.json().catch(function () { return {}; });
        if (!res.ok || !data.ok) throw new Error((data && data.error) || 'No se pudo guardar');
        soSetStatus('✓ Sorteo guardado');
        setTimeout(function () { soSetStatus(''); }, 2500);
        loadSorteo();
      } catch (err) {
        soSetStatus(err.message || 'Error al guardar');
      }
      btnSoSave.disabled = false;
    });
  }

  if (btnSoDrawNow) {
    btnSoDrawNow.addEventListener('click', async function () {
      var ok = await showAdminConfirmDialog({
        title: 'Sortear ahora',
        message: 'Se elegirán los ganadores del sorteo en curso con los registrados hasta este momento y se enviarán sus premios. El registro de ese sorteo queda cerrado. ¿Continuar?',
        confirmText: 'Sortear ahora'
      });
      if (!ok) return;
      btnSoDrawNow.disabled = true;
      try {
        var res = await fetch('/admin/sorteo/draw-now', { method: 'POST' });
        var data = await res.json().catch(function () { return {}; });
        if (!res.ok || !data.ok) throw new Error((data && data.error) || 'No se pudo sortear');
        soSetStatus('Sorteando... los resultados aparecen en unos segundos.');
        setTimeout(loadSorteoData, 4000);
        setTimeout(loadSorteoData, 15000);
      } catch (err) {
        soSetStatus(err.message || 'Error al sortear');
      }
      btnSoDrawNow.disabled = false;
    });
  }
});

function showAdminConfirmDialog(options) {
  const config = options || {};
  window.__adminDialogOpen = true;
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.style.position = 'fixed';
    overlay.style.inset = '0';
    overlay.style.background = 'rgba(2,6,23,0.82)';
    overlay.style.zIndex = '10001';
    overlay.style.display = 'flex';
    overlay.style.alignItems = 'center';
    overlay.style.justifyContent = 'center';
    overlay.style.padding = '16px';
    overlay.style.boxSizing = 'border-box';

    const panel = document.createElement('div');
    panel.style.width = '100%';
    panel.style.maxWidth = '520px';
    panel.style.background = '#111827';
    panel.style.border = '1px solid rgba(255,255,255,.1)';
    panel.style.borderRadius = '14px';
    panel.style.boxShadow = '0 20px 60px rgba(0,0,0,.6)';
    panel.style.padding = '18px';
    panel.style.color = '#e2e8f0';

    const title = document.createElement('h3');
    title.textContent = config.title || 'Confirmar accion';
    title.style.margin = '0 0 12px';
    title.style.fontSize = '16px';

    const body = document.createElement('div');
    body.textContent = config.message || 'Confirma esta accion.';
    body.style.whiteSpace = 'pre-wrap';
    body.style.lineHeight = '1.5';
    body.style.fontSize = '14px';
    body.style.color = '#cbd5e1';

    const actions = document.createElement('div');
    actions.style.display = 'flex';
    actions.style.justifyContent = 'flex-end';
    actions.style.gap = '10px';
    actions.style.marginTop = '18px';
    actions.style.flexWrap = 'wrap';

    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'btn';
    cancelBtn.textContent = config.cancelText || 'Cancelar';

    const confirmBtn = document.createElement('button');
    confirmBtn.type = 'button';
    confirmBtn.className = 'btn';
    confirmBtn.textContent = config.confirmText || 'Confirmar';
    confirmBtn.style.background = config.danger ? '#b91c1c' : '#2563eb';
    confirmBtn.style.border = '1px solid rgba(255,255,255,.12)';
    confirmBtn.style.color = '#fff';

    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      window.__adminDialogOpen = false;
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      document.removeEventListener('keydown', onKeyDown, true);
      resolve(result);
    };
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    };

    cancelBtn.addEventListener('click', () => finish(false));
    confirmBtn.addEventListener('click', () => finish(true));
    overlay.addEventListener('click', (event) => {
      if (event.target === overlay) finish(false);
    });
    document.addEventListener('keydown', onKeyDown, true);

    actions.appendChild(cancelBtn);
    actions.appendChild(confirmBtn);
    panel.appendChild(title);
    panel.appendChild(body);
    panel.appendChild(actions);
    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    confirmBtn.focus();
  });
}

function showAdminPinDialog(options) {
  const config = options || {};
  window.__adminDialogOpen = true;
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.style.position = 'fixed';
    overlay.style.inset = '0';
    overlay.style.background = 'rgba(2,6,23,0.82)';
    overlay.style.zIndex = '10002';
    overlay.style.display = 'flex';
    overlay.style.alignItems = 'center';
    overlay.style.justifyContent = 'center';
    overlay.style.padding = '16px';
    overlay.style.boxSizing = 'border-box';

    const panel = document.createElement('div');
    panel.style.width = '100%';
    panel.style.maxWidth = '380px';
    panel.style.background = '#111827';
    panel.style.border = '1px solid rgba(255,255,255,.1)';
    panel.style.borderRadius = '14px';
    panel.style.boxShadow = '0 20px 60px rgba(0,0,0,.6)';
    panel.style.padding = '18px';
    panel.style.color = '#e2e8f0';

    const title = document.createElement('h3');
    title.textContent = config.title || 'PIN requerido';
    title.style.margin = '0 0 12px';
    title.style.fontSize = '16px';

    const body = document.createElement('div');
    body.textContent = config.message || 'Ingresa el PIN de administrador para continuar.';
    body.style.whiteSpace = 'pre-wrap';
    body.style.lineHeight = '1.5';
    body.style.fontSize = '14px';
    body.style.color = '#cbd5e1';
    body.style.marginBottom = '14px';

    const input = document.createElement('input');
    input.type = 'password';
    input.inputMode = 'numeric';
    input.autocomplete = 'off';
    input.placeholder = 'PIN';
    input.style.width = '100%';
    input.style.boxSizing = 'border-box';
    input.style.padding = '10px 12px';
    input.style.borderRadius = '10px';
    input.style.border = '1px solid rgba(255,255,255,.15)';
    input.style.background = '#0b1220';
    input.style.color = '#fff';
    input.style.fontSize = '16px';
    input.style.letterSpacing = '2px';

    const errorMsg = document.createElement('div');
    errorMsg.style.color = '#f87171';
    errorMsg.style.fontSize = '13px';
    errorMsg.style.marginTop = '8px';
    errorMsg.style.minHeight = '16px';

    const actions = document.createElement('div');
    actions.style.display = 'flex';
    actions.style.justifyContent = 'flex-end';
    actions.style.gap = '10px';
    actions.style.marginTop = '14px';
    actions.style.flexWrap = 'wrap';

    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'btn';
    cancelBtn.textContent = 'Cancelar';

    const confirmBtn = document.createElement('button');
    confirmBtn.type = 'button';
    confirmBtn.className = 'btn';
    confirmBtn.textContent = 'Confirmar';
    confirmBtn.style.background = '#2563eb';
    confirmBtn.style.border = '1px solid rgba(255,255,255,.12)';
    confirmBtn.style.color = '#fff';

    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      window.__adminDialogOpen = false;
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      document.removeEventListener('keydown', onKeyDown, true);
      resolve(result);
    };
    const submit = () => {
      const value = (input.value || '').trim();
      if (!value) {
        errorMsg.textContent = 'Ingresa el PIN.';
        return;
      }
      finish(value);
    };
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        finish(null);
      } else if (event.key === 'Enter') {
        event.preventDefault();
        submit();
      }
    };

    cancelBtn.addEventListener('click', () => finish(null));
    confirmBtn.addEventListener('click', submit);
    overlay.addEventListener('click', (event) => {
      if (event.target === overlay) finish(null);
    });
    document.addEventListener('keydown', onKeyDown, true);

    actions.appendChild(cancelBtn);
    actions.appendChild(confirmBtn);
    panel.appendChild(title);
    panel.appendChild(body);
    panel.appendChild(input);
    panel.appendChild(errorMsg);
    panel.appendChild(actions);
    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    input.focus();
  });
}

document.addEventListener('click', function(e) {
  var modal = document.getElementById('captureModal');
  if (modal && e.target === modal) closeCaptureModal();
});
