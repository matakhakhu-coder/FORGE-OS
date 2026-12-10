(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const panel = $('panel-streaming'), trigger = $('ctrl-streaming'), form = $('fm-form');
  const slot = $('fm-player'), source = $('fm-source'), status = $('fm-status');
  const key = 'forgemap.streaming.v1';
  const featured = JSON.parse($('fm-catalog').textContent);
  // Pinned hls.js build with a subresource-integrity hash: the browser refuses
  // the file if jsDelivr ever serves anything else for this version.
  const HLS_SRC = 'https://cdn.jsdelivr.net/npm/hls.js@1.6.17/dist/hls.min.js';
  const HLS_SRI = 'sha384-A+DTEBcAPU1Pk7Lby1xo6mi1AwflNlm+ojz8+BPFLErHgB1ZIgxfykSGIG+sPtC5';
  let mine = [], current = null, editing = null, hls = null, loader = null;
  function parse(link) {
    const u = new URL(link);
    if (u.protocol !== 'https:' || u.username || u.password) throw Error('Use an HTTPS link without a username or password.');
    if (['youtube.com','www.youtube.com','m.youtube.com','youtu.be','www.youtube-nocookie.com'].includes(u.hostname)) {
      // A channel's current live broadcast (embed/live_stream?channel=UC…) stays
      // current, unlike one day's broadcast link.
      if (/^\/embed\/live_stream\/?$/.test(u.pathname)) {
        const channel = u.searchParams.get('channel');
        if (!/^UC[\w-]{22}$/.test(channel || '')) throw Error('Paste a YouTube video or live broadcast link.');
        return {type:'YouTube', channel};
      }
      const id = u.hostname === 'youtu.be' ? u.pathname.slice(1) : u.pathname === '/watch' ? u.searchParams.get('v') : u.pathname.match(/^\/(?:embed|live|shorts)\/([^/]+)\/?$/)?.[1];
      if (!/^[\w-]{11}$/.test(id || '')) throw Error('Paste a YouTube video or live broadcast link.');
      return {type:'YouTube', id};
    }
    if (u.pathname === '/' && !u.search || /\.html?$/i.test(u.pathname)) throw Error('Paste the stream address from the station, rather than its homepage.');
    return {type:/\.m3u8$/i.test(u.pathname) ? 'HLS' : /\.(mp3|aac|m4a|oga|ogg|wav|flac)$/i.test(u.pathname) ? 'Audio' : 'Media'};
  }
  try {
    const saved = JSON.parse(localStorage.getItem(key) || '[]');
    if (Array.isArray(saved)) mine = saved.filter(s => {
      try { return typeof s.name === 'string' && !!s.name.trim() && typeof s.link === 'string' && !!parse(s.link); } catch { return false; }
    }).map(({name,link}) => ({name,link}));
  } catch { /* Storage can be disabled. Keep the player usable. */ }
  function persist() {
    try { localStorage.setItem(key, JSON.stringify(mine)); $('fm-storage').textContent = ''; }
    catch { $('fm-storage').textContent = 'Browser storage is unavailable. Changes last for this visit only.'; }
  }
  function button(label, action) {
    const b = document.createElement('button'); b.type = 'button'; b.textContent = label; b.onclick = action; return b;
  }
  function list() {
    for (const [host, rows] of [[$('fm-featured'), featured], [$('fm-mine'), mine]]) {
      host.replaceChildren();
      if (!rows.length) host.textContent = rows === featured ? 'No featured streams yet.' : 'No saved streams yet.';
      for (const row of rows) {
        const line = document.createElement('div'); line.className = 'fm-row';
        const play = button(row.name, () => start(row)), info = document.createElement('small');
        info.textContent = row.detail || (parse(row.link).type + ' · ' + new URL(row.link).hostname);
        play.append(info); play.setAttribute('aria-current', String(current === row)); line.append(play);
        if (rows === mine) {
          line.append(button('Edit', () => editor(row)), button('Remove', () => {
            if (current === row) stop();
            if (editing === row) cancel();
            mine = mine.filter(s => s !== row); persist(); list(); $('fm-add').focus();
          }));
        }
        host.append(line);
      }
    }
  }
  function stop() {
    current = null;
    if (hls) { hls.destroy(); hls = null; }
    const media = slot.querySelector('video,audio');
    if (media) { media.pause(); media.removeAttribute('src'); media.load(); }
    slot.replaceChildren(); source.hidden = true; source.removeAttribute('href');
    $('fm-now').textContent = 'Choose a stream'; status.textContent = '';
  }
  function loadHls() {
    if (!loader) loader = new Promise((resolve,reject) => {
      const s = document.createElement('script'); s.src = HLS_SRC;
      s.integrity = HLS_SRI; s.crossOrigin = 'anonymous'; s.referrerPolicy = 'no-referrer';
      s.onload = () => resolve(window.Hls);
      s.onerror = () => { s.remove(); loader = null; reject(Error()); }; document.head.append(s);
    });
    return loader;
  }
  async function start(row) {
    stop(); current = row; list(); $('fm-now').textContent = row.name;
    source.href = row.source || row.link; source.hidden = false;
    const spec = parse(row.link);
    if (spec.type === 'YouTube') {
      const frame = document.createElement('iframe'); frame.title = row.name; frame.allow = 'autoplay; encrypted-media; fullscreen'; frame.allowFullscreen = true;
      frame.referrerPolicy = 'strict-origin-when-cross-origin';
      frame.src = spec.channel
        ? 'https://www.youtube-nocookie.com/embed/live_stream?channel=' + spec.channel + '&autoplay=1'
        : 'https://www.youtube-nocookie.com/embed/' + spec.id + '?autoplay=1';
      slot.append(frame); status.textContent = 'If the broadcaster blocks this player, choose Open source.'; return;
    }
    const m = document.createElement(spec.type === 'Audio' ? 'audio' : 'video');
    m.controls = true; m.playsInline = true; slot.append(m);
    const live = () => slot.firstChild === m;
    function say(msg) { if (live()) status.textContent = msg; }
    const fail = () => say('Stream unavailable. Try Open source or check the link.');
    function play() { if (live()) m.play().catch(e => { if (e.name === 'NotAllowedError') say('Press play in the player to start.'); else if (e.name !== 'AbortError') fail(); }); }
    m.onplaying = () => say('Playing'); m.onwaiting = () => say('Buffering…'); m.onerror = fail;
    m.onpause = () => say('Paused'); m.onended = () => say('Stream ended.');
    say('Connecting…');
    if (spec.type === 'HLS' && !m.canPlayType('application/vnd.apple.mpegurl')) {
      try {
        const H = await loadHls(); if (!live()) return;
        if (!H || !H.isSupported()) { fail(); return; }
        hls = new H(); hls.on(H.Events.ERROR, (_,e) => { if (e.fatal) fail(); });
        hls.on(H.Events.MANIFEST_PARSED, play); hls.loadSource(row.link); hls.attachMedia(m);
      } catch { fail(); }
    } else { m.src = row.link; play(); }
  }
  function cancel() { form.hidden = true; editing = null; $('fm-add').hidden = false; form.reset(); $('fm-error').textContent = ''; }
  function editor(row) {
    editing = row; form.hidden = false; $('fm-add').hidden = true;
    form.elements.name.value = row?.name || ''; form.elements.link.value = row?.link || '';
    $('fm-error').textContent = ''; form.elements.name.focus();
  }
  form.onsubmit = e => {
    e.preventDefault();
    const name = form.elements.name.value.trim(), link = form.elements.link.value.trim();
    try { if (!name) throw Error('Enter a stream name.'); parse(link); }
    catch (err) { $('fm-error').textContent = err instanceof TypeError ? 'Enter a valid HTTPS stream link.' : err.message; return; }
    if (mine.some(s => s !== editing && s.link === link)) { $('fm-error').textContent = 'This link is already in My streams.'; return; }
    const row = {name,link}; if (editing) mine[mine.indexOf(editing)] = row; else mine.push(row);
    persist(); cancel(); start(row); $('fm-now').scrollIntoView({block:'nearest'}); $('fm-add').focus({preventScroll:true});
  };
  $('fm-add').onclick = () => editor(null);
  $('fm-cancel').onclick = () => { cancel(); $('fm-add').focus(); };
  if (!trigger) { list(); return; } // Standalone workbench preview.
  trigger.onclick = () => window.openPanel('streaming');
  $('fm-stream-close').onclick = () => { window.closePanel(); trigger.focus(); };
  panel.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); $('fm-stream-close').click(); } });
  function sync() {
    const open = panel.classList.contains('open'); trigger.setAttribute('aria-expanded', String(open));
    if (!open) { stop(); cancel(); list(); } else if (!current && featured.length) { start(featured[0]); }
  }
  new MutationObserver(sync).observe(panel, {attributes:true, attributeFilter:['class']});
  list(); sync();
})();
