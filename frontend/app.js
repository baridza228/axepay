(() => {
  const tg = window.Telegram?.WebApp;
  tg?.ready(); tg?.expand();
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem('payday_token') || '', user: null, quoteTimer: null, quote: null, transactions: [], deposits: [], services: [], historyTab: 'all', selectedService: null, qrQuote: null, qrOrder: null, qrConfirmed: false, qrTimer: null, available: null };
  const money = (v) => `${Number(v || 0).toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
  const escapeHtml = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const showToast = (message) => { const el=$('toast'); el.textContent=message; el.classList.add('show'); setTimeout(()=>el.classList.remove('show'),2600); };
  const loading = (on) => $('loading-overlay').classList.toggle('hidden',!on);

  // ---------- оформление: иконки, провайдеры, даты ----------
  const ic = (name, cls='') => `<svg class="ic ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const providerNames = { xrocket: 'xRocket', cryptopay: 'CryptoBot', lavepay: 'LavePay' };
  const providerName = (p) => providerNames[p] || p || '';
  const depositStatus = { pending:'Ожидает оплаты', paid:'Зачислено', review:'Проверка', expired:'Истёк', failed:'Неуспешно', created:'Создаётся' };
  const orderStatus = { completed:'Выполнено', processing:'В обработке', failed:'Отклонено', review:'На проверке', submitting:'Отправляется', created:'Создан', reserved:'Зарезервировано' };
  function serviceIcon(text) {
    const s = String(text || '').toLowerCase();
    if (/steam|стим/.test(s)) return 'gamepad';
    if (/stars|звёзд|звезд/.test(s)) return 'star';
    if (/premium|премиум|telegram/.test(s)) return 'send';
    if (/mobile|phone|телефон|связ|sim|cell/.test(s)) return 'phone';
    if (/sbp|qr|сбп/.test(s)) return 'qr';
    return 'card';
  }
  const iconTone = { gamepad: 'blue', star: 'gold', send: 'violet', phone: 'warm', qr: 'violet', card: 'violet' };
  const fmtTime = (d) => d.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});
  function dayLabel(d) {
    const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const diff = Math.round((start(new Date()) - start(d)) / 864e5);
    if (diff === 0) return 'Сегодня';
    if (diff === 1) return 'Вчера';
    return d.toLocaleDateString('ru-RU',{day:'numeric',month:'long'});
  }

  async function api(path, options={}) {
    const headers = {'Content-Type':'application/json', ...(options.headers||{})};
    if(state.token) headers.Authorization = `Bearer ${state.token}`;
    const response = await fetch(`/api/v1${path}`, {...options, headers});
    const data = await response.json().catch(()=>({detail:'Некорректный ответ сервера'}));
    if(!response.ok) throw new Error(data.detail || data.error?.message || `Ошибка ${response.status}`);
    return data;
  }
  async function authenticate() {
    const initData = tg?.initData || '';
    if(!initData) {
      document.body.insertAdjacentHTML('afterbegin','<div class="dev-warning">Откройте Payday через Telegram, чтобы войти в аккаунт.</div>');
      throw new Error('Откройте приложение через Telegram');
    }
    const result = await fetch('/api/v1/auth/telegram',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data:initData})});
    const data = await result.json().catch(()=>({}));
    if(!result.ok) throw new Error(data.detail || 'Не удалось авторизоваться');
    state.token=data.access_token; sessionStorage.setItem('payday_token',state.token);
  }

  // ---------- навигация ----------
  function navigate(name) {
    if (name === 'sbpcheck' && !state.qrQuote) name = 'sbpqr';
    const inQr = name === 'sbpqr' || name === 'sbpcheck';
    document.querySelectorAll('.screen').forEach(el=>el.classList.toggle('active',el.id===`screen-${name}`));
    document.querySelectorAll('.nav-item').forEach(el=>{
      el.classList.toggle('selected', !inQr && el.dataset.nav===name);
      el.classList.toggle('parent', inQr && el.dataset.nav==='services');
    });
    $('nav-scan').classList.toggle('active', inQr);
    if(name==='topup') { loadDeposits(); updateQuote(); }
    if(name==='history') loadHistory();
    if(name==='services') loadServices();
    if(name==='sbpcheck') renderQrQuote(state.qrQuote);
    window.scrollTo({top:0,behavior:'smooth'});
  }

  // ---------- операции ----------
  function txMarkup(item, opts={}) {
    const isDeposit = item.type==='deposit_credit' || item.type==='deposit';
    const positive = item.direction==='credit' || item.type==='deposit_credit';
    const pending = item.type==='deposit' && !positive;
    const title = item.title || item.description || (item.type==='deposit_credit'?'Пополнение баланса':item.type==='service_payment'?'Оплата услуги':item.type||'Операция');
    const when = item.created_at ? new Date(item.created_at) : null;
    const validWhen = when && !Number.isNaN(when.getTime());
    let timeText = '';
    if (validWhen) {
      const day = dayLabel(when);
      timeText = (opts.withDay && day!=='Сегодня' ? `${day} · ` : '') + fmtTime(when);
    }
    const sub = [item.sub, timeText].filter(Boolean).join(' · ');
    const iconName = isDeposit ? 'arrow-in' : serviceIcon(`${item.service_code||''} ${title}`);
    const tone = isDeposit ? 'warm' : 'violet';
    const cls = pending ? 'pending' : positive ? 'positive' : 'negative';
    const sign = pending ? '' : positive ? '+' : '−';
    return `<div class="tx-row"><span class="tx-icon ${tone}">${ic(iconName)}</span><div class="tx-main"><b>${escapeHtml(title)}</b><small>${escapeHtml(sub)}</small></div><div class="tx-amount ${cls}"><b>${sign}${money(item.amount)}</b><small>USDT</small></div></div>`;
  }
  function enrichTransactions(list, deposits) {
    return list.map(t => {
      const ref = String(t.reference || '');
      if (ref.startsWith('deposit:')) {
        const d = deposits.find(x => `deposit:${x.id}` === ref);
        if (d) return { ...t, sub: providerName(d.provider) };
      }
      return t;
    });
  }
  async function loadBalance() {
    const data=await api('/wallet/balance');
    state.available = data.available;
    $('balance-value').innerHTML=`${money(data.available)} <small>USDT</small>`;
    $('reserved-value').textContent=`${money(data.reserved)} USDT`;
  }
  async function loadTransactions() {
    const [tx, deposits] = await Promise.all([api('/wallet/transactions?limit=30'), api('/deposits?limit=30').catch(()=>[])]);
    state.transactions = enrichTransactions(tx, deposits);
    const html=state.transactions.length?state.transactions.slice(0,4).map(t=>txMarkup(t,{withDay:true})).join(''):'<div class="empty-state">Пока нет операций</div>';
    $('home-transactions').innerHTML=html;
  }

  // ---------- пополнение ----------
  function setProviderHint() {
    const p = $('deposit-provider').value;
    $('deposit-provider-hint').textContent = `Откроется счёт ${providerName(p)}. Средства поступят на баланс после подтверждения оплаты.`;
  }
  async function updateQuote() {
    const amount=Number($('receive-amount').value);
    const button=$('create-deposit');
    if(!Number.isFinite(amount)||amount<=0){ state.quote=null; button.disabled=true; $('pay-amount').textContent='— USDT';$('fee-amount').textContent='— USDT';$('receive-preview').textContent='— USDT';return; }
    try {
      const provider=$('deposit-provider').value; const q=await api('/deposits/quote',{method:'POST',body:JSON.stringify({receive_amount:amount.toFixed(2),provider})});
      state.quote=q; $('pay-amount').textContent=`${money(q.pay_amount)} USDT`; $('fee-amount').textContent=`${money(q.fee_amount)} USDT`; $('receive-preview').textContent=`${money(q.receive_amount)} USDT`; button.disabled=false;
    } catch(err) { state.quote=null;button.disabled=true; $('pay-amount').textContent='—';$('fee-amount').textContent='—';$('receive-preview').textContent='—'; if(err.message) showToast(err.message); }
  }
  async function createDeposit() {
    if(!state.quote) return;
    loading(true);
    try {
      const key=crypto.randomUUID().replaceAll('-','');
      const deposit=await api('/deposits',{method:'POST',headers:{'Idempotency-Key':key},body:JSON.stringify({receive_amount:state.quote.receive_amount,provider:$('deposit-provider').value})});
      if(deposit.payment_url) { tg?.openLink ? tg.openLink(deposit.payment_url) : window.open(deposit.payment_url,'_blank','noopener'); showToast(`Счёт ${providerName(deposit.provider)} создан. Завершите оплату у провайдера.`); }
      else if(deposit.status==='review') showToast('Счёт проверяется. Обновите статус позже.');
      else throw new Error(deposit.failure_reason || 'Не удалось создать счёт');
      await loadDeposits();
    } catch(err){showToast(err.message);} finally{loading(false);}
  }
  async function loadDeposits() {
    try {
      state.deposits=await api('/deposits?limit=10');
      $('deposit-list').innerHTML=state.deposits.length?state.deposits.map(d=>{
        const status=depositStatus[d.status]||d.status;
        const when=d.created_at?new Date(d.created_at):null;
        const dateText=when&&!Number.isNaN(when.getTime())?`${dayLabel(when)==='Сегодня'?'':dayLabel(when)+' · '}${fmtTime(when)}`:'';
        const paid=d.status==='paid';
        const actions=[
          d.payment_url&&d.status==='pending'?`<button class="chip-button" data-open-url="${escapeHtml(d.payment_url)}">Оплатить</button>`:'',
          ['pending','review','created'].includes(d.status)?`<button class="chip-button" data-check-deposit="${escapeHtml(d.id)}">Проверить</button>`:''
        ].join('');
        return `<div class="tx-row"><span class="tx-icon warm">${ic('arrow-in')}</span><div class="tx-main"><b>Пополнение</b><small>${escapeHtml([providerName(d.provider),status,dateText].filter(Boolean).join(' · '))}</small></div><div class="tx-amount ${paid?'positive':'pending'}"><b>${paid?'+':''}${money(d.receive_amount)}</b><small>USDT</small></div>${actions?`<div class="tx-actions">${actions}</div>`:''}</div>`;
      }).join(''):'<div class="empty-state">Пополнений пока нет</div>';
    }catch(err){$('deposit-list').innerHTML='<div class="empty-state">Не удалось загрузить пополнения</div>';}
  }
  async function refreshDeposit(id) {
    loading(true);
    try {
      const result=await api(`/deposits/${id}`);
      const labels={pending:'Ожидает оплаты',paid:'Успешно зачислено',review:'На дополнительной проверке',expired:'Срок оплаты истёк',failed:'Счёт не оплачен'};
      showToast(labels[result.status]||`Статус: ${result.status}`);
      await Promise.all([loadDeposits(),loadBalance(),loadTransactions()]);
    }catch(err){showToast(err.message);}finally{loading(false);}
  }

  // ---------- каталог ----------
  async function loadServices() {
    try {
      state.services=await api('/services');
      $('services-list').innerHTML=state.services.length?state.services.map(s=>{
        const icon=serviceIcon(`${s.code} ${s.title} ${s.category}`);
        return `<button class="service-tile" data-service="${escapeHtml(s.code)}"><span class="tile-top"><span class="service-icon ${iconTone[icon]||'violet'}">${ic(icon)}</span>${ic('chevron-right','chev')}</span><b>${escapeHtml(s.title)}</b><small>${escapeHtml(s.description||s.category||'')}</small></button>`;
      }).join(''):'<div class="empty-state wide">Сейчас нет доступных услуг</div>';
    }catch(err){$('services-list').innerHTML='<div class="empty-state wide">Не удалось загрузить каталог</div>';}
  }

  // ---------- история ----------
  async function loadHistory() {
    try {
      const [tx,deposits,orders]=await Promise.all([api('/wallet/transactions?limit=100'),api('/deposits?limit=100'),api('/payments/orders?limit=100')]);
      const items=[
        ...enrichTransactions(tx,deposits),
        ...deposits.filter(d=>!tx.some(t=>t.reference===`deposit:${d.id}`)).map(d=>({type:'deposit',direction:d.status==='paid'?'credit':'debit',amount:d.receive_amount,title:'Пополнение',sub:[providerName(d.provider),depositStatus[d.status]||d.status].filter(Boolean).join(' · '),created_at:d.paid_at||d.created_at})),
        ...orders.map(o=>({type:'order',direction:'debit',amount:o.actual_debit||o.reserved_amount||0,service_code:o.service_code,title:o.service_code==='sbp_qr'?'Оплата по СБП':`Заказ ${o.service_code}`,sub:orderStatus[o.status]||o.status,created_at:o.updated_at}))
      ].sort((a,b)=>new Date(b.created_at||0)-new Date(a.created_at||0));
      state.transactions=items; renderHistory();
    }catch(err){$('all-transactions').innerHTML='<div class="empty-state">Не удалось загрузить историю</div>';}
  }
  function renderHistory(){
    const filtered=state.transactions.filter(x=>state.historyTab==='all'||(state.historyTab==='deposits'&&(x.type==='deposit_credit'||x.type==='deposit'))||(state.historyTab==='payments'&&x.type!=='deposit_credit'&&x.type!=='deposit'));
    if(!filtered.length){$('all-transactions').innerHTML='<div class="empty-state">Операций в этой категории нет</div>';return;}
    const groups=[];
    filtered.forEach(x=>{
      const d=x.created_at?new Date(x.created_at):null;
      const label=d&&!Number.isNaN(d.getTime())?dayLabel(d):'Ранее';
      const last=groups[groups.length-1];
      if(last&&last.label===label)last.items.push(x);else groups.push({label,items:[x]});
    });
    $('all-transactions').innerHTML=groups.map(g=>`<div class="day-label">${escapeHtml(g.label)}</div><div class="tx-card">${g.items.map(t=>txMarkup(t)).join('')}</div>`).join('');
  }

  document.addEventListener('click',e=>{
    const nav=e.target.closest('[data-nav]');if(nav){navigate(nav.dataset.nav);return;}
    const amount=e.target.closest('[data-amount]');if(amount){$('receive-amount').value=amount.dataset.amount;syncQuickAmounts();updateQuote();return;}
    const open=e.target.closest('[data-open-url]');if(open){tg?.openLink?tg.openLink(open.dataset.openUrl):window.open(open.dataset.openUrl,'_blank','noopener');return;}
    const checkDeposit=e.target.closest('[data-check-deposit]');if(checkDeposit){refreshDeposit(checkDeposit.dataset.checkDeposit);return;}
    const tab=e.target.closest('[data-history-tab]');if(tab){state.historyTab=tab.dataset.historyTab;document.querySelectorAll('[data-history-tab]').forEach(b=>b.classList.toggle('selected',b===tab));renderHistory();return;}
    const service=e.target.closest('[data-service]');if(service){openOrderForm(service.dataset.service);}
  });
  function syncQuickAmounts(){
    const v=Number($('receive-amount').value);
    document.querySelectorAll('[data-amount]').forEach(b=>b.classList.toggle('active',Number(b.dataset.amount)===v));
  }

  // ---------- шторка заказа ----------
  function openOrderForm(code){
    const service=state.services.find(item=>item.code===code);if(!service)return;
    state.selectedService=service;
    const icon=serviceIcon(`${service.code} ${service.title} ${service.category}`);
    $('order-title').textContent=service.title;
    $('order-description').textContent=service.description||'Проверьте данные перед отправкой заказа.';
    $('order-account-label').textContent=icon==='gamepad'?`Логин ${service.title.replace(/^Пополнение\s+/i,'')}`:'Аккаунт / получатель';
    $('order-amount-label').textContent=icon==='gamepad'?'Сумма пополнения':'Сумма услуги';
    $('order-amount-suffix').textContent=icon==='gamepad'?'₽':'';
    $('order-account').value='';$('order-amount').value='';$('order-max-debit').value='';$('order-modal').classList.remove('hidden');
  }

  // ---------- оплата по СБП QR ----------
  function syncQrButtons() {
    $('confirm-sbp-qr').classList.toggle('hidden', state.qrConfirmed || !state.qrOrder);
    $('refresh-sbp-qr').classList.toggle('hidden', !state.qrConfirmed);
  }
  function startQrTimer() {
    clearInterval(state.qrTimer);
    const box=$('sbp-timer-box'), label=$('sbp-timer'), btn=$('confirm-sbp-qr');
    if (state.qrConfirmed || !state.qrQuote) { box.classList.add('hidden'); return; }
    box.classList.remove('hidden','expired');
    const tick=()=>{
      const left=new Date(state.qrQuote.expires_at).getTime()-Date.now();
      if(!Number.isFinite(left)||left<=0){
        label.textContent='Расчёт истёк. Проверьте QR заново';
        box.classList.add('expired'); btn.disabled=true; clearInterval(state.qrTimer); return;
      }
      const s=Math.ceil(left/1000);
      label.textContent=`Расчёт действует ещё ${String(Math.floor(s/60)).padStart(2,'0')}:${String(s%60).padStart(2,'0')}`;
      box.classList.remove('expired'); btn.disabled=false;
    };
    tick(); state.qrTimer=setInterval(tick,1000);
  }
  function renderQrQuote(q) {
    $('sbp-payee').textContent=q.payee||'—';
    $('sbp-amount').textContent=`${money(q.amount_rub)} ₽`;
    $('sbp-debit').textContent=`${money(q.debit)} USDT`;
    $('sbp-available').textContent=state.available==null?'—':`${money(state.available)} USDT`;
    $('confirm-sbp-label').textContent=`Оплатить ${money(q.debit)} USDT`;
    syncQrButtons(); startQrTimer();
  }
  function resetQr() {
    clearInterval(state.qrTimer);
    state.qrQuote=null; state.qrOrder=null; state.qrConfirmed=false;
    $('sbp-qr-input').value=''; $('check-sbp-qr').disabled=true;
    navigate('sbpqr');
  }
  async function checkSbpQr() {
    const qr=$('sbp-qr-input').value.trim();
    if(!qr){showToast('Вставьте ссылку из QR-кода');return;}
    loading(true);
    try{
      const result=await api('/payments/qr/quote',{method:'POST',headers:{'Idempotency-Key':crypto.randomUUID().replaceAll('-','')},body:JSON.stringify({qr})});
      state.qrQuote=result;state.qrOrder=result.order_id;state.qrConfirmed=false;
      navigate('sbpcheck');
    }catch(err){state.qrQuote=null;showToast(err.message||'Не удалось проверить QR');}
    finally{loading(false);}
  }
  async function confirmSbpQr() {
    if(!state.qrQuote||!state.qrOrder)return;
    const expires=new Date(state.qrQuote.expires_at).getTime();
    if(!Number.isFinite(expires)||expires<=Date.now()){showToast('Котировка истекла. Проверьте QR заново.');return;}
    const confirmText=`Оплатить ${money(state.qrQuote.amount_rub)} ₽ получателю «${state.qrQuote.payee}»?\nБудет списано ${money(state.qrQuote.debit)} USDT.`;
    const approved=await new Promise(resolve=>{if(tg?.showConfirm)tg.showConfirm(confirmText,resolve);else resolve(window.confirm(confirmText));});
    if(!approved)return;
    loading(true);
    try{
      const result=await api(`/payments/qr/${state.qrOrder}/confirm`,{method:'POST'});
      state.qrConfirmed=true; syncQrButtons(); startQrTimer();
      const labels={completed:'Оплата успешно выполнена',processing:'Платёж обрабатывается',failed:'Платёж отклонён',review:'Платёж ожидает проверки',submitting:'Отправляем платёж'};
      showToast(labels[result.status]||`Статус: ${result.status}`);
      await Promise.all([loadBalance(),loadHistory()]);
      $('sbp-available').textContent=state.available==null?'—':`${money(state.available)} USDT`;
    }catch(err){showToast(err.message||'Не удалось оплатить QR');}
    finally{loading(false);}
  }
  async function refreshSbpQr() {
    if(!state.qrOrder)return;
    loading(true);
    try{
      const result=await api(`/payments/orders/${state.qrOrder}`);
      const labels={completed:'Оплата выполнена',processing:'Платёж ещё обрабатывается',failed:'Платёж отклонён',review:'Платёж на проверке'};
      showToast(labels[result.status]||`Статус: ${result.status}`);
      await Promise.all([loadBalance(),loadHistory()]);
      $('sbp-available').textContent=state.available==null?'—':`${money(state.available)} USDT`;
      if(['completed','failed'].includes(result.status))$('refresh-sbp-qr').classList.add('hidden');
    }catch(err){showToast(err.message);}finally{loading(false);}
  }
  $('check-sbp-qr').addEventListener('click',checkSbpQr);
  $('confirm-sbp-qr').addEventListener('click',confirmSbpQr);
  $('refresh-sbp-qr').addEventListener('click',refreshSbpQr);
  $('sbp-recheck').addEventListener('click',resetQr);
  $('sbp-qr-input').addEventListener('input',()=>{$('check-sbp-qr').disabled=!$('sbp-qr-input').value.trim();});
  $('sbp-qr-input').addEventListener('keydown',e=>{if(e.key==='Enter'&&!$('check-sbp-qr').disabled){e.preventDefault();checkSbpQr();}});
  $('scan-sbp-qr').addEventListener('click',()=>{
    if(!tg?.showScanQrPopup){showToast('Сканирование доступно при открытии через Telegram. Можно вставить ссылку вручную.');return;}
    tg.showScanQrPopup({text:'Наведите камеру на QR-код СБП'},(text)=>{
      if(text){$('sbp-qr-input').value=text;$('check-sbp-qr').disabled=false;tg.closeScanQrPopup();checkSbpQr();return true;}
      return false;
    });
  });

  // ---------- заказ услуги ----------
  $('close-order').addEventListener('click',()=>$('order-modal').classList.add('hidden'));
  $('order-modal').addEventListener('click',e=>{if(e.target.id==='order-modal')$('order-modal').classList.add('hidden');});
  $('order-form').addEventListener('submit',async e=>{
    e.preventDefault();if(!state.selectedService)return;
    const account=$('order-account').value.trim(),amount=Number($('order-amount').value),maxDebit=Number($('order-max-debit').value);
    if(!account||!Number.isFinite(amount)||amount<=0||!Number.isFinite(maxDebit)||maxDebit<=0){showToast('Проверьте введённые данные');return;}
    loading(true);
    try{
      const result=await api('/payments/orders',{method:'POST',headers:{'Idempotency-Key':crypto.randomUUID().replaceAll('-','')},body:JSON.stringify({service_code:state.selectedService.code,account,amount:amount.toFixed(2),max_debit:maxDebit.toFixed(2),details:{}})});
      $('order-modal').classList.add('hidden');
      const statuses={completed:'Заказ успешно выполнен',processing:'Заказ принят и обрабатывается',failed:'Поставщик отклонил заказ',review:'Заказ ожидает проверки',submitting:'Заказ отправляется'};
      showToast(statuses[result.status]||`Статус заказа: ${result.status}`);
      await Promise.all([loadBalance(),loadHistory()]);
    }catch(err){showToast(err.message);}finally{loading(false);}
  });
  $('receive-amount').addEventListener('input',()=>{syncQuickAmounts();clearTimeout(state.quoteTimer);state.quoteTimer=setTimeout(updateQuote,250);});
  $('create-deposit').addEventListener('click',createDeposit);
  $('deposit-provider').addEventListener('change',()=>{setProviderHint();updateQuote();});
  $('refresh-balance').addEventListener('click',()=>loadBalance().then(()=>showToast('Баланс обновлён')).catch(e=>showToast(e.message)));
  async function start(){
    try{loading(true);setProviderHint();if(!state.token)await authenticate();try{await loadBalance();}catch(e){if(e.message.includes('401')){sessionStorage.removeItem('payday_token');state.token='';await authenticate();await loadBalance();}else throw e;}state.user=tg?.initDataUnsafe?.user;$('profile-name').textContent=state.user?.first_name||state.user?.username||'Аккаунт';await Promise.all([loadTransactions(),loadDeposits()]);await updateQuote();}
    catch(err){showToast(err.message||'Ошибка запуска');}finally{loading(false);}
  }
  start();
})();
