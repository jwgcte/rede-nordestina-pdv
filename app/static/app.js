/* Helpers globais Rede Nordestina PDV */
const RN = {
  getToken() {
    return localStorage.getItem('rn_token') || '';
  },
  setToken(t) {
    if (t) localStorage.setItem('rn_token', t);
    else localStorage.removeItem('rn_token');
  },
  fmtBRL(v) {
    const num = Number(v || 0);
    return num.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
  },
  esc(str) {
    return String(str ?? '').replace(/[&<>"']/g, (m) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[m]));
  },
  uuid() {
    if (crypto && crypto.randomUUID) return crypto.randomUUID();
    return 'k-' + Date.now() + '-' + Math.random().toString(16).slice(2);
  },
  toast(msg, kind = 'info') {
    let wrap = document.querySelector('.toast-wrap');
    if (!wrap) {
      wrap = document.createElement('div');
      wrap.className = 'toast-wrap';
      document.body.appendChild(wrap);
    }
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 3800);
  },
  async api(url, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    const token = RN.getToken();
    if (token && !headers['Authorization']) headers['Authorization'] = `Bearer ${token}`;
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body === 'object') {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(url, Object.assign({ credentials: 'include' }, opts, { headers }));
    if (res.status === 401 && !url.includes('/api/auth/login')) {
      window.location.href = '/login';
      throw new Error('Sessão expirada');
    }
    const ct = res.headers.get('content-type') || '';
    const data = ct.includes('application/json') ? await res.json() : await res.text();
    if (!res.ok) {
      const detail = (data && data.detail) ? data.detail : (typeof data === 'string' ? data : `Erro ${res.status}`);
      throw new Error(detail);
    }
    return data;
  },
  async logout() {
    try { await fetch('/api/auth/logout', { method: 'POST', credentials: 'include' }); } catch {}
    RN.setToken('');
    window.location.href = '/login';
  },
  connectWS(onEvent) {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const token = encodeURIComponent(RN.getToken());
    const url = `${proto}//${location.host}/ws${token ? '?token=' + token : ''}`;
    let ws;
    let closed = false;
    function start() {
      ws = new WebSocket(url);
      const pill = document.getElementById('ws-status-pill');
      ws.onopen = () => {
        if (pill) { pill.className = 'pill ok'; pill.textContent = '● Tempo real OK'; }
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (onEvent) onEvent(msg);
        } catch {}
      };
      ws.onclose = () => {
        if (pill) { pill.className = 'pill warn'; pill.textContent = '○ Reconectando...'; }
        if (!closed) setTimeout(start, 3000);
      };
    }
    start();
    const timer = setInterval(() => {
      if (ws && ws.readyState === 1) ws.send('ping');
    }, 20000);
    return () => { closed = true; clearInterval(timer); if (ws) ws.close(); };
  }
};

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/service-worker.js').catch(() => {});
}
