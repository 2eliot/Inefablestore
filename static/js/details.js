// Details page logic
document.addEventListener('DOMContentLoaded', () => {
  const root = document.getElementById('game-details');
  if (!root) return;
  const gid = root.getAttribute('data-game-id');
  const category = (root.getAttribute('data-category') || '').toLowerCase();
  const requiresZone = (root.getAttribute('data-requires-zone') === '1');
  const isGift = category === 'gift';
  const directToPin = (root.getAttribute('data-direct-pin') === '1');
  // Skip player ID for packages flagged as direct PIN/gift card delivery
  const skipPlayerId = isGift || directToPin;
  const grid = document.getElementById('items-grid');
  const selBox = document.getElementById('selected-box');
  const selTitle = document.getElementById('selected-title');
  const selPrice = document.getElementById('selected-price');
  const sumPrice = document.getElementById('summary-price');
  const btnMore = document.getElementById('btn-more');
  const btnPayBSD = document.getElementById('pay-bsd');
  const btnPayUSD = document.getElementById('pay-usd');
  // Package info (Leer) modal
  const btnLeer = document.getElementById('btn-leer');
  const pkgInfoModal = document.getElementById('pkg-info-modal');
  const pkgInfoContent = document.getElementById('pkg-info-content');
  const btnClosePkgInfo = document.querySelector('[data-close-pkg-info]');
  // Package-level special description source (admin set per package)
  const gameSpecDescEl = document.getElementById('game-special-desc');
  // Mobile footer selection
  const mfs = document.getElementById('mfs');
  const mfsTitle = document.getElementById('mfs-title');
  const mfsPrice = document.getElementById('mfs-price');
  const mfsClose = document.getElementById('mfs-close');
  const mfsPlus = document.getElementById('mfs-plus');
  const mfsMinus = document.getElementById('mfs-minus');
  const mfsQtyVal = document.getElementById('mfs-qty-val');
  // Step 4 inputs
  const inputCustomerId = document.getElementById('customer-id');
  const inputCustomerZone = document.getElementById('customer-zone');
  const btnVerifyPlayer = document.getElementById('btn-verify-player');
  const playerNickname = document.getElementById('player-nickname');
  const btnRightLogin = document.getElementById('btn-right-login');
  const activeLogin = (root.getAttribute('data-active-login') === '1');
  const scrapeEnabled = (root.getAttribute('data-scrape-enabled') === '1');
  const bsPackageId = (root.getAttribute('data-bs-package-id') || '').trim();
  const mlPackageId = (root.getAttribute('data-ml-package-id') || '').trim();
  const isBsPackage = bsPackageId && String(gid) === String(bsPackageId);
  const isMlPackage = mlPackageId && String(gid) === String(mlPackageId);
  // SmileOne dynamic connections (loaded from data attribute or fetched)
  let _soConnectionsRaw = [];
  try { _soConnectionsRaw = JSON.parse(root.getAttribute('data-so-connections') || '[]'); } catch(_){}
  const soConn = _soConnectionsRaw.find(c => String(c.store_package_id) === String(gid));
  const isSoPackage = !!soConn;
  const soRequiresZone = soConn ? !!soConn.requires_zone : false;
  const zoneRequiredForCheckout = requiresZone || isMlPackage || soRequiresZone;
  let verifiedNick = '';
  // Hide Step 1 (player ID) for gift/direct-pin packages and renumber badges/texts
  if (skipPlayerId && inputCustomerId) {
    const stepCard = inputCustomerId.closest('.step-card');
    if (stepCard) stepCard.hidden = true;
    const stepCards = root.querySelectorAll('.details-right .step-card');
    const step2Title = stepCards[1] && stepCards[1].querySelector('.step-title');
    const step3Title = stepCards[2] && stepCards[2].querySelector('.step-title');
    const step4Title = stepCards[3] && stepCards[3].querySelector('.step-title');
    if (step2Title) {
      step2Title.dataset.step = '1';
      step2Title.textContent = 'Selecciona tu producto';
    }
    if (step3Title) {
      step3Title.dataset.step = '2';
      step3Title.textContent = 'Seleccione un método de pago';
    }
    if (step4Title) {
      step4Title.dataset.step = '3';
      step4Title.textContent = 'Finalizar compra';
    }
  }

  function ensureDesktopQty() {
    return;
  }

  // Right small login button opens auth modal (only when active)
  if (activeLogin && btnRightLogin) {
    btnRightLogin.addEventListener('click', () => {
      const modal = document.getElementById('auth-modal');
      if (modal) modal.removeAttribute('hidden');
    });
  }

  // Open/close package info modal via "Leer" button
  if (btnLeer && pkgInfoModal) {
    btnLeer.addEventListener('click', () => {
      pkgInfoModal.removeAttribute('hidden');
    });
  }
  if (btnClosePkgInfo && pkgInfoModal) {
    btnClosePkgInfo.addEventListener('click', () => {
      pkgInfoModal.setAttribute('hidden', '');
    });
  }
  if (pkgInfoModal) {
    pkgInfoModal.addEventListener('click', (e) => {
      if (e.target && e.target.classList && e.target.classList.contains('modal-backdrop')) {
        pkgInfoModal.setAttribute('hidden', '');
      }
    });
  }

  // Quantity controls in mobile footer
  function setQuantity(q) {
    const old = quantity;
    quantity = Math.max(1, Math.min(99, Math.floor(q || 1)));
    if (quantity !== old) {
      if (mfsQtyVal) mfsQtyVal.textContent = String(quantity);
      // Update shown prices when quantity changes
      if (selectedItemIndex >= 0) {
        const it = allItems[selectedItemIndex];
        const total = computeDiscountedTotal(it, quantity);
        if (selPrice) selPrice.textContent = formatPrice(total);
        if (sumPrice) sumPrice.textContent = formatPrice(total);
      }
      updateMobileFooter();
      persistState();
    }
  }
  if (mfsPlus) mfsPlus.addEventListener('click', () => setQuantity((quantity || 1) + 1));
  if (mfsMinus) mfsMinus.addEventListener('click', () => setQuantity((quantity || 1) - 1));

  
  const btnBuy = document.getElementById('btn-buy');
  const inputRefCode = document.getElementById('ref-code');
  const btnApplyRef = document.getElementById('btn-apply-ref');
  const refStatus = document.getElementById('ref-status');
  let validRef = null; // { code, discount, item_discounts?: [{item_id, discount}] }
  let refValidationError = '';
  // Pay modal
  const payModal = document.getElementById('pay-modal');
  const payInfo = document.getElementById('pay-info');
  const payTotalTitle = document.getElementById('pay-total-title');
  const payTimer = document.getElementById('pay-timer');
  const payRef = document.getElementById('pay-ref');
  const btnConfirmPay = document.getElementById('btn-confirm-pay');
  let paymentsCfg = null;
  let countdownId = null;
  let allItems = [];
  let showingAll = false; // only used on mobile
  let isMobile = window.matchMedia('(max-width: 699px)').matches;
  let rate = 0; // BsD per 1 USD
  // Default: show BsD first on mobile footer; USD on desktop until user chooses
  let currency = isMobile ? 'BSD' : 'USD'; // 'USD' or 'BSD'
  let selectedItemIndex = -1;
  let methodChosen = false; // show prices only after choosing a payment method
  let quantity = 1; // selected quantity
  let dqWrap = null; let dqVal = null; let dqPlus = null; let dqMinus = null;
  const MOBILE_PREVIEW_COUNT = 6;
  const MOBILE_GRID_COLUMNS = 2;

  function syncMethodButtonState() {
    if (!btnPayBSD || !btnPayUSD) return;
    if (!methodChosen) {
      btnPayBSD.classList.remove('primary');
      btnPayUSD.classList.remove('primary');
      return;
    }
    if (currency === 'BSD') {
      btnPayBSD.classList.add('primary');
      btnPayUSD.classList.remove('primary');
    } else {
      btnPayUSD.classList.add('primary');
      btnPayBSD.classList.remove('primary');
    }
  }

  syncMethodButtonState();

  // Hide "Ver más" button by default until we know there are more than 6 items
  if (btnMore) {
    btnMore.hidden = true;
    btnMore.style.display = 'none';
  }

  function mobileFooterHeight() {
    try {
      const el = document.getElementById('mfs');
      if (!el) return 0;
      const visible = !el.hasAttribute('hidden') || el.classList.contains('show');
      if (!visible) return 0;
      const r = el.getBoundingClientRect();
      return Math.max(0, r.height || 0);
    } catch (_) { return 0; }
  }

  // Player ID: numeric-only
  if (inputCustomerId) {
    inputCustomerId.addEventListener('input', () => {
      const raw = inputCustomerId.value || '';
      const clean = raw.replace(/\D+/g, '');
      if (raw !== clean) inputCustomerId.value = clean;
    });
  }

  if (inputCustomerZone) {
    inputCustomerZone.addEventListener('input', () => {
      const raw = inputCustomerZone.value || '';
      const clean = raw.replace(/\D+/g, '');
      if (raw !== clean) inputCustomerZone.value = clean;
    });
  }

  if (inputCustomerId && playerNickname && scrapeEnabled && (activeLogin || isBsPackage || isMlPackage || isSoPackage)) {
    let verifying = false;
    let verifyTimer = null;
    let lastVerifyRequested = '';
    let lastVerifySuccess = '';
    let inflightController = null;
    const VERIFY_RETRY_MS = 1200;
    const verifyBtnDefaultText = btnVerifyPlayer ? (btnVerifyPlayer.textContent || 'Verificar') : 'Verificar';

    function verificationKey(uid, zid) {
      if (isMlPackage || soRequiresZone) return `${String(uid || '').trim()}:${String(zid || '').trim()}`;
      return String(uid || '').trim();
    }

    function cacheKey(uid, zid) {
      if (isSoPackage) return `sonick:${gid}:${verificationKey(uid, zid)}`;
      if (isMlPackage) return `mlnick:${verificationKey(uid, zid)}`;
      return `ffnick:${verificationKey(uid, zid)}`;
    }

    function isValidVerifiedNick(nick) {
      const text = String(nick || '').trim();
      if (!text) return false;
      const lower = text.toLowerCase();
      const invalidParts = [
        'id inválido',
        'id invalido',
        'não existe',
        'nao existe',
        'network',
        'conexión de la red',
        'conexao de rede',
        'inténtalo de nuevo',
        'tente novamente',
        'try again',
        'error'
      ];
      return !invalidParts.some(part => lower.includes(part));
    }

    function getCachedNick(uid, zid) {
      try {
        const key = cacheKey(uid, zid);
        const value = (localStorage.getItem(key) || '').toString().trim();
        if (!isValidVerifiedNick(value)) {
          if (value) localStorage.removeItem(key);
          return '';
        }
        return value;
      } catch (_) { return ''; }
    }

    function setCachedNick(uid, nick, zid) {
      try {
        const key = cacheKey(uid, zid);
        const value = String(nick || '').trim();
        if (!value) {
          localStorage.setItem(key, '');
          return;
        }
        if (!isValidVerifiedNick(value)) {
          localStorage.removeItem(key);
          return;
        }
        localStorage.setItem(key, value);
      } catch (_) {}
    }

    function persistVerifiedPlayerContext(uid, zid, nick) {
      try {
        const safeUid = String(uid || '').trim();
        if (!safeUid) return;
        const payload = {
          gid: String(gid || '').trim(),
          uid: safeUid,
          zid: String(zid || '').trim(),
          nick: String(nick || '').trim(),
          ts: Date.now(),
        };
        localStorage.setItem(`checkout_verified_player:${payload.gid}:${payload.uid}`, JSON.stringify(payload));
      } catch (_) {}
    }

    function setNickUIOk(nick) {
      verifiedNick = nick || '';
      try { root.dataset.verifiedNick = verifiedNick; } catch (_) {}
      if (!verifiedNick) return;
      playerNickname.style.display = 'block';
      playerNickname.style.color = '#86efac';
      playerNickname.textContent = `Nick: ${verifiedNick}`;
      if (btnVerifyPlayer) {
        btnVerifyPlayer.textContent = 'Verificado';
        btnVerifyPlayer.disabled = false;
      }
    }

    function setNickUILoading() {
      playerNickname.style.display = 'block';
      playerNickname.style.color = '#94a3b8';
      playerNickname.textContent = 'Verificando...';
      if (btnVerifyPlayer) {
        btnVerifyPlayer.textContent = 'Verificando...';
        btnVerifyPlayer.disabled = true;
      }
    }

    function setNickUIErr(msg) {
      verifiedNick = '';
      try { root.dataset.verifiedNick = ''; } catch (_) {}
      playerNickname.style.display = 'block';
      playerNickname.style.color = '#fca5a5';
      playerNickname.textContent = msg || 'No se pudo verificar';
      if (btnVerifyPlayer) {
        btnVerifyPlayer.textContent = verifyBtnDefaultText;
        btnVerifyPlayer.disabled = false;
      }
    }

    function clearVerifyTimer() {
      if (verifyTimer) {
        clearTimeout(verifyTimer);
        verifyTimer = null;
      }
    }

    function cancelActiveVerification() {
      clearVerifyTimer();
      if (inflightController) {
        try { inflightController.abort(); } catch (_) {}
        inflightController = null;
      }
      verifying = false;
      lastVerifyRequested = '';
    }

    function scheduleVerifyRetry(uid, zid) {
      const targetKey = verificationKey(uid, zid);
      clearVerifyTimer();
      verifyTimer = setTimeout(() => {
        verifyTimer = null;
        const nextUid = (inputCustomerId.value || '').trim();
        const nextZid = (inputCustomerZone ? inputCustomerZone.value : '').trim();
        if (verificationKey(nextUid, nextZid) !== targetKey) return;
        doVerify({ silent: false });
      }, VERIFY_RETRY_MS);
    }

    function shouldKeepVerifying(message, statusCode) {
      const msg = String(message || '').trim();
      if (!msg) return statusCode >= 500 || statusCode === 0;
      if (statusCode >= 500 || statusCode === 0) return true;
      return false;
    }

    async function doVerify(opts) {
      const silent = !!(opts && opts.silent);
      if (verifying) return;
      const uid = (inputCustomerId.value || '').trim();
      const zid = (inputCustomerZone ? inputCustomerZone.value : '').trim();
      if (!uid) {
        if (!silent) setNickUIErr('Ingresa tu ID');
        return;
      }
      if (!/^\d+$/.test(uid)) {
        if (!silent) setNickUIErr('El ID debe ser numérico');
        return;
      }
      if ((isMlPackage || soRequiresZone) && !zid) {
        if (!silent) setNickUIErr('Ingresa tu Zona ID');
        return;
      }
      if ((isMlPackage || soRequiresZone) && !/^\d+$/.test(zid)) {
        if (!silent) setNickUIErr('La Zona ID debe ser numérica');
        return;
      }
      const verifyKey = verificationKey(uid, zid);
      clearVerifyTimer();
      if (verifyKey === lastVerifySuccess) {
        const n0 = getCachedNick(uid, zid);
        if (n0) {
          persistVerifiedPlayerContext(uid, zid, n0);
          setNickUIOk(n0);
        }
        return;
      }
      const cached = getCachedNick(uid, zid);
      if (cached) {
        lastVerifySuccess = verifyKey;
        persistVerifiedPlayerContext(uid, zid, cached);
        setNickUIOk(cached);
        return;
      }
      if (inflightController) {
        try { inflightController.abort(); } catch (_) {}
        inflightController = null;
      }
      inflightController = new AbortController();
      lastVerifyRequested = verifyKey;
      verifying = true;
      if (!silent) {
        setNickUILoading();
      } else {
        setNickUILoading();
      }
      let keepPolling = false;
      let responseStatus = 0;
      try {
        const verifyPath = isSoPackage
          ? '/store/player/verify/smileone'
          : (isMlPackage
            ? '/store/player/verify/mobilelegends'
            : (isBsPackage ? '/store/player/verify/bloodstrike' : '/store/player/verify'));
        const qp = new URLSearchParams({ gid: String(gid || ''), uid: String(uid || '') });
        if (isMlPackage || soRequiresZone) qp.set('zid', String(zid || ''));
        const url = `${verifyPath}?${qp.toString()}`;
        const res = await fetch(url, { signal: inflightController.signal });
        responseStatus = Number(res.status || 0);
        const data = await res.json();
        if (verifyKey !== lastVerifyRequested) return;
        if (!res.ok || !data || !data.ok) throw new Error((data && data.error) || 'No se pudo verificar');
        const nick = (data.nick || '').toString().trim();
        if (!nick) throw new Error('ID no encontrado');
        setCachedNick(uid, nick, zid);
        persistVerifiedPlayerContext(uid, zid, nick);
        lastVerifySuccess = verifyKey;
        setNickUIOk(nick);
      } catch (e) {
        if (e && e.name === 'AbortError') return;
        const msg = (e && e.message) ? e.message : 'No se pudo verificar';
        if (shouldKeepVerifying(msg, responseStatus)) {
          keepPolling = true;
          setNickUILoading();
          scheduleVerifyRetry(uid, zid);
        } else {
          setNickUIErr(msg);
        }
        setCachedNick(uid, '', zid);
      } finally {
        verifying = false;
        if (keepPolling) {
          if (btnVerifyPlayer) {
            btnVerifyPlayer.textContent = 'Verificando...';
            btnVerifyPlayer.disabled = true;
          }
          return;
        }
        if (btnVerifyPlayer) {
          if (String(btnVerifyPlayer.textContent || '').trim() === 'Verificando...') {
            btnVerifyPlayer.textContent = verifyBtnDefaultText;
          }
          btnVerifyPlayer.disabled = false;
        }
      }
    }

    try {
      root.__doVerifyPlayer = doVerify;
    } catch (_) {}

    if (btnVerifyPlayer) btnVerifyPlayer.addEventListener('click', () => doVerify({ silent: false }));
    inputCustomerId.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        doVerify({ silent: false });
      }
    });

    function scheduleSilentVerify() {
      clearVerifyTimer();
      verifyTimer = setTimeout(() => {
        verifyTimer = null;
        doVerify({ silent: true });
      }, 0);
    }

    inputCustomerId.addEventListener('input', () => {
      cancelActiveVerification();
      const uid = (inputCustomerId.value || '').trim();
      if (!uid) {
        verifiedNick = '';
        try { root.dataset.verifiedNick = ''; } catch (_) {}
        playerNickname.style.display = 'none';
        playerNickname.textContent = '';
        if (btnVerifyPlayer) {
          btnVerifyPlayer.textContent = verifyBtnDefaultText;
          btnVerifyPlayer.disabled = false;
        }
        return;
      }
      scheduleSilentVerify();
    });

    if (inputCustomerZone) {
      inputCustomerZone.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          doVerify({ silent: false });
        }
      });
      inputCustomerZone.addEventListener('input', () => {
        cancelActiveVerification();
        verifiedNick = '';
        try { root.dataset.verifiedNick = ''; } catch (_) {}
        if (playerNickname) {
          playerNickname.style.display = 'none';
          playerNickname.textContent = '';
        }
        if (!isMlPackage && !soRequiresZone) return;
        const uid = (inputCustomerId.value || '').trim();
        if (!uid) return;
        scheduleSilentVerify();
      });
    }

    try {
      const uid0 = (inputCustomerId.value || '').trim();
      const zid0 = (inputCustomerZone ? inputCustomerZone.value : '').trim();
      const nick0 = uid0 ? getCachedNick(uid0, zid0) : '';
      if (uid0 && nick0) {
        lastVerifySuccess = verificationKey(uid0, zid0);
        persistVerifiedPlayerContext(uid0, zid0, nick0);
        setNickUIOk(nick0);
      }
    } catch (_) {}
  }

  function updateMobileFooter() {
    if (!mfs) return;
    const show = selectedItemIndex >= 0;
    if (!show) {
      mfs.classList.remove('show');
      mfs.setAttribute('hidden', '');
      return;
    }
    const it = (allItems && selectedItemIndex >= 0) ? allItems[selectedItemIndex] : null;
    if (it) {
      if (mfsTitle) mfsTitle.textContent = it.title || '';
      if (mfsPrice) {
        const val = computeDiscountedTotal(it, quantity);
        mfsPrice.textContent = formatPrice(val);
      }
    }
    mfs.classList.add('show');
    mfs.removeAttribute('hidden');
    if (mfsQtyVal) mfsQtyVal.textContent = String(Math.max(1, quantity || 1));
  }

  function formatPrice(n){
    const v = Number(n || 0);
    if (currency === 'BSD') {
      // Show in BsD
      return v.toLocaleString('es-VE', { style:'currency', currency:'VES', minimumFractionDigits: 0, maximumFractionDigits: 0 });
    } else {
      // Show in USD
      return v.toLocaleString('en-US', { style:'currency', currency:'USD', maximumFractionDigits: 2 });
    }
  }

  // Returns the discount fraction for a single unit (0 = no discount)
  function discountFractionForItem(it) {
    if (!it || !validRef) return 0;
    // Items with no_discount flag are excluded from all discount codes
    if (it.no_discount) return 0;
    let frac = Number(validRef.discount || 0);
    try {
      if (Array.isArray(validRef.item_discounts)) {
        const hit = validRef.item_discounts.find(x => Number(x.item_id) === Number(it.id));
        if (hit && typeof hit.discount === 'number') frac = Number(hit.discount || 0);
      }
    } catch (_) {}
    return Math.max(0, Math.min(1, frac));
  }

  // Precio final en Bs (incluye el recargo del Pago Móvil; mismo redondeo que el servidor)
  let pmFeePct = 0;
  function bsFinal(usd) {
    const base = Math.round(Number(usd || 0) * (rate || 0));
    const pct = pmFeePct > 0 ? pmFeePct : 0;
    return base + Math.round((base * pct / 100) + Number.EPSILON);
  }

  // Returns unit price in the currently selected currency (WITHOUT discount)
  function currentUnitValue(it) {
    if (!it) return 0;
    const base = Number((it && it.price) || 0);
    return (currency === 'BSD') ? bsFinal(base) : base;
  }

  // Computes total applying discount ONLY to 1 unit (not to all quantity),
  // matching checkout.js behavior for influencer/referral codes.
  function computeDiscountedTotal(it, qty) {
    if (!it) return 0;
    const unitPrice = Number(it.price || 0);
    const q = Math.max(1, qty || 1);
    const baseTotal = unitPrice * q;
    const frac = discountFractionForItem(it);
    let totalUsd = baseTotal;
    if (frac > 0) {
      totalUsd = baseTotal - (unitPrice * frac);
    }
    return (currency === 'BSD') ? bsFinal(totalUsd) : totalUsd;
  }

  function getMobilePreviewLimit(orderedItems, specialItems) {
    const totalItems = Array.isArray(orderedItems) ? orderedItems.length : 0;
    if (!isMobile || showingAll || totalItems <= MOBILE_PREVIEW_COUNT) return totalItems;

    const visibleSpecials = Math.min(Array.isArray(specialItems) ? specialItems.length : 0, MOBILE_PREVIEW_COUNT);
    const visibleNormals = Math.max(MOBILE_PREVIEW_COUNT - visibleSpecials, 0);
    const remainder = visibleNormals % MOBILE_GRID_COLUMNS;
    const extraNeeded = remainder === 0 ? 0 : (MOBILE_GRID_COLUMNS - remainder);

    return Math.min(totalItems, MOBILE_PREVIEW_COUNT + extraNeeded);
  }

  function syncReadMoreForItem(it) {
    if (!btnLeer) return;
    const isSpecial = !!it && ((it.sticker || '').toLowerCase() === 'special');
    const pkgDesc = gameSpecDescEl ? String(gameSpecDescEl.textContent || '').trim() : '';
    const hasDesc = !!pkgDesc;
    if (isSpecial && hasDesc) {
      btnLeer.style.display = 'inline';
      if (pkgInfoContent) pkgInfoContent.textContent = pkgDesc;
      return;
    }
    btnLeer.style.display = 'none';
  }

  function renderItems(items) {
    if (!grid) return;
    grid.innerHTML = '';
    if (!items || items.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.innerHTML = '<p>No hay paquetes configurados para este juego.</p>';
      grid.appendChild(empty);
      return;
    }
    // Group items: specials first
    const specials = (items || []).filter(it => (it.sticker || '').toLowerCase() === 'special');
    const normalsAll = (items || []).filter(it => (it.sticker || '').toLowerCase() !== 'special');
    // Como en la app: primero los paquetes de cantidad (diamantes, robux…) y luego
    // los pases/tarjetas, que van a lo ancho para que el nombre no se corte.
    const numericQty = (it) => {
      const t = String((it && it.title) || '').trim();
      return /^\d+$/.test(t) ? Number(t) : null;
    };
    const isPass = (it) => numericQty(it) === null;
    const normals = normalsAll.filter(it => !isPass(it)).concat(normalsAll.filter(isPass));
    const ordered = specials.concat(normals);
    const hasNumeric = ordered.some(it => !isPass(it));
    // «Mejor valor»: el que da más cantidad por dólar (solo si hay al menos 3 y no empatan casi todos)
    let bestId = null;
    try {
      const vals = ordered.filter(it => numericQty(it) !== null && Number(it.price) > 0)
        .map(it => ({ id: it.id, v: numericQty(it) / Number(it.price) }));
      if (vals.length >= 3) {
        const mx = Math.max.apply(null, vals.map(x => x.v));
        if (vals.filter(x => x.v >= mx * 0.999).length <= Math.floor(vals.length / 2)) {
          bestId = vals.find(x => x.v === mx).id;
        }
      }
    } catch (_) { bestId = null; }
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const mobilePreviewLimit = getMobilePreviewLimit(ordered, specials);
    const visible = isMobile ? (showingAll ? ordered : ordered.slice(0, mobilePreviewLimit)) : ordered;

    const firstNormalInVisible = visible.find(x => normals.indexOf(x) !== -1);
    // Helper to trim transparent borders of a PNG icon using canvas
    async function trimPngTransparency(imgEl) {
      try {
        await new Promise((res, rej) => {
          if (imgEl.complete && imgEl.naturalWidth > 0) return res();
          imgEl.addEventListener('load', () => res(), { once: true });
          imgEl.addEventListener('error', () => rej(new Error('load error')), { once: true });
        });
        const w = imgEl.naturalWidth;
        const h = imgEl.naturalHeight;
        if (!w || !h) return;
        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.drawImage(imgEl, 0, 0);
        const { data } = ctx.getImageData(0, 0, w, h);
        let top = 0, left = 0, right = w - 1, bottom = h - 1;
        let found = false;
        // Top
        for (let y = 0; y < h; y++) {
          for (let x = 0; x < w; x++) {
            const a = data[(y * w + x) * 4 + 3];
            if (a !== 0) { top = y; found = true; break; }
          }
          if (found) break;
        }
        found = false;
        // Bottom
        for (let y = h - 1; y >= top; y--) {
          for (let x = 0; x < w; x++) {
            const a = data[(y * w + x) * 4 + 3];
            if (a !== 0) { bottom = y; found = true; break; }
          }
          if (found) break;
        }
        found = false;
        // Left
        for (let x = 0; x < w; x++) {
          for (let y = top; y <= bottom; y++) {
            const a = data[(y * w + x) * 4 + 3];
            if (a !== 0) { left = x; found = true; break; }
          }
          if (found) break;
        }
        found = false;
        // Right
        for (let x = w - 1; x >= left; x--) {
          for (let y = top; y <= bottom; y++) {
            const a = data[(y * w + x) * 4 + 3];
            if (a !== 0) { right = x; found = true; break; }
          }
          if (found) break;
        }
        const cw = Math.max(1, right - left + 1);
        const ch = Math.max(1, bottom - top + 1);
        if (cw === w && ch === h) return; // nothing to trim
        const out = document.createElement('canvas');
        out.width = cw;
        out.height = ch;
        const octx = out.getContext('2d');
        octx.drawImage(canvas, left, top, cw, ch, 0, 0, cw, ch);
        const dataUrl = out.toDataURL('image/png');
        imgEl.src = dataUrl;
      } catch (_) { /* ignore */ }
    }
    visible.forEach((it) => {
      // Insert a thin separator line before the first normal item when specials exist
      if (specials.length && firstNormalInVisible === it) {
        const sep = document.createElement('div');
        sep.style.borderTop = '1px solid rgba(148,163,184,0.35)';
        sep.style.margin = '8px 0';
        sep.style.gridColumn = '1 / -1';
        grid.appendChild(sep);
      }
      // Título «Pases y tarjetas» antes del primer pase cuando también hay paquetes de cantidad
      if (hasNumeric && isPass(it) && normals.indexOf(it) !== -1 && visible.filter(isPass).filter(x => normals.indexOf(x) !== -1)[0] === it) {
        const h = document.createElement('div');
        h.className = 'item-row-heading';
        h.textContent = 'Pases y tarjetas';
        grid.appendChild(h);
      }
      // Fila al estilo de la app: ícono pequeño, texto al lado, precio y una línea abajo (sin cajón)
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'item-pill item-row' + (isPass(it) ? ' item-row--wide' : '');
      const subtitle = String(it.subtitle || '').trim();
      if (!subtitle) b.classList.add('no-subtitle');
      const iconHtml = (it.icon_path && it.icon_path.trim())
        ? `<img class="item-icon" src="${esc(it.icon_path)}" alt="" loading="lazy" />`
        : (isPass(it)
          ? '<svg class="ir-svg" viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="#00ff88" stroke-width="1.8" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2a3 3 0 0 0 0 6v2a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-2a3 3 0 0 0 0-6z"/><path d="M14 5v14" stroke-dasharray="2 2.2"/></svg>'
          : '<svg class="ir-svg" viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="#7dd3fc" stroke-width="1.8" stroke-linejoin="round"><path d="M6 3h12l4 6-10 12L2 9z"/><path d="M2 9h20M9 3l3 18M15 3l-3 18"/></svg>');
      const unit = currentUnitValue(it);
      const priceTxt = (currency === 'BSD' && !(rate > 0)) ? '' : formatPrice(unit);
      const sticker = String(it.sticker || '').trim();
      const tags = [];
      if (it.no_discount) tags.push('<span class="ir-tag">Promo</span>');
      if (sticker && sticker.toLowerCase() !== 'special') tags.push(`<span class="ir-tag">${esc(sticker)}</span>`);
      if (bestId !== null && it.id === bestId) tags.push('<span class="ir-tag ir-best">★ Mejor valor</span>');
      const titleHtml = isPass(it)
        ? `<span class="ir-title">${esc(it.title || '')}</span>${subtitle ? `<span class="ir-sub">${esc(subtitle)}</span>` : ''}`
        : `<span class="ir-title">${esc(it.title || '')}${subtitle ? ` <span class="ir-bonus">+${esc(subtitle.replace(/^\+/, ''))}</span>` : ''}</span>`;
      b.innerHTML = `
  <span class="ir-icon">${iconHtml}</span>
  <span class="ir-text">
    ${titleHtml}
    ${isPass(it) ? '' : `<span class="ir-price">${priceTxt}</span>`}
    ${tags.length ? `<span class="ir-tags">${tags.join('')}</span>` : ''}
  </span>
  ${isPass(it) ? `<span class="ir-price ir-price--side">${priceTxt}</span>` : ''}
  <span class="ir-check" aria-hidden="true">✓</span>
`;
      b.addEventListener('click', () => {
        selBox.hidden = false;
        selTitle.textContent = it.title;
        const total = computeDiscountedTotal(it, quantity);
        selPrice.textContent = formatPrice(total);
        sumPrice.textContent = formatPrice(total);
        grid.querySelectorAll('.item-pill').forEach(x => x.classList.remove('active'));
        b.classList.add('active');
        selectedItemIndex = items.indexOf(it);
        syncReadMoreForItem(it);
        persistState();
        updateMobileFooter();
        ensureDesktopQty();
      });
      // Keep selection active on re-render (e.g., when switching payment method)
      if (items.indexOf(it) === selectedItemIndex) {
        b.classList.add('active');
        selBox.hidden = false;
        selTitle.textContent = it.title || '';
        const total = computeDiscountedTotal(it, quantity);
        selPrice.textContent = formatPrice(total);
        sumPrice.textContent = formatPrice(total);
        ensureDesktopQty();
        syncReadMoreForItem(it);
      }
      // Autoselect first visible if none selected yet
      grid.appendChild(b);
      // After mount, if PNG, trim transparent padding to visually ignore empty background
      try {
        const img = b.querySelector('.item-icon');
        if (img && (/(\.png)(\?|$)/i).test(String(img.src))) {
          // Use rAF to ensure element is in DOM, then trim
          requestAnimationFrame(() => trimPngTransparency(img));
        }
      } catch (_) { /* ignore */ }
    });
    // Control "Ver más" button visibility after rendering all items
    if (btnMore) {
      // Always hide on desktop
      if (!isMobile) {
        btnMore.hidden = true;
        btnMore.style.display = 'none';
      } else {
        const needMore = ordered.length > MOBILE_PREVIEW_COUNT;
        if (needMore) {
          btnMore.hidden = false;
          btnMore.style.display = 'inline-block';
          btnMore.textContent = showingAll ? 'Ver menos' : 'Ver más';
        } else {
          btnMore.hidden = true;
          btnMore.style.display = 'none';
        }
      }
    }
    syncReadMoreForItem((items && selectedItemIndex >= 0) ? items[selectedItemIndex] : null);
  }

  // Toggle "Ver más" / "Ver menos" on mobile
  if (btnMore) {
    btnMore.addEventListener('click', () => {
      showingAll = !showingAll;
      renderItems(allItems);
      try { btnMore.blur(); } catch (_) {}
    });
  }

  fetch(`/store/package/${gid}/items`).then(r => r.json()).then(data => {
    allItems = (data && data.items) || [];
    showingAll = false;
    const specials = allItems.filter(it => (it.sticker || '').toLowerCase() === 'special');
    const previewLimit = getMobilePreviewLimit(allItems, specials);
    if (btnMore && allItems.length <= previewLimit) {
      btnMore.hidden = true;
      btnMore.style.display = 'none';
    }
    renderItems(allItems);
  }).catch(() => {});

  // Fetch exchange rate (BsD per 1 USD)
  fetch('/store/rate').then(r => r.json()).then(data => {
    rate = Number((data && data.rate_bsd_per_usd) || 0);
    pmFeePct = Number((data && data.pm_fee_percent) || 0);
    renderItems(allItems);
  }).catch(() => { rate = 0; renderItems(allItems); });
  // Fetch payments configuration (Admin-configured)
  fetch('/store/payments').then(r => r.json()).then(data => {
    if (data && data.ok) paymentsCfg = data.payments || null;
    try {
      const cfg = paymentsCfg || {};
      // Pago Móvil
      if (btnPayBSD) {
        const url = (cfg.pm_image_path || '').trim();
        if (url) {
          btnPayBSD.innerHTML = `<img class="pay-method-logo" src="${url}" alt="Pago Móvil" />`;
          if (/(\.png)(\?|$)/i.test(url)) {
            const img = btnPayBSD.querySelector('img');
            if (img) { requestAnimationFrame(() => { try {
              const canvas = document.createElement('canvas');
              const ctx = canvas.getContext('2d');
              img.addEventListener('load', () => {
                const w = img.naturalWidth, h = img.naturalHeight; if (!w||!h) return;
                canvas.width = w; canvas.height = h; ctx.drawImage(img, 0, 0);
                const { data } = ctx.getImageData(0, 0, w, h);
                let top=0,left=0,right=w-1,bottom=h-1,found=false;
                for(let y=0;y<h;y++){ for(let x=0;x<w;x++){ if(data[(y*w+x)*4+3]!==0){ top=y; found=true; break; } } if(found) break; }
                found=false; for(let y=h-1;y>=top;y--){ for(let x=0;x<w;x++){ if(data[(y*w+x)*4+3]!==0){ bottom=y; found=true; break; } } if(found) break; }
                found=false; for(let x=0;x<w;x++){ for(let y=top;y<=bottom;y++){ if(data[(y*w+x)*4+3]!==0){ left=x; found=true; break; } } if(found) break; }
                found=false; for(let x=w-1;x>=left;x--){ for(let y=top;y<=bottom;y++){ if(data[(y*w+x)*4+3]!==0){ right=x; found=true; break; } } if(found) break; }
                const cw = Math.max(1, right-left+1), ch = Math.max(1, bottom-top+1);
                if (cw===w && ch===h) return;
                const out = document.createElement('canvas'); out.width=cw; out.height=ch; out.getContext('2d').drawImage(canvas, left, top, cw, ch, 0, 0, cw, ch);
                img.src = out.toDataURL('image/png');
              }, { once:true });
            } catch(_){} }); }
          }
        } else {
          btnPayBSD.textContent = 'Pago Móvil';
        }
      }
      // Binance
      if (btnPayUSD) {
        const url2 = (cfg.binance_image_path || '').trim();
        if (url2) {
          btnPayUSD.innerHTML = `<img class="pay-method-logo" src="${url2}" alt="Binance" />`;
          if (/(\.png)(\?|$)/i.test(url2)) {
            const img2 = btnPayUSD.querySelector('img');
            if (img2) { requestAnimationFrame(() => { try {
              const canvas = document.createElement('canvas');
              const ctx = canvas.getContext('2d');
              img2.addEventListener('load', () => {
                const w = img2.naturalWidth, h = img2.naturalHeight; if (!w||!h) return;
                canvas.width = w; canvas.height = h; ctx.drawImage(img2, 0, 0);
                const { data } = ctx.getImageData(0, 0, w, h);
                let top=0,left=0,right=w-1,bottom=h-1,found=false;
                for(let y=0;y<h;y++){ for(let x=0;x<w;x++){ if(data[(y*w+x)*4+3]!==0){ top=y; found=true; break; } } if(found) break; }
                found=false; for(let y=h-1;y>=top;y--){ for(let x=0;x<w;x++){ if(data[(y*w+x)*4+3]!==0){ bottom=y; found=true; break; } } if(found) break; }
                found=false; for(let x=0;x<w;x++){ for(let y=top;y<=bottom;y++){ if(data[(y*w+x)*4+3]!==0){ left=x; found=true; break; } } if(found) break; }
                found=false; for(let x=w-1;x>=left;x--){ for(let y=top;y<=bottom;y++){ if(data[(y*w+x)*4+3]!==0){ right=x; found=true; break; } } if(found) break; }
                const cw = Math.max(1, right-left+1), ch = Math.max(1, bottom-top+1);
                if (cw===w && ch===h) return;
                const out = document.createElement('canvas'); out.width=cw; out.height=ch; out.getContext('2d').drawImage(canvas, left, top, cw, ch, 0, 0, cw, ch);
                img2.src = out.toDataURL('image/png');
              }, { once:true });
            } catch(_){} }); }
          }
        } else {
          btnPayUSD.textContent = 'Binance';
        }
      }
    } catch (_) {}
  }).catch(() => { paymentsCfg = null; });

  if (mfsClose) {
    mfsClose.addEventListener('click', () => {
      if (!mfs) return;
      mfs.classList.remove('show');
      mfs.setAttribute('hidden', '');
    });
  }

  function setCurrency(newCurrency) {
    currency = newCurrency;
    methodChosen = true;
    syncMethodButtonState();
    // Recompute and show prices only now that a method is chosen
    if (selectedItemIndex >= 0) {
      const it = allItems[selectedItemIndex];
      if (it) {
        const total = computeDiscountedTotal(it, quantity);
        selPrice.textContent = formatPrice(total);
        sumPrice.textContent = formatPrice(total);
      }
    }
    renderItems(allItems);
    persistState();
    updateMobileFooter();
  }

  if (btnPayBSD) btnPayBSD.addEventListener('click', () => setCurrency('BSD'));
  if (btnPayUSD) btnPayUSD.addEventListener('click', () => setCurrency('USD'));

  // Do not pre-select a payment method to avoid showing prices prematurely

  // Re-render on resize to switch mobile/desktop behavior
  window.addEventListener('resize', () => {
    const nowMobile = window.matchMedia('(max-width: 699px)').matches;
    if (nowMobile !== isMobile) {
      isMobile = nowMobile;
      showingAll = false; // reset when switching
      // If user hasn't chosen a method yet, keep defaulting: BsD on mobile, USD on desktop
      if (!methodChosen) {
        currency = isMobile ? 'BSD' : 'USD';
      }
      syncMethodButtonState();
      renderItems(allItems);
    }
    updateMobileFooter();
  });

  function persistState() {}

  // =====================
  // Pay modal logic
  // =====================
  function currentSelectedItem() {
    if (!allItems || selectedItemIndex < 0 || selectedItemIndex >= allItems.length) return null;
    return allItems[selectedItemIndex];
  }

  function computeCurrentTotal() {
    const it = currentSelectedItem();
    if (!it) return 0;
    return computeDiscountedTotal(it, quantity);
  }

  function openPay() {
    if (!payModal) return;
    // Title
    const total = computeCurrentTotal();
    const label = currency === 'BSD' ? 'BsD' : 'USD';
    payTotalTitle.textContent = `Total a pagar: ${formatPrice(total)} ${label === 'USD' ? '' : ''}`;
    // Info
    if (payInfo) {
      payInfo.innerHTML = '';
      if (currency === 'BSD') {
        const rows = [
          ['Banco', (paymentsCfg && paymentsCfg.pm_bank) || ''],
          ['Nombre', (paymentsCfg && paymentsCfg.pm_name) || ''],
          ['Teléfono', (paymentsCfg && paymentsCfg.pm_phone) || ''],
          ['Cédula/RIF', (paymentsCfg && paymentsCfg.pm_id) || ''],
        ];
        rows.forEach(([k, v]) => {
          const div = document.createElement('div');
          div.innerHTML = `<div style="display:flex; justify-content:space-between; gap:10px; border-top:1px solid rgba(148,163,184,0.2); padding-top:10px;"><strong>${k}</strong><span>${v || '-'}</span></div>`;
          payInfo.appendChild(div);
        });
      } else {
        const rows = [
          ['Binance', 'Transferencia interna'],
          ['Email', (paymentsCfg && paymentsCfg.binance_email) || ''],
          ['Teléfono', (paymentsCfg && paymentsCfg.binance_phone) || ''],
        ];
        rows.forEach(([k, v]) => {
          const div = document.createElement('div');
          div.innerHTML = `<div style="display:flex; justify-content:space-between; gap:10px; border-top:1px solid rgba(148,163,184,0.2); padding-top:10px;"><strong>${k}</strong><span>${v || '-'}</span></div>`;
          payInfo.appendChild(div);
        });
      }
    }
    // Timer 30:00
    startTimer(30 * 60);
    payRef && (payRef.value = '');
    payModal.removeAttribute('hidden');
  }

  function closePay() {
    if (!payModal) return;
    payModal.setAttribute('hidden', '');
    if (countdownId) { clearInterval(countdownId); countdownId = null; }
  }

  function startTimer(seconds) {
    if (!payTimer) return;
    let remaining = seconds;
    if (countdownId) clearInterval(countdownId);
    const render = () => {
      const m = Math.floor(remaining / 60).toString().padStart(2, '0');
      const s = Math.floor(remaining % 60).toString().padStart(2, '0');
      payTimer.textContent = `${m}:${s}`;
    };
    render();
    countdownId = setInterval(() => {
      remaining = Math.max(0, remaining - 1);
      render();
      if (remaining <= 0) {
        clearInterval(countdownId);
      }
    }, 1000);
  }

  // ── Gift Cards: exigir sesión iniciada antes de comprar ──
  const giftLoginModal = document.getElementById('gift-login-modal');
  const btnGiftLogin = document.getElementById('btn-gift-login');
  const btnCloseGiftLogin = document.querySelector('[data-close-gift-login]');
  function openGiftLoginModal() {
    if (giftLoginModal) giftLoginModal.removeAttribute('hidden');
  }
  function closeGiftLoginModal() {
    if (giftLoginModal) giftLoginModal.setAttribute('hidden', '');
  }
  if (btnCloseGiftLogin) btnCloseGiftLogin.addEventListener('click', closeGiftLoginModal);
  if (giftLoginModal) {
    giftLoginModal.addEventListener('click', (e) => {
      if (e.target === giftLoginModal || e.target.classList.contains('modal-backdrop')) closeGiftLoginModal();
    });
  }
  if (btnGiftLogin) {
    btnGiftLogin.addEventListener('click', () => {
      closeGiftLoginModal();
      // Tras el login, recargar esta página en vez de ir a /user (ver store.js)
      window.__stayAfterLogin = true;
      const authModal = document.getElementById('auth-modal');
      if (authModal) authModal.removeAttribute('hidden');
    });
  }
  async function isSessionActive() {
    try {
      const res = await fetch('/auth/session');
      const data = await res.json();
      return !!(res.ok && data && data.ok && data.user && data.user.email);
    } catch (_) {
      return false;
    }
  }

  if (btnBuy) {
    btnBuy.addEventListener('click', async () => {
      if (selectedItemIndex < 0) return alert('Selecciona un paquete');
      if (!methodChosen) return alert('Selecciona un método de pago');
      if (isGift) {
        const logged = await isSessionActive();
        if (!logged) {
          openGiftLoginModal();
          return;
        }
      }
      if (!skipPlayerId) {
        if (!inputCustomerId || !inputCustomerId.value.trim()) {
          alert('Ingrese su ID de jugador');
          if (inputCustomerId) inputCustomerId.focus();
          return;
        }
        if (inputCustomerId && !/^\d+$/.test(inputCustomerId.value.trim())) {
          alert('El ID de jugador debe contener solo números');
          inputCustomerId.focus();
          return;
        }
        if (zoneRequiredForCheckout && inputCustomerZone && !inputCustomerZone.value.trim()) {
          alert('Ingresa tu Zona ID');
          inputCustomerZone.focus();
          return;
        }
      }

      // If user clicks fast, try to verify quietly for a short time so checkout can show nick.
      try {
        if (!skipPlayerId && inputCustomerId && scrapeEnabled && (activeLogin || isBsPackage || isMlPackage || isSoPackage)) {
          const uid = (inputCustomerId.value || '').trim();
          const nn = (root && root.dataset) ? String(root.dataset.verifiedNick || '').trim() : '';
          if (uid && !nn && root.__doVerifyPlayer) {
            await Promise.race([
              root.__doVerifyPlayer({ silent: true }),
              new Promise((res) => setTimeout(res, 1100)),
            ]);
          }
        }
      } catch (_) {}

      const gid = root.getAttribute('data-game-id');
      const method = (currency === 'BSD') ? 'pm' : 'binance';
      const rcode = inputRefCode ? inputRefCode.value.trim() : '';
      if (rcode) {
        const refOk = await validateRefCode();
        if (!refOk) {
          alert(refValidationError || 'El código ingresado no es válido para este jugador.');
          if (inputRefCode) inputRefCode.focus();
          return;
        }
      }

      const paramsObj = {
        sel: String(selectedItemIndex),
        cur: currency,
        method,
        n: '',
        q: String(Math.max(1, quantity || 1))
      };
      if (!skipPlayerId && inputCustomerId) {
        paramsObj.cid = inputCustomerId.value.trim();
      }
      try {
        const nn = (root && root.dataset && root.dataset.verifiedNick) ? String(root.dataset.verifiedNick || '').trim() : '';
        if (nn) paramsObj.nn = nn;
      } catch (_) {}
      if (!skipPlayerId && zoneRequiredForCheckout && inputCustomerZone) {
        paramsObj.zid = inputCustomerZone.value.trim();
      }
      if (rcode) paramsObj.rc = rcode;
      const params = new URLSearchParams(paramsObj);
      window.location.href = `/checkout/${gid}?${params.toString()}`;
    });
  }

  async function validateRefCode() {
    if (!inputRefCode) return false;
    const code = inputRefCode.value.trim();
    const gid = (() => { const r = document.getElementById('game-details'); return r ? r.getAttribute('data-game-id') : ''; })();
    const cid = (!skipPlayerId && inputCustomerId) ? (inputCustomerId.value || '').trim() : '';
    validRef = null;
    refValidationError = '';
    if (!code) { if (refStatus) refStatus.textContent = ''; renderItems(allItems); return false; }
    try {
      if (refStatus) { refStatus.style.color = '#94a3b8'; refStatus.textContent = 'Validando...'; }
      const qp = new URLSearchParams({ code, gid: gid || '' });
      if (cid) qp.set('cid', cid);
      const res = await fetch(`/store/special/validate?${qp.toString()}`);
      const data = await res.json();
      if (!res.ok || !data.ok || !data.allowed) throw new Error(data.error || 'Código inválido');
      validRef = { code, discount: Number(data.discount || 0), item_discounts: Array.isArray(data.item_discounts) ? data.item_discounts : null };
      // Determine effective percent for current selection (if any)
      let shownPct = Math.round(Number(validRef.discount||0) * 100);
      try {
        const it = currentSelectedItem();
        if (it && Array.isArray(validRef.item_discounts)) {
          const hit = validRef.item_discounts.find(x => Number(x.item_id) === Number(it.id));
          if (hit && typeof hit.discount === 'number') shownPct = Math.round(Number(hit.discount||0)*100);
        }
      } catch(_){}
      if (refStatus) { refStatus.style.color = '#86efac'; refStatus.textContent = `Código válido: ${code} (${shownPct}% OFF)`; }
      renderItems(allItems);
      updateMobileFooter();
      return true;
    } catch (e) {
      validRef = null;
      refValidationError = (e && e.message) ? e.message : 'Código inválido';
      if (refStatus) {
        refStatus.style.color = '#fca5a5';
        refStatus.textContent = refValidationError;
      }
      renderItems(allItems);
      updateMobileFooter();
      return false;
    }
  }

  function syncApplyRefButton(state) {
    if (!btnApplyRef) return;
    const nextState = state || ((validRef && inputRefCode && inputRefCode.value.trim() && validRef.code === inputRefCode.value.trim()) ? 'applied' : 'idle');
    btnApplyRef.classList.toggle('is-applied', nextState === 'applied');
    btnApplyRef.disabled = nextState === 'loading';
    if (nextState === 'loading') {
      btnApplyRef.textContent = 'Validando...';
      return;
    }
    if (nextState === 'applied') {
      btnApplyRef.textContent = 'Aplicado';
      return;
    }
    btnApplyRef.textContent = 'Aplicar';
  }

  async function applyRefCode() {
    if (!inputRefCode) return false;
    const rawCode = inputRefCode.value.trim();
    if (!rawCode) {
      refValidationError = '';
      validRef = null;
      if (refStatus) {
        refStatus.style.color = '#94a3b8';
        refStatus.textContent = 'Ingresa un código para validarlo.';
      }
      renderItems(allItems);
      updateMobileFooter();
      inputRefCode.focus();
      syncApplyRefButton('idle');
      return false;
    }

    syncApplyRefButton('loading');
    try {
      const ok = await validateRefCode();
      syncApplyRefButton(ok ? 'applied' : 'idle');
      return ok;
    } finally {
      if (btnApplyRef && btnApplyRef.disabled) syncApplyRefButton('idle');
    }
  }

  // Attach validators
  if (inputRefCode) {
    inputRefCode.addEventListener('blur', validateRefCode);
    inputRefCode.addEventListener('keydown', async (event) => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      await applyRefCode();
    });
    inputRefCode.addEventListener('input', () => {
      refValidationError = '';
      syncApplyRefButton('idle');
      if (!inputRefCode.value.trim()) {
        validRef = null;
        if (refStatus) refStatus.textContent = '';
        renderItems(allItems);
        updateMobileFooter();
      }
    });
  }
  if (btnApplyRef) {
    btnApplyRef.addEventListener('click', async () => {
      await applyRefCode();
    });
  }

  syncApplyRefButton();
});



