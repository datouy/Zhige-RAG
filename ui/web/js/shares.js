(() => {
  const $ = (selector) => document.querySelector(selector);
  const kbSelect = $('#kb-select');
  const list = $('#share-list');
  const created = $('#created');

  async function api(path, options = {}) {
    const response = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
      body: options.body == null ? undefined : JSON.stringify(options.body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || data.message || `HTTP ${response.status}`);
    return data;
  }

  function addText(parent, tag, text, className = '') {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    parent.appendChild(node);
    return node;
  }

  async function loadKbs() {
    const data = await api('/api/v1/kb');
    const items = data.knowledge_bases || data.kbs || [];
    kbSelect.replaceChildren();
    for (const item of items) {
      const option = document.createElement('option');
      option.value = item.id;
      option.textContent = item.name;
      kbSelect.appendChild(option);
    }
    if (!items.length) {
      const option = document.createElement('option');
      option.value = '';
      option.textContent = '暂无知识库';
      kbSelect.appendChild(option);
    }
    await loadShares();
  }

  async function loadShares() {
    const kbId = kbSelect.value;
    if (!kbId) {
      list.replaceChildren();
      addText(list, 'p', '尚无可分享知识库', 'empty');
      return;
    }
    const data = await api(`/api/v1/kbs/${encodeURIComponent(kbId)}/shares`);
    const rows = data.shares || [];
    $('#count').textContent = String(rows.length);
    list.replaceChildren();
    if (!rows.length) {
      addText(list, 'p', '还没有分享链接', 'empty');
      return;
    }
    for (const row of rows) {
      const item = document.createElement('article');
      item.className = 'share-item';
      const head = document.createElement('div');
      head.className = 'share-head';
      const copy = document.createElement('div');
      addText(copy, 'h3', row.name);
      addText(copy, 'div', `令牌前缀 ${row.token_prefix || '-'} · 创建于 ${formatDate(row.created_at)}`, 'share-meta');
      head.appendChild(copy);
      const revoke = addText(head, 'button', '撤销', 'danger');
      revoke.disabled = Boolean(row.revoked_at);
      revoke.addEventListener('click', async () => {
        if (!confirm(`撤销分享“${row.name}”？现有链接和 Widget 将立即失效。`)) return;
        revoke.disabled = true;
        try {
          await api(`/api/v1/shares/${encodeURIComponent(row.id)}`, { method: 'DELETE' });
          await loadShares();
        } catch (error) {
          addText(item, 'p', `撤销失败：${error.message}`, 'warning');
          revoke.disabled = false;
        }
      });
      item.appendChild(head);
      const status = addText(item, 'span', row.revoked_at ? '已撤销' : row.expires_at ? `到期 ${formatDate(row.expires_at)}` : '长期有效', 'status');
      if (row.revoked_at) status.classList.add('revoked');
      const origins = row.allowed_origins || [];
      addText(item, 'p', origins.length ? `来源：${origins.join('、')}` : '来源：任何网站（不携带登录凭证）', 'origins');
      list.appendChild(item);
    }
  }

  function formatDate(value) {
    if (!value) return '-';
    const date = new Date(value.endsWith('Z') ? value : `${value}Z`);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
  }

  function copyButton(label, value) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ghost';
    button.textContent = label;
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(value);
        button.textContent = '已复制';
        setTimeout(() => { button.textContent = label; }, 1400);
      } catch {
        window.prompt('复制以下内容', value);
      }
    });
    return button;
  }

  function showCreated(data) {
    created.hidden = false;
    created.replaceChildren();
    addText(created, 'h3', '链接已创建，令牌只显示这一次');
    const dl = document.createElement('dl');
    const tokenRow = document.createElement('dd');
    addText(dl, 'dt', '分享链接');
    addText(tokenRow, 'code', data.public_url);
    dl.appendChild(tokenRow);
    addText(dl, 'dt', 'Widget');
    const snippetRow = document.createElement('dd');
    addText(snippetRow, 'code', data.widget_snippet);
    dl.appendChild(snippetRow);
    created.appendChild(dl);
    const actions = document.createElement('div');
    actions.className = 'created-actions';
    actions.appendChild(copyButton('复制链接', new URL(data.public_url, location.origin).href));
    actions.appendChild(copyButton('复制 Widget', data.widget_snippet));
    created.appendChild(actions);
    const snippet = String(data.widget_snippet || '');
    if (snippet.includes('src="/widget.js"')) {
      addText(created, 'p', '外站嵌入前请配置 ZHIGE_PUBLIC_BASE_URL，否则浏览器无法解析 Widget 的根地址。', 'warning');
    }
  }

  $('#create-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.currentTarget.querySelector('button[type="submit"]');
    const kbId = kbSelect.value;
    if (!kbId) return;
    const origins = $('#origins').value.split(/[\n,]+/).map((item) => item.trim()).filter(Boolean);
    const expiry = $('#expiry').value;
    button.disabled = true;
    try {
      const data = await api(`/api/v1/kbs/${encodeURIComponent(kbId)}/shares`, {
        method: 'POST',
        body: {
          name: $('#share-name').value.trim(),
          expires_in_days: expiry ? Number(expiry) : null,
          allowed_origins: origins,
          welcome_text: $('#welcome').value.trim(),
        },
      });
      showCreated(data);
      await loadShares();
    } catch (error) {
      created.hidden = false;
      created.replaceChildren();
      addText(created, 'p', `创建失败：${error.message}`, 'warning');
    } finally {
      button.disabled = false;
    }
  });

  kbSelect.addEventListener('change', () => loadShares().catch((error) => {
    list.replaceChildren();
    addText(list, 'p', error.message, 'empty');
  }));
  loadKbs().catch((error) => {
    list.replaceChildren();
    addText(list, 'p', `载入失败：${error.message}`, 'empty');
  });
})();
