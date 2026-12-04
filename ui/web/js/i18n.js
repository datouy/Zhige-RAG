(() => {
  const en = {
    '新对话': 'New chat', '搜索': 'Search', '知识库': 'Knowledge bases', '对话': 'Conversations',
    '添加文档': 'Add document', '导入网页': 'Import URL', '工作流画布': 'Workflow canvas',
    '分享管理': 'Sharing', '公开问答': 'Public Q&A', '创建分享': 'Create share',
    '分享链接': 'Share link', '撤销': 'Revoke', '复制': 'Copy', '有效期': 'Expiry',
    '来源白名单': 'Allowed origins', '欢迎语': 'Welcome message', '知识库': 'Knowledge base',
    '新建知识库': 'New knowledge base', '文档版本': 'Document versions',
    '入库任务': 'Ingestion jobs', '资料': 'Documents', '文档版本': 'Document versions',
    '内容治理': 'Content governance', '模型设置': 'Model settings', '切换语言': 'Switch language',
    '知识库问答': 'Knowledge assistant', '输入问题': 'Ask a question', '发送': 'Send',
  };
  const reverse = Object.fromEntries(Object.entries(en).map(([zh, value]) => [value, zh]));
  const original = new WeakMap();
  let language = localStorage.getItem('zhige-language') || 'zh';

  function translate(root = document.body) {
    const dictionary = language === 'en' ? en : reverse;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      if (node.parentElement?.closest('script,style,textarea')) continue;
      const raw = original.get(node) ?? node.nodeValue;
      if (!original.has(node)) original.set(node, raw);
      const key = String(raw || '').trim();
      if (dictionary[key]) node.nodeValue = String(raw).replace(key, dictionary[key]);
    }
    document.documentElement.lang = language === 'en' ? 'en' : 'zh-CN';
    const button = document.querySelector('#language-btn');
    if (button) button.textContent = language === 'en' ? '中' : 'EN';
    document.querySelectorAll('[aria-label]').forEach((element) => {
      const key = element.getAttribute('aria-label');
      if (dictionary[key]) element.setAttribute('aria-label', dictionary[key]);
    });
  }

  document.querySelector('#language-btn')?.addEventListener('click', () => {
    language = language === 'en' ? 'zh' : 'en';
    localStorage.setItem('zhige-language', language);
    translate();
  });
  translate();
  const observer = new MutationObserver((records) => {
    if (language !== 'en') return;
    for (const record of records) record.addedNodes.forEach((node) => {
      if (node.nodeType === Node.ELEMENT_NODE) translate(node);
      else if (node.nodeType === Node.TEXT_NODE) translate(node.parentElement || document.body);
    });
  });
  observer.observe(document.body, { childList: true, subtree: true });
  window.ZhigeI18n = { get language() { return language; }, translate };
})();
