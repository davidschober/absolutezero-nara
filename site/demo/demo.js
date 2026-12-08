// Shared helpers for the demo pages. No build step, no dependencies.
(function () {
  'use strict';
  const BASE = '{{BASE_URL}}';
  const TILES = '{{TILES}}';
  const PAGES = [
    ['index.html', 'Overview'],
    ['img.html', '<img> tags'],
    ['mirador.html', 'Mirador'],
    ['clover.html', 'Clover'],
    ['uv.html', 'Universal Viewer'],
  ];

  function nav() {
    const here = location.pathname.split('/').pop() || 'index.html';
    const el = document.createElement('nav');
    el.className = 'demo-nav';
    el.innerHTML =
      `<strong><a href="${BASE}/" style="color:inherit">{{TITLE_HTML}}</a></strong>` +
      PAGES.map(([href, label]) =>
        `<a href="${href}${location.search}"${href === here ? ' aria-current="page"' : ''}>${label.replace('<', '&lt;')}</a>`).join('');
    document.body.prepend(el);
  }

  const firstValue = (map) => (map ? (Object.values(map)[0] || [])[0] || '' : '');

  async function manifests() {
    const collection = await (await fetch(`${BASE}/iiif/collection.json`)).json();
    return (collection.items || []).map((item) => ({ id: item.id, label: firstValue(item.label) || item.id }));
  }

  async function services() {
    const index = await (await fetch(`${BASE}/iiif/images/index.json`)).json();
    return (index.images || []).map((s) => s.id);
  }

  /** Resolves when tiles can be requested: after the worker controls the page (tiles: browser). */
  async function ready() {
    if (!window.IIIFWasm) return { active: false, reason: TILES === 'browser' ? 'client script missing' : 'tiles: prebuilt' };
    return window.IIIFWasm.ready;
  }

  function modeText(r) {
    if (TILES !== 'browser') return 'Mode <strong>tiles: prebuilt</strong>: every tile was rendered at build time.';
    return r.active
      ? 'Mode <strong>tiles: browser</strong>: tiles are rendered in your browser (WebAssembly) from a pyramidal TIFF.'
      : `Mode <strong>tiles: browser</strong>, but the Service Worker is inactive (${r.reason}): only preview sizes are available.`;
  }

  /** Toolbar with a manifest picker; calls start(manifestId). Remembers the choice in ?manifest=. */
  async function manifestPage(start) {
    nav();
    const bar = document.getElementById('toolbar');
    bar.className = 'toolbar';
    bar.innerHTML = '<label for="m">Manifest</label><select id="m"></select><a id="json" href="#">JSON</a><span class="mode" id="mode"></span>';
    const r = await ready();
    document.getElementById('mode').innerHTML = modeText(r);
    const list = await manifests();
    const select = document.getElementById('m');
    for (const m of list) select.append(new Option(m.label, m.id));
    const wanted = new URLSearchParams(location.search).get('manifest');
    if (wanted) select.value = wanted;
    const id = select.value || (list[0] && list[0].id);
    if (!id) {
      document.getElementById('mode').textContent = 'The collection has no manifests yet.';
      return;
    }
    document.getElementById('json').href = id;
    select.onchange = () => {
      const p = new URLSearchParams(location.search);
      p.set('manifest', select.value);
      location.search = p.toString();
    };
    start(id, list);
  }

  window.Demo = { BASE, TILES, nav, manifests, services, ready, modeText, manifestPage };
})();
