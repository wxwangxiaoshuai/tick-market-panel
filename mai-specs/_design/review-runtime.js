/* my-render-design-html shared runtime (classic script for file:// compatibility) */
(function () {
  'use strict';

  const COPY = Object.freeze({
    defaultHeading: '技术方案审阅',
    toggleDark: '切换深色',
    toggleLight: '切换浅色',
    copyCode: '复制代码',
    copied: '已复制',
    copyFailed: '复制失败，请手动选中复制',
    zoomIn: '放大查看',
    zoomClose: '关闭预览',
    mermaidSource: '查看图源',
    chartData: '查看图表数据',
    offlineNotice: '外部图表与高亮脚本未加载，已展示原始图源与代码文本。',
    gapPrefix: '方案待补齐：'
  });

  const CDN = Object.freeze({
    hljsLightCss: [
      'https://registry.npmmirror.com/@highlightjs/cdn-assets/11.11.1/files/styles/github.min.css',
      'https://cdn.bootcdn.net/ajax/libs/highlight.js/11.11.1/styles/github.min.css'
    ],
    hljsDarkCss: [
      'https://registry.npmmirror.com/@highlightjs/cdn-assets/11.11.1/files/styles/github-dark.min.css',
      'https://cdn.bootcdn.net/ajax/libs/highlight.js/11.11.1/styles/github-dark.min.css'
    ],
    hljsScript: [
      'https://registry.npmmirror.com/@highlightjs/cdn-assets/11.11.1/files/highlight.min.js',
      'https://cdn.bootcdn.net/ajax/libs/highlight.js/11.11.1/highlight.min.js'
    ],
    mermaidScript: [
      'https://registry.npmmirror.com/mermaid/11.12.0/files/dist/mermaid.min.js',
      'https://cdn.bootcdn.net/ajax/libs/mermaid/11.12.0/mermaid.min.js'
    ],
    echartsScript: [
      'https://registry.npmmirror.com/echarts/5.6.0/files/dist/echarts.min.js',
      'https://cdn.bootcdn.net/ajax/libs/echarts/5.6.0/echarts.min.js'
    ]
  });

  const ICONS = Object.freeze({
    architecture: '<path d="M6 3v12M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM18 9a9 9 0 0 1-9 9"/>',
    database: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/>',
    flow: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
    module: '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.3 7 12 12 20.7 7"/><line x1="12" y1="22" x2="12" y2="12"/>',
    code: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>',
    metrics: '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/>',
    summary: '<path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>'
  });

  const root = document.documentElement;
  const chartInstances = [];
  let hljsLightLink = null;
  let hljsDarkLink = null;
  let lightbox = null;
  let lastZoomTrigger = null;
  let renderSeq = 0;

  function loadWithFallback(urls, buildElement) {
    let idx = 0;
    function next() {
      if (idx >= urls.length) return Promise.reject(new Error('CDN unreachable'));
      const url = urls[idx++];
      return new Promise((resolve, reject) => {
        const el = buildElement(url);
        el.referrerPolicy = 'no-referrer';
        el.onload = () => resolve(el);
        el.onerror = () => { el.remove(); next().then(resolve, reject); };
        document.head.appendChild(el);
      });
    }
    return next();
  }

  function loadScript(urls, kind) {
    return loadWithFallback(urls, (url) => {
      const script = document.createElement('script');
      script.src = url;
      script.dataset.cdn = kind;
      return script;
    });
  }

  function loadStyle(urls, kind) {
    return loadWithFallback(urls, (url) => {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = url;
      link.dataset.cdn = kind;
      return link;
    });
  }

  function readTokens() {
    const cs = getComputedStyle(root);
    const pick = (key, fallback) => cs.getPropertyValue(key).trim() || fallback;
    return {
      isDark: root.dataset.theme === 'dark',
      brand: pick('--doc-brand', '#2563eb'),
      surface: pick('--doc-surface', '#ffffff'),
      surfaceMuted: pick('--doc-surface-muted', '#f1f5f9'),
      text: pick('--doc-text', '#0f172a'),
      border: pick('--doc-border', '#e2e8f0'),
      success: pick('--doc-success', '#15803d'),
      danger: pick('--doc-danger', '#b91c1c'),
      fontSans: pick('--doc-font-sans', 'system-ui, sans-serif')
    };
  }

  function ensureBanner() {
    let banner = document.getElementById('offline-banner');
    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'offline-banner';
      banner.className = 'status-banner';
      banner.setAttribute('role', 'status');
      banner.hidden = true;
      document.body.prepend(banner);
    }
    return banner;
  }

  function markOfflineDegraded() {
    const banner = ensureBanner();
    banner.textContent = COPY.offlineNotice;
    banner.hidden = false;
    document.querySelectorAll('[data-diagram] details, [data-echarts] details').forEach((details) => {
      details.hidden = false;
      details.open = true;
    });
  }

  function ensureLightbox() {
    if (lightbox) return lightbox;
    lightbox = document.createElement('dialog');
    lightbox.className = 'lightbox';
    lightbox.innerHTML = `<div class="lightbox-head"><strong>图表预览</strong><button type="button" class="btn-ghost js-lb-close">${COPY.zoomClose}</button></div><div class="lightbox-body"></div>`;
    document.body.appendChild(lightbox);
    lightbox.querySelector('.js-lb-close').addEventListener('click', () => lightbox.close());
    lightbox.addEventListener('click', (event) => {
      if (event.target === lightbox) lightbox.close();
    });
    lightbox.addEventListener('close', () => {
      if (lastZoomTrigger) lastZoomTrigger.focus();
    });
    return lightbox;
  }

  function ensureZoomButton(figure, stage) {
    if (figure.querySelector('.js-zoom')) return;
    let bar = figure.querySelector('.card-toolbar');
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'card-toolbar';
      figure.prepend(bar);
    }
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn-ghost js-zoom';
    button.textContent = COPY.zoomIn;
    button.addEventListener('click', () => {
      const dlg = ensureLightbox();
      lastZoomTrigger = button;
      dlg.querySelector('.lightbox-body').innerHTML = stage.innerHTML;
      dlg.showModal();
      dlg.querySelector('.js-lb-close').focus();
    });
    bar.appendChild(button);
  }

  function configureMermaid() {
    if (!window.mermaid) return;
    const tokens = readTokens();
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      suppressErrorRendering: true,
      htmlLabels: false,
      theme: 'base',
      fontFamily: tokens.fontSans,
      themeVariables: {
        darkMode: tokens.isDark,
        background: tokens.surface,
        primaryColor: tokens.surfaceMuted,
        primaryBorderColor: tokens.brand,
        primaryTextColor: tokens.text,
        secondaryColor: tokens.surface,
        tertiaryColor: tokens.surfaceMuted,
        lineColor: tokens.brand,
        textColor: tokens.text,
        noteBkgColor: tokens.surfaceMuted,
        noteTextColor: tokens.text
      }
    });
  }

  async function renderMermaidFigure(figure) {
    if (!window.mermaid) return;
    let stage = figure.querySelector('.diagram-output');
    if (!stage) {
      stage = document.createElement('div');
      stage.className = 'diagram-output';
      stage.tabIndex = 0;
      figure.prepend(stage);
    }
    const source = figure.querySelector('[data-mermaid]');
    const details = source ? source.closest('details') : null;
    if (!source) return;
    try {
      const id = `mmd-${++renderSeq}`;
      const { svg } = await window.mermaid.render(id, source.textContent.trim());
      stage.innerHTML = svg;
      const svgEl = stage.querySelector('svg');
      if (svgEl?.viewBox?.baseVal?.width) {
        svgEl.style.setProperty('--diagram-width', `${svgEl.viewBox.baseVal.width}px`);
      }
      stage.hidden = false;
      if (details) details.open = false;
      ensureZoomButton(figure, stage);
    } catch {
      stage.hidden = true;
      if (details) {
        details.hidden = false;
        details.open = true;
      }
    }
  }

  function renderEChartsFigure(figure) {
    if (!window.echarts) return;
    const tokens = readTokens();
    const palette = [tokens.brand, tokens.success, '#3b82f6', '#8b5cf6', '#eab308', tokens.danger];
    let stage = figure.querySelector('.chart-output');
    if (!stage) {
      stage = document.createElement('div');
      stage.className = 'chart-output';
      figure.prepend(stage);
    }
    const details = figure.querySelector('details');
    try {
      const option = JSON.parse(figure.getAttribute('data-echarts') || '{}');
      let chart = window.echarts.getInstanceByDom(stage);
      if (!chart) {
        chart = window.echarts.init(stage, null, { renderer: 'svg' });
        chartInstances.push(chart);
      }
      chart.setOption(Object.assign({
        color: palette,
        backgroundColor: 'transparent',
        textStyle: { color: tokens.text, fontFamily: tokens.fontSans }
      }, option), true);
      stage.hidden = false;
      if (details) details.open = false;
      ensureZoomButton(figure, stage);
    } catch {
      stage.hidden = true;
      if (details) {
        details.hidden = false;
        details.open = true;
      }
    }
  }

  /* Viewport-first + idle-slice lazy scheduler to minimize main-thread blocking */
  function scheduleProgressive(elements, renderFn) {
    const pending = new Set(elements);
    if (!pending.size) return Promise.resolve();
    const idle = window.requestIdleCallback || ((cb) => setTimeout(cb, 50));

    return new Promise((resolve) => {
      let observer = null;
      const runOne = async (el) => {
        if (!pending.has(el)) return;
        pending.delete(el);
        observer?.unobserve(el);
        await renderFn(el);
        if (!pending.size) {
          observer?.disconnect();
          resolve();
        }
      };

      if (window.IntersectionObserver) {
        observer = new IntersectionObserver((entries) => {
          entries.forEach((entry) => {
            if (entry.isIntersecting) runOne(entry.target);
          });
        }, { rootMargin: '320px 0px' });
        pending.forEach((el) => observer.observe(el));
      }

      function pumpIdle() {
        const next = pending.values().next().value;
        if (!next) return;
        runOne(next).then(() => {
          if (pending.size) idle(pumpIdle);
        });
      }
      idle(pumpIdle);
    });
  }

  function syncHljsTheme() {
    const isDark = root.dataset.theme === 'dark';
    if (hljsLightLink) hljsLightLink.disabled = isDark;
    if (hljsDarkLink) hljsDarkLink.disabled = !isDark;
  }

  function initScrollSpy() {
    const links = [...document.querySelectorAll('.doc-nav a[href^="#"], .side-toc a[href^="#"]')];
    if (!links.length || !window.IntersectionObserver) return;
    const targets = [...new Set(links.map((a) => document.querySelector(a.getAttribute('href'))).filter(Boolean))];
    const mark = (id) => {
      links.forEach((a) => {
        if (a.getAttribute('href') === `#${id}`) a.setAttribute('aria-current', 'location');
        else a.removeAttribute('aria-current');
      });
    };
    const spy = new IntersectionObserver((entries) => {
      const visible = entries.find((e) => e.isIntersecting);
      if (visible?.target?.id) mark(visible.target.id);
    }, { rootMargin: '-15% 0px -70% 0px' });
    targets.forEach((el) => spy.observe(el));
  }

  function initChromeAndControls() {
    if (!root.dataset.theme) {
      root.dataset.theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    const brandText = document.querySelector('.brand-id span:last-child');
    if (brandText && !brandText.textContent.trim()) {
      brandText.textContent = COPY.defaultHeading;
    }

    let themeBtn = document.getElementById('theme-toggle');
    if (!themeBtn) {
      const right = document.querySelector('.topbar-right') || document.querySelector('.doc-topbar');
      if (right) {
        themeBtn = document.createElement('button');
        themeBtn.id = 'theme-toggle';
        themeBtn.type = 'button';
        themeBtn.className = 'btn-ghost';
        right.appendChild(themeBtn);
      }
    }
    const syncThemeBtn = () => {
      if (!themeBtn) return;
      const isDark = root.dataset.theme === 'dark';
      const label = isDark ? COPY.toggleLight : COPY.toggleDark;
      themeBtn.textContent = label;
      themeBtn.setAttribute('aria-label', label);
      themeBtn.setAttribute('aria-pressed', String(isDark));
    };
    syncThemeBtn();
    themeBtn?.addEventListener('click', async () => {
      root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
      syncThemeBtn();
      syncHljsTheme();
      configureMermaid();
      for (const fig of document.querySelectorAll('[data-diagram]')) await renderMermaidFigure(fig);
      document.querySelectorAll('[data-echarts]').forEach(renderEChartsFigure);
    });

    document.querySelectorAll('[data-icon]').forEach((el) => {
      const svgPath = ICONS[el.dataset.icon];
      if (svgPath) {
        el.classList.add('sec-icon');
        el.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${svgPath}</svg>`;
      }
    });

    const topNav = document.querySelector('[data-toc]');
    const shell = document.querySelector('.doc-shell');
    if (topNav && shell && !shell.querySelector('.side-toc')) {
      const side = topNav.cloneNode(true);
      side.className = 'side-toc';
      side.removeAttribute('data-toc');
      side.setAttribute('aria-label', '侧栏目录');
      shell.prepend(side);
    }

    document.querySelectorAll('[data-tabs]').forEach((panel) => {
      const tabs = panel.querySelectorAll('[role="tab"]');
      tabs.forEach((tab) => {
        tab.addEventListener('click', () => {
          tabs.forEach((item) => {
            const active = item === tab;
            item.setAttribute('aria-selected', String(active));
            const target = document.getElementById(item.dataset.tabTarget);
            if (target) target.hidden = !active;
          });
        });
      });
    });

    /* Wrap bare section > pre blocks into .code-panel so HTML authors can write minimal <pre><code> */
    document.querySelectorAll('section > pre').forEach((pre) => {
      const wrapper = document.createElement('div');
      wrapper.className = 'code-panel';
      pre.replaceWith(wrapper);
      wrapper.appendChild(pre);
    });

    document.querySelectorAll('.code-panel').forEach((panel) => {
      let head = panel.querySelector('.code-head');
      if (!head) {
        head = document.createElement('div');
        head.className = 'code-head';
        if (panel.dataset.title) {
          const title = document.createElement('span');
          title.textContent = panel.dataset.title;
          head.appendChild(title);
        }
        panel.prepend(head);
      }
      if (!head.querySelector('.js-copy')) {
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'btn-ghost js-copy';
        copyBtn.textContent = COPY.copyCode;
        copyBtn.addEventListener('click', async () => {
          const visiblePre = [...panel.querySelectorAll('pre')].find((p) => !p.hidden);
          if (!visiblePre) return;
          try {
            await navigator.clipboard.writeText(visiblePre.innerText);
            copyBtn.textContent = COPY.copied;
            setTimeout(() => { copyBtn.textContent = COPY.copyCode; }, 1800);
          } catch {
            copyBtn.textContent = COPY.copyFailed;
            setTimeout(() => { copyBtn.textContent = COPY.copyCode; }, 2500);
          }
        });
        head.appendChild(copyBtn);
      }
    });

    initScrollSpy();
  }

  async function boot() {
    ensureBanner();
    initChromeAndControls();

    const tasks = [];
    if (document.querySelector('pre code')) {
      tasks.push(
        Promise.all([
          loadStyle(CDN.hljsLightCss, 'hljs-light'),
          loadStyle(CDN.hljsDarkCss, 'hljs-dark'),
          loadScript(CDN.hljsScript, 'hljs')
        ]).then(([light, dark]) => {
          hljsLightLink = light;
          hljsDarkLink = dark;
          syncHljsTheme();
          window.hljs?.highlightAll();
        })
      );
    }

    const diagrams = [...document.querySelectorAll('[data-diagram]')];
    if (diagrams.length) {
      tasks.push(
        loadScript(CDN.mermaidScript, 'mermaid').then(() => {
          configureMermaid();
          return scheduleProgressive(diagrams, renderMermaidFigure);
        })
      );
    }

    const charts = [...document.querySelectorAll('[data-echarts]')];
    if (charts.length) {
      tasks.push(
        loadScript(CDN.echartsScript, 'echarts').then(async () => {
          await scheduleProgressive(charts, (fig) => Promise.resolve(renderEChartsFigure(fig)));
          if (window.ResizeObserver) {
            const observer = new ResizeObserver(() => chartInstances.forEach((c) => c.resize()));
            document.querySelectorAll('.chart-output').forEach((el) => observer.observe(el));
          }
        })
      );
    }

    const results = await Promise.allSettled(tasks);
    if (results.some((item) => item.status === 'rejected')) {
      markOfflineDegraded();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
