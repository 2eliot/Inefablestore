// Checkout en pasos, como la app: «Paga» (datos de pago) y «Confirma» (captura,
// referencia, contacto y envío) en pantallas separadas.
// SOLO muestra u oculta secciones: no toca montos, campos ni el envío del pedido
// (todo eso sigue en checkout.js, que se carga antes).
(function () {
  'use strict';
  const root = document.getElementById('checkout');
  const finalCard = document.getElementById('co-final-card');
  const btnConfirm = document.getElementById('btn-co-confirm');
  if (!root || !finalCard) return;

  const payCard = root.querySelector(':scope > .co-pay-card');
  const proofDrop = document.getElementById('proofDropzone');
  const payTotal = document.getElementById('co-pay-total');

  // Modo de pago, deducido de lo que ya pintó checkout.js
  function mode() {
    const t = String((btnConfirm && btnConfirm.textContent) || '').toUpperCase();
    if (t.indexOf('BINANCE PAY') !== -1) return 'pay';
    const proofCard = proofDrop ? proofDrop.closest('.proof-card') : null;
    if (proofCard && proofCard.style.display === 'none') return 'auto';
    return 'normal';
  }

  // Botón «Ya pagué →» al final de los datos de pago
  const nextWrap = document.createElement('div');
  nextWrap.className = 'co-next-wrap';
  const next = document.createElement('button');
  next.type = 'button';
  next.id = 'co-to-confirm';
  next.className = 'co-next';
  const nextHint = document.createElement('div');
  nextHint.className = 'co-next-hint';
  nextWrap.appendChild(next);
  nextWrap.appendChild(nextHint);
  finalCard.parentNode.insertBefore(nextWrap, finalCard);

  // En «Confirma»: volver a los datos y recordatorio del monto
  const backBtn = document.createElement('button');
  backBtn.type = 'button';
  backBtn.className = 'co-back2';
  backBtn.textContent = '← Ver los datos de pago';
  const amountPill = document.createElement('div');
  amountPill.className = 'co-amount-pill';
  const topRow = document.createElement('div');
  topRow.className = 'co-confirm-top';
  topRow.appendChild(backBtn);
  topRow.appendChild(amountPill);
  finalCard.insertBefore(topRow, finalCard.firstChild);

  // Solo escribe si cambia (si no, el observador de abajo entraría en bucle)
  function setText(el, txt) { if (el.textContent !== txt) el.textContent = txt; }

  function refreshNext() {
    const m = mode();
    const autoReady = !!document.getElementById('binance-auto-card');
    setText(next, m === 'pay' ? 'Continuar →' : 'Ya pagué →');
    const dis = m === 'auto' && !autoReady;
    if (next.disabled !== dis) next.disabled = dis;
    setText(nextHint, dis ? 'Generando tu código de pago…'
      : (m === 'pay' ? '' : 'Pulsa cuando hayas hecho el pago'));
    const amt = payTotal ? String(payTotal.textContent || '').trim() : '';
    setText(amountPill, amt && amt !== '...' ? 'Monto: ' + amt : '');
  }

  const items = Array.prototype.slice.call(root.querySelectorAll('.st-bar .st-item'));
  const lines = Array.prototype.slice.call(root.querySelectorAll('.st-bar .st-line'));

  function paintBar(step) {
    const cur = step === 'confirm' ? 2 : 1;   // 0 Método · 1 Paga · 2 Confirma
    items.forEach(function (it, i) {
      it.classList.toggle('done', i < cur);
      it.classList.toggle('on', i === cur);
      const dot = it.querySelector('.st-dot');
      if (dot) setText(dot, i < cur ? '✓' : String(i + 1));
    });
    lines.forEach(function (ln, i) { ln.classList.toggle('done', i < cur); });
  }

  function setStep(step, push) {
    root.setAttribute('data-step', step);
    paintBar(step);
    refreshNext();
    try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (_) { window.scrollTo(0, 0); }
    if (push) {
      try { history.pushState({ coStep: step }, '', location.href); } catch (_) {}
    }
  }

  next.addEventListener('click', function () {
    if (next.disabled) return;
    setStep('confirm', true);
  });
  backBtn.addEventListener('click', function () {
    if (history.state && history.state.coStep === 'confirm') history.back();
    else setStep('pay', false);
  });
  // «Atrás» del teléfono: de Confirma vuelve a los datos de pago
  window.addEventListener('popstate', function (e) {
    const s = e.state && e.state.coStep === 'confirm' ? 'confirm' : 'pay';
    setStep(s, false);
  });

  try { history.replaceState({ coStep: 'pay' }, '', location.href); } catch (_) {}
  setStep('pay', false);

  // checkout.js termina de pintar en segundo plano (tasa, código Binance…)
  const mo = new MutationObserver(function () { refreshNext(); });
  mo.observe(root, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['style'] });
  if (payCard) refreshNext();
})();
