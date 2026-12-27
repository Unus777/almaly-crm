// До запуска приложения закрепляем единственный API того же origin.
// Пока не установлены обработчики разделов, синхронизацию не начинаем.
(() => {
  const api = window.AlmalyApi;
  const preview = location.pathname === '/cabinet';
  api.baseUrl = location.origin;
  api.mode = 'live';
  api.token = '';
  // The device handle cannot authorize a request without the matching HttpOnly cookie.
  const key = 'almaly_crm_device';
  const saved = () => {
    try {
      const handle = localStorage.getItem(key) || '';
      return /^device\.[\w-]{24}$/.test(handle) ? handle : '';
    } catch { return ''; }
  };
  const remember = document.createElement('label');
  remember.className = 'remember-device';
  remember.innerHTML = '<input type="checkbox" id="lgRemember" autocomplete="off">'+
    '<span>Запомнить меня на 30 дней<small>Только на личном устройстве</small></span>';
  remember.hidden = location.protocol !== 'https:' && location.hostname !== '127.0.0.1';
  document.getElementById('lgErr').before(remember);
  const check = document.getElementById('lgRemember');
  api.login = (login, password) => api.req('POST','/api/auth/login',
    {login, password, remember: !remember.hidden && check.checked}, {skipAuth:true});
  const configure = api.configure.bind(api);
  api.configure = options => {
    const old = api.token;
    configure(options);
    if (options.token === undefined) return;
    if (!api.token) check.checked = false;
    try {
      if (api.token.startsWith('device.')) localStorage.setItem(key, api.token);
      else if (api.token || saved() === old) localStorage.removeItem(key);
    } catch { /* Storage disabled. This tab can still use the session. */ }
  };
  api.restoreSession = () => {
    const current = sessionStorage.getItem('almaly_crm_api_token') || '';
    api.token = current || saved();
    check.checked = api.token.startsWith('device.');
  };
  const checkSession = () => {
    if (preview) return;
    if (api.token.startsWith('device.') && api.token !== saved()) handleUnauthorized();
  };
  window.addEventListener('storage', e => {
    if (e.key === key || e.key === null) checkSession();
  });
  window.addEventListener('pageshow', e => { if(e.persisted) checkSession(); });
  const originalMe = api.me.bind(api);
  api.me = async () => {
    const profile = await originalMe();
    if (!profile.must_change_password) {
      const access = await api.req('GET', '/api/company/access');
      profile.channels = access.channels;
      profile.dedicated = access.dedicated;
      profile.channelRules = access.channel_rules;
      profile.board = await api.req('GET', '/api/company/board');
      // Sales can read progress for their own orders, but cannot manage the warehouse.
      if(profile.roles.includes('sales')&&!profile.roles.some(r=>['director','operations','coordinator','warehouse'].includes(r))){
        profile.visibleJobs=await readPages(page=>api.listWarehouseJobs(page));
      }
    }
    return profile;
  };
  document.body.classList.add('company-starting');
  document.querySelector('.login-foot').hidden = true;
  document.getElementById('lgUser').placeholder = 'Логин сотрудника';
  if (preview) {
    // A child never restores, saves or revokes the parent's sign-in. The parent
    // owns both the credential and the target. An orphaned view fails closed.
    const host = window.frameElement;
    document.body.classList.add('cabinet-readonly');
    api.configure = () => {};
    api.restoreSession = () => { api.token = host?.readCabinet ? 'read-only' : ''; };
    const send = window.fetch.bind(window);
    window.fetch = (input, options={}) => {
      const url = new URL(input.url || input, location.href);
      if ((options.method || input.method || 'GET').toUpperCase() !== 'GET')
        return Promise.resolve(Response.json({detail:'preview_read_only'},{status:403}));
      if (url.origin === location.origin && url.pathname.startsWith('/api/')) {
        return host?.readCabinet?.(url.pathname + url.search, options.signal) ??
          Promise.reject(new DOMException('Closed','AbortError'));
      }
      return send(input, options);
    };
    // The desk wraps the navigation hooks. Do not start push, listeners or polling.
    window.AlmalyNotifications.init = hooks => { window.AlmalyNotifications.hooks = hooks; };
    for (const name of ['onAuthenticated','renderBell','beforeLogout'])
      window.AlmalyNotifications[name] = () => {};
    document.addEventListener('submit', event => {event.preventDefault();event.stopImmediatePropagation()}, true);
    if (!host?.readCabinet) location.replace(window.top === window ? '/' : 'about:blank');
  }
  // Notification events should not cross between different staff profiles.
  window.AlmalyNotifications.setupCrossTabSync = () => {};
  window.AlmalyNotifications.broadcastSync = () => {};
  const pay = api.addPayment.bind(api);
  api.addPayment = async (id, body) => {
    const key = 'payment020:' + state.me.id + ':' + id;
    const pending = JSON.parse(sessionStorage.getItem(key) || 'null');
    const fingerprint = JSON.stringify(body);
    if (pending && pending.fingerprint !== fingerprint) {
      throw Error('Проверьте предыдущую оплату. Повторите её с исходными реквизитами для сверки.');
    }
    const token = pending?.token || api.uuid();
    sessionStorage.setItem(key, JSON.stringify({token, fingerprint}));
    try {
      const row = await pay(id, {...body, idempotency_key: token});
      sessionStorage.removeItem(key);
      return row;
    } catch (e) {
      if (e.status >= 400 && e.status < 500 && e.status !== 408) sessionStorage.removeItem(key);
      throw e;
    }
  };
})();
