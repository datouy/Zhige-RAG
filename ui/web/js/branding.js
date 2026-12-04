(() => {
  fetch('/api/v1/public/branding', { credentials: 'same-origin' })
    .then((response) => response.ok ? response.json() : null)
    .then((brand) => {
      if (!brand) return;
      document.title = brand.name;
      document.documentElement.style.setProperty('--primary', brand.color);
      document.documentElement.style.setProperty('--primary-hover', brand.color);
      document.querySelectorAll('.brand, .auth-brand span:last-child').forEach((node) => {
        node.textContent = brand.name;
      });
      document.querySelectorAll('.auth-eyebrow').forEach((node) => {
        node.textContent = brand.footer_text || node.textContent;
      });
      if (brand.logo_url) {
        document.querySelectorAll('.auth-mark').forEach((node) => {
          node.textContent = '';
          node.style.background = `url(${JSON.stringify(brand.logo_url)}) center/contain no-repeat`;
        });
      }
    })
    .catch(() => {});
})();
