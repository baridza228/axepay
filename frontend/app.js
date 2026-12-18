(() => {
  const tg = window.Telegram?.WebApp;
  tg?.ready(); tg?.expand();
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem('payday_token') || '', user: null, quoteTimer: null, quote: null, transactions: [], deposits: [], services: [], historyTab: 'all', selectedService: null, qrQuote: null, qrOrder: null };
  const money = (v) => `${Number(v || 0).toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
  const escapeHtml = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const showToast = (message) => { const el=$('toast'); el.textContent=message; el.classList.add('show'); setTimeout(()=>el.classList.remove('show'),2600); };
  const loading = (on) => $('loading-overlay').classList.toggle('hidden',!on);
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
  function navigate(name) {
    document.querySelectorAll('.screen').forEach(el=>el.classList.toggle('active',el.id===`screen-${name}`));
    document.querySelectorAll('.nav-item').forEach(el=>el.classList.toggle('selected',el.dataset.nav===name));
    if(name==='topup') { loadDeposits(); updateQuote(); }
    if(name==='history') loadHistory();
    if(name==='services') loadServices();
    if(name==='sbpqr' && state.qrQuote) { renderQrQuote(state.qrQuote); $('confirm-sbp-qr').classList.toggle('hidden', !state.qrOrder); }
    window.scrollTo({top:0,behavior:'smooth'});
  }
  function txMarkup(item) {
    const positive = item.direction==='credit' || item.type==='deposit_credit';
    const title = item.description || (item.type==='deposit_credit'?'Пополнение баланса':item.type==='service_payment'?'Оплата услуги':item.type||'Операция');
    const date = item.created_at ? new Date(item.created_at).toLocaleString('ru-RU',{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}) : '';
    return `<div class="transaction"><div class="tx-icon ${positive?'':'out'}">${positive?'↙':'↗'}</div><div class="tx-main"><b>${escapeHtml(title)}</b><small>${escapeHtml(date)}</small></div><div class="tx-amount ${positive?'positive':'negative'}">${positive?'+':'−'}${money(item.amount)} USDT</div></div>`;
  }
  async function loadBalance() {
    const data=await api('/wallet/balance'); $('balance-value').innerHTML=`${money(data.available)} <small>USDT</small>`; $('reserved-value').textContent=`${money(data.reserved)} USDT`;
  }
  async function loadTransactions() {
    state.transactions=await api('/wallet/transactions?limit=30');
    const html=state.transactions.length?state.transactions.slice(0,4).map(txMarkup).join(''):'<div class="empty-state">Пока нет операций</div>';
    $('home-transactions').innerHTML=html;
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
      if(deposit.payment_url) { tg?.openLink ? tg.openLink(deposit.payment_url) : window.open(deposit.payment_url,'_blank','noopener'); showToast(`Счёт ${deposit.provider} создан. Завершите оплату у провайдера.`); }
      else if(deposit.status==='review') showToast('Счёт проверяется. Обновите статус позже.');
      else throw new Error(deposit.failure_reason || 'Не удалось создать счёт');
      await loadDeposits();
    } catch(err){showToast(err.message);} finally{loading(false);}
  }
  async function loadDeposits() {
    try {
      state.deposits=await api('/deposits?limit=10');
      $('deposit-list').innerHTML=state.deposits.length?state.deposits.map(d=>{
        const status={pending:'Ожидает оплаты',paid:'Зачислено',review:'Проверка',expired:'Истёк',failed:'Неуспешно',created:'Создаётся'}[d.status]||d.status;
        const date=d.created_at?new Date(d.created_at).toLocaleDateString('ru-RU'):'Счёт';
        return `<div class="transaction"><div class="tx-icon">＋</div><div class="tx-main"><b>Пополнение ${money(d.receive_amount)} USDT</b><small>${escapeHtml(date)} · ${escapeHtml(d.provider||'')} · ${escapeHtml(status)}</small></div>${d.payment_url&&d.status==='pending'?`<button class="text-button" data-open-url="${escapeHtml(d.payment_url)}">Оплатить</button>`:''}${['pending','review','created'].includes(d.status)?`<button class="text-button" data-check-deposit="${d.id}">Проверить</button>`:''}</div>`;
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
  async function loadServices() {
    try {
      state.services=await api('/services');
      $('services-list').innerHTML=state.services.length?state.services.map(s=>`<div class="service-card"><div class="service-symbol">◈</div><div><b>${escapeHtml(s.title)}</b><small>${escapeHtml(s.description||s.category)}</small></div><button data-service="${escapeHtml(s.code)}">Выбрать →</button></div>`).join(''):'<div class="empty-state">Сейчас нет доступных услуг</div>';
    }catch(err){$('services-list').innerHTML='<div class="empty-state">Не удалось загрузить каталог</div>';}
  }
  async function loadHistory() {
    try {
      const [tx,deposits,orders]=await Promise.all([api('/wallet/transactions?limit=100'),api('/deposits?limit=100'),api('/payments/orders?limit=100')]);
      const items=[...tx,...deposits.filter(d=>!tx.some(t=>t.reference===`deposit:${d.id}`)).map(d=>({type:'deposit',direction:d.status==='paid'?'credit':'debit',amount:d.receive_amount,description:`Пополнение · ${d.status}`,created_at:d.paid_at||d.created_at})),...orders.map(o=>({type:'order',direction:'debit',amount:o.actual_debit||o.reserved_amount||0,description:`Заказ ${o.service_code} · ${o.status}`,created_at:o.updated_at}))].sort((a,b)=>new Date(b.created_at||0)-new Date(a.created_at||0));
      state.transactions=items; renderHistory();
    }catch(err){$('all-transactions').innerHTML='<div class="empty-state">Не удалось загрузить историю</div>';}
  }
  function renderHistory(){const filtered=state.transactions.filter(x=>state.historyTab==='all'||(state.historyTab==='deposits'&&(x.type==='deposit_credit'||x.type==='deposit'))||(state.historyTab==='payments'&&x.type!=='deposit_credit'&&x.type!=='deposit'));$('all-transactions').innerHTML=filtered.length?filtered.map(txMarkup).join(''):'<div class="empty-state">Операций в этой категории нет</div>';}
  document.addEventListener('click',e=>{
    const nav=e.target.closest('[data-nav]');if(nav){navigate(nav.dataset.nav);return;}
    const amount=e.target.closest('[data-amount]');if(amount){$('receive-amount').value=amount.dataset.amount;document.querySelectorAll('[data-amount]').forEach(b=>b.classList.toggle('active',b===amount));updateQuote();return;}
    const open=e.target.closest('[data-open-url]');if(open){tg?.openLink?tg.openLink(open.dataset.openUrl):window.open(open.dataset.openUrl,'_blank','noopener');return;}
    const checkDeposit=e.target.closest('[data-check-deposit]');if(checkDeposit){refreshDeposit(checkDeposit.dataset.checkDeposit);return;}
    const tab=e.target.closest('[data-history-tab]');if(tab){state.historyTab=tab.dataset.historyTab;document.querySelectorAll('[data-history-tab]').forEach(b=>b.classList.toggle('selected',b===tab));renderHistory();return;}
    const service=e.target.closest('[data-service]');if(service){openOrderForm(service.dataset.service);}
  });
  function openOrderForm(code){
    const service=state.services.find(item=>item.code===code);if(!service)return;
    state.selectedService=service;$('order-title').textContent=service.title;$('order-description').textContent=service.description||'Проверьте данные перед подтверждением заказа.';
    $('order-account').value='';$('order-amount').value='';$('order-max-debit').value='';$('order-modal').classList.remove('hidden');
  }
  function renderQrQuote(q) {
    const box=$('sbp-qr-quote');
    box.innerHTML=`<div class="qr-quote-head"><span>ПОЛУЧАТЕЛЬ</span><b>${escapeHtml(q.payee||'—')}</b></div><div class="qr-quote-line"><span>Сумма платежа</span><strong>${money(q.amount_rub)} ₽</strong></div><div class="qr-quote-line qr-debit"><span>Будет списано</span><strong>${money(q.debit)} USDT</strong></div><small>Котировка до ${new Date(q.expires_at).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',second:'2-digit'})}</small>`;
    box.classList.remove('hidden');
  }
  async function checkSbpQr() {
    const qr=$('sbp-qr-input').value.trim();
    if(!qr){showToast('Вставьте ссылку из QR-кода');return;}
    loading(true);
    try{
      const result=await api('/payments/qr/quote',{method:'POST',headers:{'Idempotency-Key':crypto.randomUUID().replaceAll('-','')},body:JSON.stringify({qr})});
      state.qrQuote=result;state.qrOrder=result.order_id;renderQrQuote(result);
      $('confirm-sbp-qr').classList.remove('hidden');$('refresh-sbp-qr').classList.add('hidden');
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
      $('confirm-sbp-qr').classList.add('hidden');$('refresh-sbp-qr').classList.remove('hidden');
      const labels={completed:'Оплата успешно выполнена',processing:'Платёж обрабатывается',failed:'Платёж отклонён',review:'Платёж ожидает проверки',submitting:'Отправляем платёж'};
      showToast(labels[result.status]||`Статус: ${result.status}`);
      await Promise.all([loadBalance(),loadHistory()]);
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
      if(['completed','failed'].includes(result.status))$('refresh-sbp-qr').classList.add('hidden');
    }catch(err){showToast(err.message);}finally{loading(false);}
  }
  $('check-sbp-qr').addEventListener('click',checkSbpQr);
  $('confirm-sbp-qr').addEventListener('click',confirmSbpQr);
  $('refresh-sbp-qr').addEventListener('click',refreshSbpQr);
  $('scan-sbp-qr').addEventListener('click',()=>{
    if(!tg?.showScanQrPopup){showToast('Сканирование доступно при открытии через Telegram. Можно вставить ссылку вручную.');return;}
    tg.showScanQrPopup({text:'Наведите камеру на QR-код СБП'},(text)=>{
      if(text){$('sbp-qr-input').value=text;tg.closeScanQrPopup();checkSbpQr();return true;}
      return false;
    });
  });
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
  $('receive-amount').addEventListener('input',()=>{clearTimeout(state.quoteTimer);state.quoteTimer=setTimeout(updateQuote,250);});
  $('create-deposit').addEventListener('click',createDeposit);
  $('deposit-provider').addEventListener('change',()=>{const p=$('deposit-provider').value;$('deposit-provider-hint').textContent=({xrocket:'Оплата через отдельный счёт xRocket Pay.',cryptopay:'Оплата через отдельный счёт Crypto Pay от CryptoBot.',lavepay:'Оплата через отдельный счёт LavePay.'})[p];updateQuote();});
  $('refresh-balance').addEventListener('click',()=>loadBalance().then(()=>showToast('Баланс обновлён')).catch(e=>showToast(e.message)));
  async function start(){
    try{loading(true);if(!state.token)await authenticate();try{await loadBalance();}catch(e){if(e.message.includes('401')){sessionStorage.removeItem('payday_token');state.token='';await authenticate();await loadBalance();}else throw e;}state.user=tg?.initDataUnsafe?.user;$('profile-name').textContent=state.user?.first_name||state.user?.username||'Аккаунт';await Promise.all([loadTransactions(),loadDeposits()]);await updateQuote();}
    catch(err){showToast(err.message||'Ошибка запуска');}finally{loading(false);}
  }
  start();
})();
