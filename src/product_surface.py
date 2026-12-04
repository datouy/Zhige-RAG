"""Public branding and embedded-widget product surface."""
from __future__ import annotations

import os
from typing import Any, Dict


def branding() -> Dict[str, Any]:
    name = os.getenv("ZHIGE_BRAND_NAME", "知阁 Zhige").strip() or "知阁 Zhige"
    color = os.getenv("ZHIGE_BRAND_COLOR", "#185c4a").strip() or "#185c4a"
    if not (color.startswith("#") and len(color) in {4, 7}):
        color = "#185c4a"
    return {
        "name": name,
        "logo_url": os.getenv("ZHIGE_BRAND_LOGO_URL", "").strip(),
        "color": color,
        "support_url": os.getenv("ZHIGE_BRAND_SUPPORT_URL", "").strip(),
        "footer_text": os.getenv("ZHIGE_BRAND_FOOTER", "").strip(),
    }


def public_base_url() -> str:
    return os.getenv("ZHIGE_PUBLIC_BASE_URL", "").strip().rstrip("/")


def widget_javascript() -> str:
    """Return a dependency-free loader and accessible floating chat panel."""
    return r"""(function(){
  const script=document.currentScript;
  if(!script)return;
  const share=script.dataset.zhigeShare||'';
  const origin=(script.dataset.zhigeOrigin||new URL(script.src).origin).replace(/\/$/,'');
  if(!share)return;
  const brand=script.dataset.zhigeBrand||'知识助手';
  const root=document.createElement('div');
  root.id='zhige-widget-root';
  root.innerHTML='<style>:root{--zhige:#185c4a}#zhige-widget-root{position:fixed;right:20px;bottom:20px;z-index:2147483000;font:14px system-ui,sans-serif}#zhige-widget-button{border:0;border-radius:22px;padding:12px 18px;background:var(--zhige);color:white;box-shadow:0 8px 28px #0003;cursor:pointer}#zhige-widget-panel{display:none;width:min(360px,calc(100vw - 32px));height:480px;background:#fff;border-radius:16px;box-shadow:0 18px 60px #0004;overflow:hidden;flex-direction:column}#zhige-widget-panel.open{display:flex}#zhige-widget-head{padding:14px 16px;background:var(--zhige);color:#fff;display:flex;justify-content:space-between}#zhige-widget-close{border:0;background:transparent;color:#fff;font-size:20px;cursor:pointer}#zhige-widget-log{flex:1;overflow:auto;padding:12px;background:#f7f8f6}#zhige-widget-log p{padding:9px 11px;border-radius:10px;background:#fff;white-space:pre-wrap}#zhige-widget-log p.user{background:#e3f2eb;margin-left:38px}#zhige-widget-form{display:flex;gap:8px;padding:10px;border-top:1px solid #dfe5df}#zhige-widget-input{flex:1;min-width:0;padding:9px;border:1px solid #ccd5ce;border-radius:8px}#zhige-widget-send{border:0;border-radius:8px;padding:9px 12px;background:var(--zhige);color:#fff}</style><button id="zhige-widget-button" aria-expanded="false">咨询知识库</button><section id="zhige-widget-panel" aria-label="知识库问答"><header id="zhige-widget-head"><strong></strong><button id="zhige-widget-close" aria-label="关闭">×</button></header><div id="zhige-widget-log" aria-live="polite"></div><form id="zhige-widget-form"><input id="zhige-widget-input" maxlength="2000" placeholder="输入问题" aria-label="输入问题"/><button id="zhige-widget-send">发送</button></form></section>';
  document.body.appendChild(root);
  const panel=root.querySelector('#zhige-widget-panel'),button=root.querySelector('#zhige-widget-button'),log=root.querySelector('#zhige-widget-log');
  fetch(origin+'/api/v1/public/shares/'+encodeURIComponent(share),{credentials:'omit'}).then(r=>r.json()).then(cfg=>{root.querySelector('#zhige-widget-head strong').textContent=cfg.brand?.name||brand;root.style.setProperty('--zhige',cfg.brand?.color||'#185c4a');}).catch(()=>{});
  button.onclick=()=>{panel.classList.toggle('open');button.setAttribute('aria-expanded',panel.classList.contains('open'));root.querySelector('#zhige-widget-input').focus();};
  root.querySelector('#zhige-widget-close').onclick=()=>{panel.classList.remove('open');button.setAttribute('aria-expanded','false');};
  root.querySelector('#zhige-widget-form').onsubmit=async e=>{e.preventDefault();const input=root.querySelector('#zhige-widget-input'),send=root.querySelector('#zhige-widget-send'),q=input.value.trim();if(!q)return;input.value='';send.disabled=true;const mine=document.createElement('p');mine.className='user';mine.textContent=q;log.appendChild(mine);const wait=document.createElement('p');wait.textContent='正在查找…';log.appendChild(wait);log.scrollTop=log.scrollHeight;try{const r=await fetch(origin+'/api/v1/public/shares/'+encodeURIComponent(share)+'/ask',{method:'POST',credentials:'omit',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q})});const data=await r.json();if(!r.ok)throw new Error(data.message||'请求失败');wait.textContent=data.answer||'没有找到相关内容';}catch(err){wait.textContent=err.message||'服务暂时不可用';}send.disabled=false;log.scrollTop=log.scrollHeight;};
})();"""


__all__ = ["branding", "public_base_url", "widget_javascript"]
