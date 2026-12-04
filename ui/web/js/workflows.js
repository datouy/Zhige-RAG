(() => {
  const $ = (selector) => document.querySelector(selector);
  const canvas = $('#canvas');
  const edgeLayer = $('#edges');
  const state = { workflows: [], current: null, nodes: [], edges: [], linkFrom: '', drag: null };
  const typeLabels = { input: '输入', retrieval: '知识检索', answer: '生成回答', template: '文本模板', output: '输出' };

  async function api(path, options = {}) {
    const response = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
      body: options.body == null ? undefined : JSON.stringify(options.body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.message || data.detail || `HTTP ${response.status}`);
    return data;
  }

  function uid(prefix) { return `${prefix}_${Math.random().toString(36).slice(2, 9)}`; }
  function nodeConfig(type) {
    if (type === 'retrieval' || type === 'answer') return { query: '{{input}}', top_k: 5 };
    if (type === 'template') return { template: '{{value}}' };
    return {};
  }

  function defaultDefinition() {
    return {
      nodes: [
        { id: 'input', type: 'input', x: 42, y: 80, config: {} },
        { id: 'answer', type: 'answer', x: 300, y: 80, config: { query: '{{input}}', top_k: 5 } },
        { id: 'output', type: 'output', x: 558, y: 80, config: {} },
      ],
      edges: [
        { source: 'input', target: 'answer' },
        { source: 'answer', target: 'output' },
      ],
    };
  }

  function loadDefinition(definition) {
    const value = definition && Array.isArray(definition.nodes) ? definition : defaultDefinition();
    state.nodes = value.nodes.map((node) => ({ ...node, x: Number(node.x || 40), y: Number(node.y || 60), config: { ...(node.config || {}) } }));
    state.edges = (value.edges || []).map((edge) => ({ source: edge.source, target: edge.target }));
    state.linkFrom = '';
    render();
  }

  function summary(node) {
    const config = node.config || {};
    if (config.query) return config.query;
    if (config.template) return config.template;
    return node.type === 'input' ? '接收运行输入' : node.type === 'output' ? '返回最终结果' : '未配置';
  }

  function render() {
    canvas.querySelectorAll('.node').forEach((element) => element.remove());
    for (const node of state.nodes) {
      const element = document.createElement('article');
      element.className = `node${state.selected === node.id ? ' selected' : ''}`;
      element.dataset.id = node.id;
      element.style.left = `${node.x}px`;
      element.style.top = `${node.y}px`;
      element.innerHTML = `<button class="delete" aria-label="删除节点">×</button><span class="port in"></span><strong>${typeLabels[node.type] || node.type}</strong><small></small><span class="port out" title="从此处开始连线"></span>`;
      element.querySelector('small').textContent = summary(node);
      element.querySelector('.delete').onclick = (event) => { event.stopPropagation(); removeNode(node.id); };
      element.querySelector('.port.out').onclick = (event) => {
        event.stopPropagation();
        state.linkFrom = node.id;
        $('#run-meta').textContent = '已选择起点，请点击目标节点连线';
      };
      element.onclick = () => {
        if (state.linkFrom && state.linkFrom !== node.id) {
          addEdge(state.linkFrom, node.id);
          state.linkFrom = '';
          $('#run-meta').textContent = '连线已添加';
          render();
          return;
        }
        state.selected = node.id;
        render();
      };
      element.onpointerdown = (event) => {
        if (event.target.closest('button,.port')) return;
        state.drag = { id: node.id, startX: event.clientX, startY: event.clientY, x: node.x, y: node.y, element };
        element.setPointerCapture(event.pointerId);
      };
      element.onpointermove = (event) => {
        if (!state.drag || state.drag.id !== node.id) return;
        node.x = Math.max(8, state.drag.x + event.clientX - state.drag.startX);
        node.y = Math.max(8, state.drag.y + event.clientY - state.drag.startY);
        element.style.left = `${node.x}px`;
        element.style.top = `${node.y}px`;
        drawEdges();
      };
      element.onpointerup = () => { state.drag = null; };
      canvas.appendChild(element);
    }
    drawEdges();
    renderNodeConfig();
  }

  function renderNodeConfig() {
    const box = $('#node-config');
    const node = state.nodes.find((item) => item.id === state.selected);
    box.replaceChildren();
    if (!node) {
      const hint = document.createElement('p');
      hint.textContent = '选择画布中的节点后编辑参数。';
      box.appendChild(hint);
      return;
    }
    const title = document.createElement('strong');
    title.textContent = `${typeLabels[node.type] || node.type} · ${node.id}`;
    box.appendChild(title);
    if (node.type === 'retrieval' || node.type === 'answer') {
      const queryLabel = document.createElement('label');
      queryLabel.textContent = '查询模板';
      const query = document.createElement('input');
      query.value = node.config.query || '{{input}}';
      query.placeholder = '{{input}}';
      query.addEventListener('input', () => { node.config.query = query.value; });
      queryLabel.appendChild(query);
      box.appendChild(queryLabel);
      const topLabel = document.createElement('label');
      topLabel.textContent = '返回条数';
      const topK = document.createElement('input');
      topK.type = 'number';
      topK.min = '1';
      topK.max = '30';
      topK.value = String(node.config.top_k || 5);
      topK.addEventListener('input', () => { node.config.top_k = Number(topK.value); });
      topLabel.appendChild(topK);
      box.appendChild(topLabel);
    } else if (node.type === 'template') {
      const label = document.createElement('label');
      label.textContent = '模板内容';
      const input = document.createElement('textarea');
      input.rows = 4;
      input.value = node.config.template || '{{value}}';
      input.addEventListener('input', () => { node.config.template = input.value; });
      label.appendChild(input);
      box.appendChild(label);
    } else {
      const hint = document.createElement('p');
      hint.textContent = node.type === 'input' ? '运行时输入直接进入此节点。' : '输出节点返回上游结果。';
      box.appendChild(hint);
    }
  }

  function drawEdges() {
    const width = Math.max(canvas.clientWidth, edgeLayer.clientWidth);
    const height = Math.max(canvas.clientHeight, edgeLayer.clientHeight);
    edgeLayer.setAttribute('viewBox', `0 0 ${width} ${height}`);
    edgeLayer.innerHTML = state.edges.map((edge) => {
      const source = state.nodes.find((node) => node.id === edge.source);
      const target = state.nodes.find((node) => node.id === edge.target);
      if (!source || !target) return '';
      const x1 = source.x + 188, y1 = source.y + 46, x2 = target.x, y2 = target.y + 46;
      const bend = Math.max(36, Math.abs(x2 - x1) * .45);
      return `<path d="M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}"/>`;
    }).join('');
  }

  function addNode(type) {
    const count = state.nodes.length;
    const node = { id: uid(type), type, x: 48 + (count % 3) * 238, y: 240 + Math.floor(count / 3) * 120, config: nodeConfig(type) };
    state.nodes.push(node);
    render();
  }

  function addEdge(source, target) {
    if (!state.edges.some((edge) => edge.source === source && edge.target === target)) state.edges.push({ source, target });
  }

  function removeNode(id) {
    state.nodes = state.nodes.filter((node) => node.id !== id);
    state.edges = state.edges.filter((edge) => edge.source !== id && edge.target !== id);
    state.selected = '';
    render();
  }

  function definition() {
    return {
      nodes: state.nodes.map(({ id, type, x, y, config }) => ({ id, type, x, y, config })),
      edges: state.edges,
    };
  }

  async function loadWorkflows() {
    const data = await api('/api/v1/workflows');
    state.workflows = data.workflows || [];
    const select = $('#workflow-select');
    select.replaceChildren();
    const empty = document.createElement('option');
    empty.value = '';
    empty.textContent = '新建工作流';
    select.appendChild(empty);
    for (const item of state.workflows) {
      const option = document.createElement('option');
      option.value = item.id;
      option.textContent = `${item.name} · v${item.version}`;
      select.appendChild(option);
    }
  }

  async function loadKbs() {
    const data = await api('/api/v1/kb');
    const items = data.knowledge_bases || data.kbs || [];
    const select = $('#kb-select');
    select.replaceChildren();
    for (const item of items) {
      const option = document.createElement('option');
      option.value = item.id;
      option.textContent = item.name;
      select.appendChild(option);
    }
  }

  async function saveWorkflow() {
    const kbId = $('#kb-select').value;
    const payload = { name: $('#workflow-name').value.trim(), kb_id: kbId, description: $('#workflow-description').value.trim(), definition: definition(), enabled: true };
    try {
      const saved = state.current ? await api(`/api/v1/workflows/${state.current.id}`, { method: 'PATCH', body: payload }) : await api('/api/v1/workflows', { method: 'POST', body: payload });
      state.current = saved;
      await loadWorkflows();
      $('#workflow-select').value = saved.id;
      $('#run-meta').textContent = `已保存 v${saved.version}`;
    } catch (error) { $('#run-meta').textContent = error.message; }
  }

  async function runWorkflow() {
    if (!state.current) { $('#run-meta').textContent = '请先保存工作流'; return; }
    $('#run-workflow').disabled = true;
    $('#run-meta').textContent = '正在运行…';
    try {
      const result = await api(`/api/v1/workflows/${state.current.id}/run`, { method: 'POST', body: { input: $('#run-input').value } });
      $('#run-output').textContent = typeof result.output === 'string' ? result.output : JSON.stringify(result.output, null, 2);
      $('#run-meta').textContent = `${result.steps?.length || 0} 个步骤 · ${result.citations?.length || 0} 条引用`;
    } catch (error) { $('#run-output').textContent = error.message; $('#run-meta').textContent = '运行失败'; }
    $('#run-workflow').disabled = false;
  }

  $('#workflow-select').onchange = (event) => {
    const item = state.workflows.find((row) => row.id === event.target.value);
    state.current = item || null;
    if (item) {
      $('#workflow-name').value = item.name;
      $('#workflow-description').value = item.description || '';
      $('#kb-select').value = item.kb_id;
      loadDefinition(item.definition);
    } else {
      $('#workflow-name').value = '知识检索流程';
      $('#workflow-description').value = '检索后生成带引用回答';
      loadDefinition(defaultDefinition());
    }
  };
  document.querySelectorAll('[data-add]').forEach((button) => { button.onclick = () => addNode(button.dataset.add); });
  $('#new-workflow').onclick = () => { state.current = null; $('#workflow-select').value = ''; loadDefinition(defaultDefinition()); };
  $('#save-workflow').onclick = saveWorkflow;
  $('#run-workflow').onclick = runWorkflow;
  $('#delete-workflow').onclick = async () => {
    if (!state.current || !confirm('删除当前工作流？')) return;
    try {
      await api(`/api/v1/workflows/${state.current.id}`, { method: 'DELETE' });
      state.current = null;
      await loadWorkflows();
      loadDefinition(defaultDefinition());
      $('#run-meta').textContent = '工作流已删除';
    } catch (error) {
      $('#run-meta').textContent = `删除失败：${error.message}`;
    }
  };
  window.addEventListener('resize', drawEdges);
  Promise.all([loadKbs(), loadWorkflows()]).then(() => loadDefinition(defaultDefinition())).catch((error) => { $('#run-meta').textContent = error.message; });
})();
