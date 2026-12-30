/* ClipForge SPA — vanilla JS, no build step. */
(() => {
  'use strict';

  // ---------------------------------------------------------------------
  // tiny helpers
  // ---------------------------------------------------------------------
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const el = (tag, attrs = {}, children = []) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'html') node.innerHTML = v;
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else node.setAttribute(k, v === true ? '' : v);
    }
    for (const c of [].concat(children)) {
      if (c === null || c === undefined) continue;
      node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    }
    return node;
  };
  const escHtml = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const fmtClock = (t) => {
    t = Math.max(0, Number(t) || 0);
    const m = Math.floor(t / 60), s = Math.floor(t % 60);
    return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
  };
  const fmtBytes = (n) => {
    if (!n) return '';
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  };
  let toastTimer = null;
  const toast = (msg, isErr = false) => {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.toggle('err', isErr);
    t.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.add('hidden'), isErr ? 5200 : 2600);
  };

  async function api(path, opts = {}) {
    const init = { ...opts };
    if (init.body && !(init.body instanceof FormData) && typeof init.body !== 'string') {
      init.headers = { 'Content-Type': 'application/json', ...(init.headers || {}) };
      init.body = JSON.stringify(init.body);
    }
    const res = await fetch(path, init);
    const ct = res.headers.get('content-type') || '';
    if (!res.ok) {
      let msg = `Request failed (${res.status})`;
      try {
        const data = ct.includes('json') ? await res.json() : null;
        if (data && data.detail) msg = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
      } catch (_) { /* ignore */ }
      throw new Error(msg);
    }
    if (ct.includes('application/json')) return res.json();
    return res;
  }

  // ---------------------------------------------------------------------
  // app state
  // ---------------------------------------------------------------------
  const ASPECTS = { '9:16': [1080, 1920], '1:1': [1080, 1080], '16:9': [1920, 1080] };
  const STYLE_INFO = [
    { id: 'bold', label: 'Bold' },
    { id: 'box', label: 'Box' },
    { id: 'glow', label: 'Glow' },
    { id: 'karaoke', label: 'Karaoke' },
    { id: 'clean', label: 'Clean' },
    { id: 'pop', label: 'Pop' },
    { id: 'off', label: 'Off' },
  ];
  const CAPTION_STYLES = {
    bold: { max_words: 3, max_chars: 18, max_dur: 2.6, size_k: 1.0, outline: 7.0, upper: true, active_scale: 1.08, char_w: 0.70, font: '"Arial Black", Arial, sans-serif' },
    box: { max_words: 3, max_chars: 17, max_dur: 2.6, size_k: 0.90, outline: 15.0, upper: true, active_scale: 1.06, char_w: 0.70, border_style: 3, font: '"Arial Black", Arial, sans-serif' },
    glow: { max_words: 3, max_chars: 18, max_dur: 2.6, size_k: 1.0, outline: 5.0, upper: true, active_scale: 1.06, char_w: 0.70, font: '"Arial Black", Arial, sans-serif' },
    karaoke: { max_words: 4, max_chars: 22, max_dur: 3.0, size_k: 0.95, outline: 6.0, upper: true, active_scale: 1.0, char_w: 0.70, font: '"Arial Black", Arial, sans-serif' },
    clean: { max_words: 5, max_chars: 26, max_dur: 3.0, size_k: 0.86, outline: 3.0, upper: false, active_scale: 1.0, char_w: 0.52, font: 'Arial, sans-serif' },
    pop: { max_words: 3, max_chars: 18, max_dur: 2.6, size_k: 1.0, outline: 7.0, upper: true, active_scale: 1.32, char_w: 0.70, font: '"Arial Black", Arial, sans-serif' },
  };
  const ACCENTS = ['#FF5A1F', '#FFD23F', '#FF4D8D', '#7CFF6B', '#4DD8FF', '#B388FF', '#FFFFFF'];

  const state = {
    settings: null,
    info: null,
    projects: [],
    project: null,
    clip: null,
    editor: null,
    settingsSaved: null,
  };

  // ---------------------------------------------------------------------
  // routing
  // ---------------------------------------------------------------------
  function showView(name) {
    for (const v of $$('.view')) v.classList.add('hidden');
    const node = $(`#view-${name}`);
    if (node) node.classList.remove('hidden');
    window.scrollTo({ top: 0, behavior: 'instant' in window ? 'instant' : 'auto' });
  }
  function goHash(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
  }

  async function route() {
    const hash = location.hash.replace(/^#\/?/, '');
    const parts = hash.split('/').filter(Boolean);
    stopEditorPlayback();
    if (parts[0] === 'project' && parts[1] && parts[2] === 'edit' && parts[3]) {
      await openEditor(parts[1], parts[3]);
      return;
    }
    if (parts[0] === 'project' && parts[1]) {
      await openResults(parts[1]);
      return;
    }
    showView('home');
    renderRecent();
  }
  window.addEventListener('hashchange', route);

  // ---------------------------------------------------------------------
  // boot: settings, info, recent
  // ---------------------------------------------------------------------
  async function loadSettings() {
    try {
      state.settings = await api('/api/settings');
    } catch (_) {
      state.settings = { model: 'small', language: '', ai_provider: 'offline', ai_base_url: '', ai_model: '', ai_api_key: '', max_clips: 15 };
    }
    state.settingsSaved = JSON.stringify(state.settings);
    fillSettingsForm();
    refreshYtStatus();
  }

  async function refreshYtStatus() {
    try {
      const s = await fetch('/api/youtube/status').then((r) => r.json());
      const el = $('#yt-cookie-status');
      if (el) el.textContent = s.cookies
        ? `YouTube cookies saved (yt-dlp ${s.yt_dlp}). Pasted cookies are never shown again.`
        : `No YouTube cookies saved (yt-dlp ${s.yt_dlp}).`;
    } catch (_) { /* ignore */ }
  }

  function fillSettingsForm() {
    const s = state.settings || {};
    $('#set-model').value = s.model || 'small';
    $('#set-language').value = s.language || '';
    $('#set-provider').value = s.ai_provider || 'offline';
    $('#set-base-url').value = s.ai_base_url || '';
    $('#set-ai-model').value = s.ai_model || '';
    $('#set-api-key').value = s.ai_api_key || '';
    $('#set-max-clips').value = s.max_clips || 15;
    updateProviderFields();
  }
  function updateProviderFields() {
    const p = $('#set-provider').value;
    const isOpenai = p === 'openai';
    $('#set-base-url').placeholder = isOpenai ? 'https://api.openai.com/v1' : 'http://localhost:11434';
    $('#set-base-url').closest('div').style.opacity = p === 'offline' ? '0.45' : '1';
    $('#set-ai-model').closest('div').style.opacity = p === 'offline' ? '0.45' : '1';
    $('#set-api-key').disabled = !isOpenai;
    $('#set-api-key').style.opacity = p === 'offline' ? '0.45' : '1';
  }

  async function saveSettings() {
    const patch = {
      model: $('#set-model').value,
      language: $('#set-language').value,
      ai_provider: $('#set-provider').value,
      ai_base_url: $('#set-base-url').value.trim(),
      ai_model: $('#set-ai-model').value.trim(),
      ai_api_key: $('#set-api-key').value.trim(),
      max_clips: Number($('#set-max-clips').value) || 15,
    };
    const cookiesText = ($('#set-yt-cookies').value || '').trim();
    if (cookiesText) {
      try {
        const r = await fetch('/api/youtube/cookies', { method: 'POST', headers: { 'Content-Type': 'text/plain' }, body: cookiesText });
        if (!r.ok) {
          const body = await r.json().catch(() => ({}));
          throw new Error(body.detail || 'Cookies upload failed');
        }
        $('#set-yt-cookies').value = '';
      } catch (err) {
        toast(err.message, true);
        return;
      }
    }
    try {
      state.settings = await api('/api/settings', { method: 'POST', body: patch });
      state.settingsSaved = JSON.stringify(state.settings);
      $('#settings-dialog').close();
      toast('Settings saved');
      refreshYtStatus();
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function loadInfo() {
    try {
      state.info = await api('/api/info');
      const short = (state.info.ffmpeg || '').split(' ').slice(0, 3).join(' ');
      $('#foot-info').textContent = `${short} · local-only`;
    } catch (_) { /* ignore */ }
  }

  async function renderRecent() {
    let projects = [];
    try {
      projects = (await api('/api/projects')).projects || [];
    } catch (_) { /* ignore */ }
    state.projects = projects;
    const section = $('#recent-section');
    const grid = $('#recent-grid');
    grid.innerHTML = '';
    const usable = projects.filter((p) => p.status === 'ready');
    if (!usable.length) {
      section.classList.add('hidden');
      return;
    }
    section.classList.remove('hidden');
    for (const p of usable.slice(0, 12)) {
      const card = el('div', { class: 'recent-card' }, [
        el('a', {
          class: 'recent-thumb',
          href: `#/project/${p.id}`,
          style: p.poster_url ? `background-image:url('${p.poster_url}')` : '',
        }),
        el('div', { class: 'recent-body' }, [
          el('div', { class: 'recent-name', text: p.name || 'Video', title: p.name || '' }),
          el('div', { class: 'recent-meta' }, [
            el('span', { text: fmtClock(p.duration || 0) }),
            el('span', { text: `· ${p.clips} clips` }),
          ]),
          el('div', { class: 'recent-actions' }, [
            el('a', { href: `#/project/${p.id}`, text: 'Clips' }),
            el('button', {
              type: 'button', text: 'Delete',
              onclick: async () => {
                if (!confirm(`Delete "${p.name}"? This removes the local copy.`)) return;
                try { await api(`/api/projects/${p.id}`, { method: 'DELETE' }); renderRecent(); } catch (err) { toast(err.message, true); }
              },
            }),
          ]),
        ]),
      ]);
      grid.appendChild(card);
    }
  }

  // ---------------------------------------------------------------------
  // home: upload + youtube
  // ---------------------------------------------------------------------
  function initHome() {
    const fileInput = $('#file-input');
    const dropzone = $('#dropzone');
    $('#btn-choose').addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', () => {
      if (fileInput.files && fileInput.files[0]) startUpload(fileInput.files[0]);
    });
    ['dragenter', 'dragover'].forEach((ev) => {
      document.addEventListener(ev, (e) => {
        if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes('Files')) return;
        e.preventDefault();
        if (!$('#view-home').classList.contains('hidden')) dropzone.classList.add('drag');
      });
    });
    document.addEventListener('dragleave', (e) => {
      if (e.relatedTarget === null) dropzone.classList.remove('drag');
    });
    document.addEventListener('drop', (e) => {
      if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
      e.preventDefault();
      dropzone.classList.remove('drag');
      if (!$('#view-home').classList.contains('hidden')) startUpload(e.dataTransfer.files[0]);
    });
    $('#yt-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const url = $('#yt-url').value.trim();
      if (!url) { toast('Paste a YouTube link first', true); return; }
      const prompt = $('#hero-prompt').value.trim();
      const btn = e.target.querySelector('button[type="submit"]');
      try {
        if (btn) { btn.disabled = true; btn.dataset.label = btn.textContent; btn.textContent = 'Checking video…'; }
        // The datacenter server is bot-checked by YouTube; fetch the video metadata
        // (and captions) through an Invidious mirror from the visitor's own IP instead.
        const mirror = await fetchMirrorMeta(url);
        // Datacenter IPs are also refused by googlevideo, so stream the media through
        // this browser and hand the bytes to the server when possible.
        if (mirror.invidious_meta && await relayYoutube(url, prompt, mirror)) return;
        const res = await api('/api/analyze/youtube', { method: 'POST', body: { url, prompt, ...mirror } });
        beginProgress(res.project_id, res.job_id, `Fetching ${url}`);
      } catch (err) {
        toast(err.message, true);
      } finally {
        if (btn) { btn.disabled = false; if (btn.dataset.label) btn.textContent = btn.dataset.label; }
      }
    });
    $$('[data-home-link]').forEach((a) => {
      a.addEventListener('click', (e) => {
        e.preventDefault();
        if (!$('#view-home').classList.contains('hidden')) {
          const target = $(a.getAttribute('href'));
          if (target) target.scrollIntoView({ behavior: 'smooth' });
        } else {
          goHash('#/');
          setTimeout(() => { const target = $(a.getAttribute('href')); if (target) target.scrollIntoView({ behavior: 'smooth' }); }, 80);
        }
      });
    });
  }

  const MIRROR_BASES = ['https://yt.chocolatemoo53.com'];

  function youtubeVideoId(url) {
    const m = String(url || '').match(/(?:v=|youtu\.be\/|shorts\/|live\/|embed\/)([A-Za-z0-9_-]{11})/);
    return m ? m[1] : null;
  }

  async function fetchMirrorMeta(url) {
    const vid = youtubeVideoId(url);
    if (!vid) return {};
    for (const base of MIRROR_BASES) {
      try {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 9000);
        let meta;
        try {
          const r = await fetch(`${base}/api/v1/videos/${vid}`, { signal: ctrl.signal });
          if (!r.ok) continue;
          meta = await r.json();
        } finally {
          clearTimeout(timer);
        }
        if (!meta || meta.type === 'error' || meta.videoId !== vid) continue;
        const out = { invidious_meta: meta, invidious_source: base };
        const caps = Array.isArray(meta.captions) ? meta.captions : [];
        const pick = caps.find((c) => String(c.language_code || '').toLowerCase().startsWith('en')) || caps[0];
        if (pick && pick.label) {
          try {
            const cr = await fetch(`${base}/api/v1/captions/${vid}?label=${encodeURIComponent(pick.label)}`);
            if (cr.ok) {
              const text = await cr.text();
              if (text.includes('WEBVTT') && text.length < 4000000) out.invidious_captions = text;
            }
          } catch (err) { /* captions optional: server falls back to Whisper */ }
        }
        return out;
      } catch (err) { /* mirror unreachable from this browser: let the server try */ }
    }
    return {};
  }

  function relaySize(f) {
    return Number(f.clen || f.contentLength || 0) || 0;
  }

  function relayHeight(f) {
    const m = /^(\d+)/.exec(String(f.qualityLabel || f.resolution || ''));
    return m ? Number(m[1]) : Number(f.height || 0);
  }

  function pickRelayFormats(meta) {
    const SOFT = 180 * 1024 * 1024;
    const HARD = 400 * 1024 * 1024;
    const adaptive = (meta.adaptiveFormats || []).filter((f) => f && f.type);
    const videos = adaptive.filter((f) => String(f.type).startsWith('video/') && relayHeight(f) <= 1080 && relayHeight(f) > 0);
    const audios = adaptive.filter((f) => String(f.type).startsWith('audio/'));
    const aMp4 = audios.filter((a) => /mp4/.test(String(a.type)));
    const audio = (aMp4.length ? aMp4 : audios).sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0))[0] || null;
    const pref = (f) => (/avc1/.test(String(f.type)) ? 2 : 0) + (/mp4/.test(String(f.type)) ? 1 : 0);
    let cands = [];
    if (audio) {
      for (const v of videos) {
        cands.push({ kind: 'pair', video: v, audio, height: relayHeight(v), pref: pref(v) * 2 + pref(audio), total: relaySize(v) + relaySize(audio) });
      }
    }
    const combined = (meta.formatStreams || []).filter((f) => f && String(f.type || '').startsWith('video/mp4') && relayHeight(f) <= 1080 && relayHeight(f) > 0);
    for (const c of combined) {
      cands.push({ kind: 'combined', video: c, audio: null, height: relayHeight(c), pref: pref(c), total: relaySize(c) });
    }
    if (!cands.length) return null;
    cands.sort((a, b) => b.height - a.height || b.pref - a.pref || b.total - a.total);
    let pick = cands.find((c) => c.total > 0 && c.total <= SOFT);
    if (!pick) {
      const sized = cands.filter((c) => c.total > 0).sort((a, b) => a.total - b.total);
      pick = sized[0] || cands[0];
    }
    if (pick.total > HARD) return null;
    return pick;
  }

  async function fetchRelayBlob(urls, onBytes) {
    let lastErr = null;
    for (const u of urls) {
      if (!u) continue;
      try {
        const r = await fetch(u, { credentials: 'omit', mode: 'cors' });
        if (!r.ok) { lastErr = new Error(`HTTP ${r.status}`); continue; }
        const chunks = [];
        let got = 0;
        if (!r.body || !r.body.getReader) {
          const buf = new Uint8Array(await r.arrayBuffer());
          if (buf.length < 100) { lastErr = new Error('empty stream'); continue; }
          return new Blob([buf], { type: 'application/octet-stream' });
        }
        const reader = r.body.getReader();
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          if (value && value.length) { chunks.push(value); got += value.length; if (onBytes) onBytes(got); }
        }
        if (got < 100) { lastErr = new Error('empty stream'); continue; }
        return new Blob(chunks, { type: 'application/octet-stream' });
      } catch (err) {
        lastErr = err;
      }
    }
    throw lastErr || new Error('stream failed');
  }

  function relayUpload(fd, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/analyze/youtube-relay');
      xhr.upload.onprogress = (ev) => { if (ev.lengthComputable && onProgress) onProgress(ev.loaded / ev.total); };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try { resolve(JSON.parse(xhr.responseText)); } catch (err) { reject(new Error('Unexpected server response')); }
        } else {
          let msg = xhr.responseText || `HTTP ${xhr.status}`;
          try { const j = JSON.parse(xhr.responseText); if (j && j.detail) msg = j.detail; } catch (err) { /* keep raw */ }
          reject(new Error(msg));
        }
      };
      xhr.onerror = () => reject(new Error('Upload to the server failed'));
      xhr.send(fd);
    });
  }

  async function relayYoutube(url, prompt, mirror) {
    const meta = mirror.invidious_meta;
    const base = mirror.invidious_source;
    const vid = meta.videoId || youtubeVideoId(url);
    const pick = pickRelayFormats(meta);
    if (!vid || !pick) return false;
    // The mirror's /latest_version 302 lacks CORS headers, so fetch its companion hosts
    // directly (they answer with Access-Control-Allow-Origin: *). Direct googlevideo
    // URLs have no CORS either and are IP-bound to the datacenter.
    const baseHost = new URL(base).host;
    const companionHosts = [];
    if (/^yt\./.test(baseHost)) {
      for (let n = 1; n <= 8; n++) companionHosts.push(baseHost.replace(/^yt\./, `yt-comp${n}.`));
    }
    const q = (fmt) => `latest_version?id=${encodeURIComponent(vid)}&itag=${encodeURIComponent(fmt.itag)}&local=true`;
    const fmtUrl = (fmt) => [
      ...companionHosts.map((h) => `https://${h}/companion/${q(fmt)}`),
      `${base}/companion/${q(fmt)}`,
    ];
    try {
      showView('progress');
      setProgressUi({ title: `Fetching ${meta.title || 'video'}`, message: 'Downloading via your browser…', percent: 0.01, stage: 'downloading' });
      const total = pick.total || 1;
      let done = 0;
      const onBytes = (n, before) => {
        const p = Math.min(1, (before + n) / total);
        setProgressUi({ percent: 0.01 + 0.36 * p, message: `Downloading via your browser… ${Math.round(p * 100)}%` });
      };
      const vBlob = await fetchRelayBlob(fmtUrl(pick.video), (n) => onBytes(n, 0));
      done = vBlob.size;
      let aBlob = null;
      if (pick.audio) {
        aBlob = await fetchRelayBlob(fmtUrl(pick.audio), (n) => onBytes(n, done));
      }
      const fd = new FormData();
      fd.append('video', vBlob, 'video.mp4');
      if (aBlob) fd.append('audio', aBlob, 'audio.m4a');
      fd.append('title', meta.title || 'YouTube video');
      fd.append('url', url);
      fd.append('prompt', prompt || '');
      if (mirror.invidious_captions) fd.append('captions_vtt', mirror.invidious_captions);
      fd.append('subtitle_kind', 'invidious:en');
      setProgressUi({ percent: 0.38, message: 'Sending video to the server…' });
      const res = await relayUpload(fd, (p) => {
        setProgressUi({ percent: 0.38 + 0.58 * p, message: `Uploading to the server… ${Math.round(p * 100)}%` });
      });
      beginProgress(res.project_id, res.job_id, meta.title || url);
      return true;
    } catch (err) {
      console.warn('browser relay failed, falling back to server download', err);
      return false;
    }
  }

  async function startUpload(file) {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('prompt', $('#hero-prompt').value.trim());
    try {
      showView('progress');
      setProgressUi({ title: `Uploading ${file.name}`, message: 'Sending to the local server…', percent: 0.01, stage: 'uploading' });
      const res = await api('/api/analyze/upload', { method: 'POST', body: fd });
      beginProgress(res.project_id, res.job_id, file.name);
    } catch (err) {
      showProgressError(err.message, null);
    }
  }

  // ---------------------------------------------------------------------
  // progress
  // ---------------------------------------------------------------------
  const STAGES = ['downloading', 'probing', 'audio', 'energy', 'transcribe', 'faces', 'ranking', 'finishing'];
  let pollAbort = 0;

  function setProgressUi({ title, message, percent, stage, done, error }) {
    if (title !== undefined) $('#progress-title').textContent = title;
    if (message !== undefined) $('#progress-msg').textContent = message;
    if (percent !== undefined) {
      const pct = Math.round(clamp(percent, 0, 1) * 100);
      $('#progress-bar').style.width = pct + '%';
      $('#progress-pct').textContent = pct + '%';
    }
    const spinner = $('#progress-spinner');
    spinner.classList.toggle('done', !!done);
    spinner.classList.toggle('err', !!error);
    if (stage) {
      const idx = STAGES.indexOf(stage);
      $$('#stage-list li').forEach((li) => {
        const sIdx = STAGES.indexOf(li.dataset.stage);
        li.classList.toggle('active', !done && !error && li.dataset.stage === stage);
        li.classList.toggle('done', sIdx < idx || !!done);
      });
    }
    $('#progress-error').classList.toggle('hidden', !error);
    $('#btn-progress-cancel').classList.toggle('hidden', !!error || !!done);
  }

  function showProgressError(msg, projectId) {
    $('#progress-spinner').classList.remove('done');
    $('#progress-spinner').classList.add('err');
    $('#progress-title').textContent = 'Could not finish this video';
    $('#progress-msg').textContent = '';
    $('#progress-error-msg').textContent = msg || 'Unknown error';
    $('#progress-error').classList.remove('hidden');
    $('#btn-progress-cancel').classList.add('hidden');
    $('#progress-error .btn-ghost').onclick = () => { goHash('#/'); };
  }

  function beginProgress(projectId, jobId, label) {
    pollAbort += 1;
    const myToken = pollAbort;
    showView('progress');
    $('#progress-error').classList.add('hidden');
    $('#progress-title').textContent = `Analyzing ${label || 'your video'}…`;
    setProgressUi({ message: 'Starting…', percent: 0.0, stage: 'downloading' });
    $('#btn-progress-cancel').onclick = () => { pollAbort += 1; goHash('#/'); };

    const tick = async () => {
      if (myToken !== pollAbort) return;
      try {
        const status = await api(`/api/projects/${projectId}/status?job_id=${encodeURIComponent(jobId)}`);
        const job = status.job;
        if (myToken !== pollAbort) return;
        if (job) {
          setProgressUi({
            message: job.message || 'Working…',
            percent: job.progress ?? 0.01,
            stage: job.stage,
            error: job.state === 'error',
          });
          if (job.state === 'error') {
            showProgressError(job.error || job.message || 'Analysis failed', projectId);
            return;
          }
        }
        if (status.project_status === 'ready' || (job && job.state === 'done')) {
          setProgressUi({ message: 'Done — loading clips…', percent: 1, stage: 'finishing', done: true });
          await sleep(320);
          if (myToken !== pollAbort) return;
          goHash(`#/project/${projectId}`);
          return;
        }
        if (status.project_status === 'error') {
          const p = await api(`/api/projects/${projectId}`);
          showProgressError(p.error || 'Analysis failed', projectId);
          return;
        }
      } catch (err) {
        if (myToken !== pollAbort) return;
        showProgressError(err.message, projectId);
        return;
      }
      setTimeout(tick, 900);
    };
    tick();
  }

  // ---------------------------------------------------------------------
  // results
  // ---------------------------------------------------------------------
  let resultsProject = null;
  let searchIndex = [];

  async function openResults(pid) {
    showView('results');
    $('#results-title').textContent = 'Loading…';
    $('#results-meta').textContent = '';
    $('#clips-grid').innerHTML = '';
    try {
      const project = await api(`/api/projects/${pid}`);
      resultsProject = project;
      renderResults(project);
    } catch (err) {
      $('#results-title').textContent = 'Project not found';
      $('#clips-grid').innerHTML = `<div class="empty-state">${escHtml(err.message)}</div>`;
    }
  }

  function renderResults(project) {
    const clips = project.clips || [];
    $('#results-title').textContent = project.name || 'Clips';
    const engine = project.engine ? ` · ${project.engine}` : '';
    const promptBit = project.prompt ? ` · brief: “${project.prompt}”` : '';
    $('#results-meta').textContent = `${clips.length} clips ranked · source ${fmtClock(project.duration || 0)} · ${project.width || '?'}×${project.height || '?'}${engine}${promptBit}`;
    $('#rerank-prompt').value = project.prompt || '';
    $('#btn-clip-list').href = `/api/projects/${project.id}/clip-list.txt`;
    $('#btn-clip-list').setAttribute('download', `${(project.name || 'clips').replace(/[^\w\- ]+/g, '')}-clips.txt`);

    const grid = $('#clips-grid');
    grid.innerHTML = '';
    if (!clips.length) {
      grid.innerHTML = `<div class="empty-state">No clips were found. Try a shorter or speech-heavy video, or re-rank with a brief.</div>`;
      return;
    }
    clips.forEach((clip, idx) => {
      const scoreCls = clip.score >= 80 ? '' : clip.score >= 65 ? 'mid' : 'low';
      const card = el('article', { class: 'clip-card' }, [
        el('a', {
          class: 'clip-thumb', href: `#/project/${project.id}/edit/${clip.id}`,
          style: `background-image:url('/api/projects/${project.id}/thumbs/${clip.id}.jpg')`,
          'aria-label': `Open ${clip.title || 'clip'}`,
        }, [
          el('span', { class: `clip-score ${scoreCls}`, text: String(Math.round(clip.score)) }),
          el('span', { class: 'clip-dur', text: fmtClock(clip.end - clip.start) }),
          el('span', { class: 'clip-play' }, [el('span', { text: '▶' })]),
        ]),
        el('div', { class: 'clip-body' }, [
          el('h3', { class: 'clip-title', text: clip.title || `Moment ${idx + 1}` }),
          clip.hook ? el('p', { class: 'clip-hook', text: `“${clip.hook}”` }) : null,
          clip.reason ? el('p', { class: 'clip-reason', text: clip.reason }) : null,
          el('div', { class: 'clip-foot' }, [
            el('button', {
              class: 'quick', type: 'button', text: 'Quick MP4',
              onclick: () => quickExport(project, clip, idx),
            }),
            el('button', {
              class: 'open', type: 'button', text: 'Open editor',
              onclick: () => goHash(`#/project/${project.id}/edit/${clip.id}`),
            }),
          ]),
        ]),
      ]);
      grid.appendChild(card);
    });
  }

  async function quickExport(project, clip, idx) {
    toast('Rendering a default vertical cut…');
    try {
      const res = await api(`/api/projects/${project.id}/export`, {
        method: 'POST',
        body: { spec: defaultSpec(project, clip), title: clip.title || 'Clip' },
      });
      await pollExport(res.job_id, project.id);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function pollExport(jobId, projectId) {
    // quick export runs quietly in background, then triggers download + toast
    let job;
    for (;;) {
      await sleep(700);
      job = await api(`/api/jobs/${jobId}`);
      if (job.state === 'done' || job.state === 'error') break;
    }
    if (job.state === 'error') throw new Error(job.error || job.message || 'Export failed');
    const result = job.result || {};
    if (result.download_url) {
      const a = el('a', { href: result.download_url, download: '' });
      document.body.appendChild(a);
      a.click();
      a.remove();
    }
    toast('MP4 ready — check your downloads');
    return result;
  }

  function initResults() {
    $('#btn-results-home').addEventListener('click', () => goHash('#/'));
    $('#btn-new-video').addEventListener('click', () => goHash('#/'));
    $('#btn-rerank').addEventListener('click', async () => {
      if (!resultsProject) return;
      const prompt = $('#rerank-prompt').value.trim();
      const btn = $('#btn-rerank');
      btn.disabled = true;
      btn.textContent = 'Re-ranking…';
      try {
        const res = await api(`/api/projects/${resultsProject.id}/reanalyze`, { method: 'POST', body: { prompt } });
        let job;
        for (;;) {
          await sleep(800);
          job = await api(`/api/jobs/${res.job_id}`);
          if (job.state === 'done' || job.state === 'error') break;
        }
        if (job.state === 'error') throw new Error(job.error || 'Re-rank failed');
        const project = await api(`/api/projects/${resultsProject.id}`);
        resultsProject = project;
        renderResults(project);
        buildSearchIndex(project);
        toast('Clips re-ranked');
      } catch (err) {
        toast(err.message, true);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Re-rank';
      }
    });

    const searchInput = $('#transcript-search');
    const searchBox = $('#search-results');
    searchInput.addEventListener('input', () => {
      const q = searchInput.value.trim().toLowerCase();
      if (!q || !resultsProject) { searchBox.classList.add('hidden'); return; }
      if (!searchIndex.length) buildSearchIndex(resultsProject);
      const hits = searchIndex.filter((s) => s.text.toLowerCase().includes(q)).slice(0, 14);
      searchBox.innerHTML = '';
      if (!hits.length) {
        searchBox.appendChild(el('div', { class: 'search-empty', text: 'No matching moments in the transcript.' }));
      } else {
        for (const hit of hits) {
          searchBox.appendChild(el('div', {
            class: 'search-hit', style: 'cursor:pointer',
            onclick: () => createManualClip(hit),
          }, [
            el('p', { text: hit.text }),
            el('small', { text: fmtClock(hit.s) }),
          ]));
        }
      }
      searchBox.classList.remove('hidden');
    });
    searchInput.addEventListener('blur', () => setTimeout(() => searchBox.classList.add('hidden'), 180));
    searchInput.addEventListener('focus', () => { if (searchInput.value.trim()) searchBox.classList.remove('hidden'); });
  }

  function buildSearchIndex(project) {
    searchIndex = (project.sentences || []).map((s) => ({ ...s }));
  }

  async function createManualClip(hit) {
    if (!resultsProject) return;
    // a manual clip is a virtual clip: navigate to editor with a custom id handled via sessionStorage
    const pid = resultsProject.id;
    const clipId = 'manual_' + Date.now().toString(36);
    const manual = {
      id: clipId, start: Math.max(0, hit.s - 0.15), end: Math.min(resultsProject.duration, Math.max(hit.s + 2.5, hit.e + 0.15)),
      score: 0, title: hit.text.slice(0, 60), reason: 'Created from transcript search', hook: hit.text,
    };
    const key = `clipforge_manual_${pid}`;
    const store = JSON.parse(sessionStorage.getItem(key) || '{}');
    store[clipId] = manual;
    sessionStorage.setItem(key, JSON.stringify(store));
    goHash(`#/project/${pid}/edit/${clipId}`);
  }

  // ---------------------------------------------------------------------
  // editor state + helpers
  // ---------------------------------------------------------------------
  let editorAbort = 0;
  const ed = {
    project: null, clip: null, spec: null, plan: null, webcam: null, captionText: '',
    selectedWord: null, words: [], planSeq: 0, planTimer: null,
    video: null, playing: false, outTime: 0, lastFrame: 0, raf: 0, audioCtx: null, sourceNode: null,
    exportUrl: null, exportId: null,
  };

  function defaultSpec(project, clip) {
    const wc = project.webcam;
    let reframe = 'auto';
    if (wc && wc.corner) {
      // Leave auto; the user can pick gaming/screen in the Reframe tab (hinted there).
    }
    return {
      clip_id: clip.id,
      start: clip.start,
      end: clip.end,
      aspect: '9:16',
      reframe,
      style: 'bold',
      accent: '#FF5A1F',
      font_scale: 1.0,
      uppercase: null,
      cut_silences: false,
      silence_ms: 550,
      cut_fillers: false,
      hook_teaser: false,
      punch_in: false,
      loudnorm: true,
      crop_offset: 0.0,
      word_edits: {},
    };
  }

  function getManualClip(pid, cid) {
    try {
      const store = JSON.parse(sessionStorage.getItem(`clipforge_manual_${pid}`) || '{}');
      return store[cid] || null;
    } catch (_) { return null; }
  }

  function setEditorUrl(clipId) {
    const want = `#/project/${ed.project.id}/edit/${clipId}`;
    if (location.hash !== want) history.replaceState(null, '', want);
  }

  async function openEditor(pid, cid) {
    const token = ++editorAbort;
    showView('editor');
    stopEditorPlayback();
    $('#ed-title').value = 'Loading…';
    $('#ed-sub').textContent = '';
    try {
      const project = await api(`/api/projects/${pid}`);
      if (token !== editorAbort) return;
      let clip = (project.clips || []).find((c) => c.id === cid);
      if (!clip) clip = getManualClip(pid, cid);
      if (!clip) { toast('Clip not found', true); goHash(`#/project/${pid}`); return; }

      ed.project = project;
      ed.clip = clip;
      ed.webcam = project.webcam || null;
      ed.spec = defaultSpec(project, clip);
      ed.selectedWord = null;
      ed.words = project.words || [];
      ed.plan = null;
      ed.exportUrl = null;
      ed.exportId = null;
      ed.outTime = 0;

      $('#ed-title').value = clip.title || 'Clip';
      $('#ed-sub').textContent = `${fmtClock(clip.start)} – ${fmtClock(clip.end)} of ${fmtClock(project.duration || 0)} · ${project.width || '?'}×${project.height || '?'}`;
      $('#export-result').classList.add('hidden');
      $('#export-result').innerHTML = '';
      $('#export-progress').classList.add('hidden');
      $('#quick-downloads').classList.remove('hidden');

      setupEditorControls();
      renderStyleGrid();
      renderAccentSwatches();
      renderWordStrip();
      updateTrimLabels();
      syncSpecControls();
      updateWebcamNote();
      setEditorTab('trim');

      await loadEditorVideo();
      await refreshPlan(true);
    } catch (err) {
      if (token !== editorAbort) return;
      toast(err.message, true);
      goHash('#/');
    }
  }

  // ---------------------------------------------------------------------
  // editor video + audio engine
  // ---------------------------------------------------------------------
  const CAPTURE_FPS = 30;
  const captureCanvas = document.createElement('canvas');

  function loadEditorVideo() {
    return new Promise((resolve) => {
      stopEditorPlayback();
      const old = ed.video;
      if (old) {
        try { old.pause(); } catch (_) { /* ignore */ }
        old.removeAttribute('src');
        old.load();
        ed.video = null;
      }
      if (!ed.project.has_video) { resolve(); return; }
      const video = document.createElement('video');
      video.preload = 'auto';
      video.playsInline = true;
      video.muted = true; // audio is played through Web Audio for the cut/EDL
      video.crossOrigin = 'anonymous';
      video.src = `/api/projects/${ed.project.id}/video`;
      video.addEventListener('loadedmetadata', () => {
        if (ed.video !== video) return;
        resolve();
      }, { once: true });
      video.addEventListener('error', () => { resolve(); }, { once: true });
      const redraw = () => { if (ed.video === video && !ed.playing) { drawPreview(); } };
      video.addEventListener('seeked', redraw);
      video.addEventListener('loadeddata', redraw);
      video.addEventListener('canplay', redraw);
      ed.video = video;
      setupCanvasSize();
    });
  }

  function setupCanvasSize() {
    const canvas = $('#preview-canvas');
    const [W, H] = ASPECTS[(ed.spec && ed.spec.aspect) || '9:16'];
    // Assigning width/height clears the canvas; only touch it when the aspect changed.
    if (canvas.width !== W) canvas.width = W;
    if (canvas.height !== H) canvas.height = H;
    const shell = $('#preview-shell');
    const maxH = Math.min(window.innerHeight * 0.72, 760);
    const ratio = W / H;
    const maxW = shell.clientWidth || 520;
    let h = maxH, w = h * ratio;
    if (w > maxW) { w = maxW; h = w / ratio; }
    canvas.style.width = `${Math.round(w)}px`;
    canvas.style.height = `${Math.round(h)}px`;
  }
  window.addEventListener('resize', () => {
    if (!ed.project) return;
    setupCanvasSize();
    if (!ed.playing) drawPreview();
  });

  function currentSeg(outT) {
    const segs = (ed.plan && ed.plan.segments) || [];
    for (let i = 0; i < segs.length; i++) {
      const s = segs[i];
      if (outT >= s.out_start - 0.0005 && outT < s.out_end - 0.0005) return s;
    }
    return segs.length ? segs[segs.length - 1] : null;
  }

  function outputDuration() {
    if (ed.plan) return ed.plan.duration;
    return Math.max(0.1, (ed.spec.end - ed.spec.start));
  }

  async function ensureAudioGraph() {
    if (ed.audioCtx || !ed.video) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      ed.audioCtx = new Ctx();
      ed.sourceNode = ed.audioCtx.createMediaElementSource(ed.video);
      ed.sourceNode.connect(ed.audioCtx.destination);
      ed.video.muted = false;
      ed.video.volume = 1;
    } catch (_) { /* audio preview degrades gracefully */ }
  }

  function stopEditorPlayback() {
    ed.playing = false;
    if (ed.raf) { cancelAnimationFrame(ed.raf); ed.raf = 0; }
    if (ed.video) { try { ed.video.pause(); } catch (_) { /* ignore */ } }
    if (ed.audioCtx && ed.audioCtx.state === 'running') { try { ed.audioCtx.suspend(); } catch (_) { /* ignore */ } }
    const playBtn = $('#btn-play');
    if (playBtn) playBtn.textContent = '▶';
    const overlay = $('#play-overlay');
    if (overlay) overlay.classList.remove('hidden');
  }

  function seekOutput(t) {
    const segs = (ed.plan && ed.plan.segments) || [];
    if (!segs.length) return;
    t = clamp(t, 0, outputDuration());
    let seg = segs.find((s) => t >= s.out_start && t < s.out_end) || segs[segs.length - 1];
    const srcT = clamp(seg.src_start + (t - seg.out_start), 0, Math.max(0, (ed.project.duration || seg.src_end) - 0.02));
    ed.outTime = t;
    if (ed.video) {
      try { ed.video.currentTime = srcT; } catch (_) { /* ignore */ }
    }
    updateTransport();
  }

  async function startPlayback() {
    if (!ed.plan || !ed.plan.segments.length) return;
    await ensureAudioGraph();
    if (ed.audioCtx && ed.audioCtx.state === 'suspended') { try { await ed.audioCtx.resume(); } catch (_) { /* ignore */ } }
    if (ed.outTime >= outputDuration() - 0.05) seekOutput(0);
    ed.playing = true;
    $('#play-overlay').classList.add('hidden');
    $('#btn-play').textContent = '❚❚';
    ed.lastFrame = performance.now();
    const seg = currentSeg(ed.outTime);
    if (ed.video && seg) {
      try { ed.video.currentTime = seg.src_start + (ed.outTime - seg.out_start); } catch (_) { /* ignore */ }
      ed.video.play().catch(() => { /* autoplay may be blocked */ });
    }
    const loop = (now) => {
      if (!ed.playing) return;
      const dt = Math.min(0.1, (now - ed.lastFrame) / 1000);
      ed.lastFrame = now;
      const segs = ed.plan.segments;
      let seg = currentSeg(ed.outTime);
      if (!seg) { stopEditorPlayback(); return; }
      // are we using real video playback or the timer fallback?
      let realTimeOk = false;
      if (ed.video && ed.video.readyState >= 2 && !ed.video.paused) {
        const want = seg.src_start + (ed.outTime - seg.out_start);
        if (Math.abs(ed.video.currentTime - want) < 0.35) {
          // trust the video clock, mapped back to output time
          ed.outTime = seg.out_start + (ed.video.currentTime - seg.src_start);
          realTimeOk = true;
        }
      }
      if (!realTimeOk) {
        ed.outTime += dt;
        if (ed.video && ed.video.readyState >= 2) {
          const want = seg.src_start + (ed.outTime - seg.out_start);
          if (Math.abs(ed.video.currentTime - want) > 0.12) { try { ed.video.currentTime = want; } catch (_) { /* ignore */ } }
        }
      }
      if (ed.outTime >= seg.out_end - 0.001) {
        const idx = segs.indexOf(seg);
        const next = segs[idx + 1];
        if (!next) {
          ed.outTime = outputDuration();
          stopEditorPlayback();
          drawPreview();
          updateTransport();
          return;
        }
        ed.outTime = next.out_start;
        seg = next;
        if (ed.video) {
          try { ed.video.currentTime = seg.src_start; } catch (_) { /* ignore */ }
          ed.video.play().catch(() => { /* ignore */ });
        }
        updateTransport();
      }
      drawPreview();
      updateTransport();
      ed.raf = requestAnimationFrame(loop);
    };
    ed.raf = requestAnimationFrame(loop);
  }

  // ---------------------------------------------------------------------
  // canvas drawing (mirrors the FFmpeg filter graph)
  // ---------------------------------------------------------------------
  function drawSourceRegion(ctx, v, rect, dx, dy, dw, dh) {
    const vw = v.videoWidth || ed.project.width || 1920;
    const vh = v.videoHeight || ed.project.height || 1080;
    const sx = (rect ? rect[0] : 0) * vw;
    const sy = (rect ? rect[1] : 0) * vh;
    const sw = (rect ? rect[2] : 1) * vw;
    const sh = (rect ? rect[3] : 1) * vh;
    if (sw <= 0 || sh <= 0) return;
    ctx.drawImage(v, sx, sy, sw, sh, dx, dy, dw, dh);
  }

  function drawCover(ctx, v, dx, dy, dw, dh) {
    const vw = v.videoWidth || ed.project.width || 1920;
    const vh = v.videoHeight || ed.project.height || 1080;
    if (!vw || !vh) return;
    const scale = Math.max(dw / vw, dh / vh);
    const cw = vw * scale, ch = vh * scale;
    ctx.drawImage(v, dx + (dw - cw) / 2, dy + (dh - ch) / 2, cw, ch);
  }

  function drawPreview() {
    const canvas = $('#preview-canvas');
    const ctx = canvas.getContext('2d');
    const W = canvas.width, H = canvas.height;
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, W, H);
    if (!ed.plan || !ed.plan.segments.length) return;
    const t = clamp(ed.outTime, 0, ed.plan.duration - 0.0001);
    const seg = currentSeg(t);
    if (!seg) return;
    const v = ed.video;
    if (v && v.readyState >= 2 && v.videoWidth) {
      const layout = seg.layout || 'single';
      if (layout === 'fit') {
        // blurred background + fit foreground
        ctx.save();
        ctx.filter = 'blur(18px)';
        drawCover(ctx, v, -40, -40, W + 80, H + 80);
        ctx.restore();
        const vw = v.videoWidth, vh = v.videoHeight;
        const scale = Math.min(W / vw, H / vh);
        const cw = vw * scale, ch = vh * scale;
        ctx.drawImage(v, (W - cw) / 2, (H - ch) / 2, cw, ch);
      } else if ((layout === 'split' || layout === 'gaming' || layout === 'screen') && seg.rect && seg.rect2) {
        const hh = Math.floor(H / 2);
        if (layout === 'split') {
          drawSourceRegion(ctx, v, seg.rect, 0, 0, W, hh);
          drawSourceRegion(ctx, v, seg.rect2, 0, hh, W, H - hh);
        } else {
          const topFrac = layout === 'gaming' ? 0.40 : 0.68;
          const ht = Math.round(H * topFrac);
          drawSourceRegion(ctx, v, seg.rect, 0, 0, W, ht);
          drawSourceRegion(ctx, v, seg.rect2, 0, ht, W, H - ht);
        }
      } else if (seg.rect) {
        drawSourceRegion(ctx, v, seg.rect, 0, 0, W, H);
      } else {
        drawCover(ctx, v, 0, 0, W, H);
      }
    }
    drawCaptions(ctx, W, H, t);
  }

  // --- caption mirror of captions.py (group_lines) ---
  function cIsCjk(lang) { return ['zh', 'ja', 'ko'].includes((lang || '').slice(0, 2)); }
  function cRtl(lang) { return ['ar', 'he', 'fa', 'ur', 'ps', 'yi'].includes((lang || '').slice(0, 2)); }
  function cWordDisplay(w, upper, lang) {
    let text = String((w.t !== undefined && w.t !== null) ? w.t : (w.w || '')).trim();
    if (upper && !cIsCjk(lang) && !cRtl(lang)) text = text.toUpperCase();
    return text;
  }
  function cGroupLines(words, style, lang, upper) {
    const spec = CAPTION_STYLES[style] || CAPTION_STYLES.bold;
    const up = upper === true ? true : upper === false ? false : spec.upper;
    const lines = [];
    let cur = [];
    const flush = () => { if (cur.length) { lines.push({ words: cur, start: cur[0].s, end: cur[cur.length - 1].e }); cur = []; } };
    for (const w of words) {
      const text = cWordDisplay(w, up, lang);
      if (!text) continue;
      if (cur.length) {
        const prev = cur[cur.length - 1];
        const gap = w.s - prev.e;
        const chars = cur.reduce((a, x) => a + cWordDisplay(x, up, lang).length, 0) + cur.length + text.length;
        const dur = w.e - cur[0].s;
        const prevTxt = cWordDisplay(prev, false, lang).replace(/["')\]]+$/, '');
        const endsSentence = prevTxt && '.!?…。？！'.includes(prevTxt[prevTxt.length - 1]);
        if (cur.length >= spec.max_words || chars > spec.max_chars || dur > spec.max_dur || gap > 0.7 || (endsSentence && cur.length >= 2)) flush();
      }
      cur.push(w);
    }
    flush();
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const natural = line.end + (i === lines.length - 1 ? 0.28 : 0.18);
      if (i + 1 < lines.length) line.end = Math.max(line.end + 0.05, Math.min(natural, lines[i + 1].start));
      else line.end = Math.max(line.end + 0.05, natural);
    }
    return { lines, spec, up };
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function drawCaptions(ctx, W, H, t) {
    if (!ed.plan || ed.spec.style === 'off') return;
    const words = ed.plan.words || [];
    if (!words.length) return;
    const style = ed.spec.style;
    if (!CAPTION_STYLES[style]) return;
    const lang = ed.project.language || '';
    const { lines, spec, up } = cGroupLines(words, style, lang, ed.spec.uppercase);
    const line = lines.find((l) => t >= l.start && t <= l.end);
    if (!line) return;

    const accent = ed.spec.accent || '#FF5A1F';
    const aspect = ed.spec.aspect;
    const baseSize = H * (aspect === '9:16' ? 0.042 : 0.055) * (ed.spec.font_scale || 1.0);
    const marginV = H * (aspect === '9:16' ? 0.22 : aspect === '1:1' ? 0.085 : 0.075);
    const maxW = W * 0.86;

    const texts = line.words.map((w) => cWordDisplay(w, up, lang));
    // fit size like _line_font_size
    const totalChars = Math.max(1, texts.join(' ').length);
    const cjk = cIsCjk(lang);
    const charW = cjk ? (up ? 0.95 : 0.85) : spec.char_w;
    const fit = maxW / (totalChars * charW);
    const size = Math.max(24, Math.round(Math.min(baseSize * spec.size_k, fit)));

    // which word is active
    let activeIdx = -1;
    for (let i = 0; i < line.words.length; i++) {
      const w = line.words[i];
      const evEnd = i + 1 < line.words.length ? line.words[i + 1].s : line.end;
      if (t >= w.s && t < evEnd) { activeIdx = i; break; }
    }
    if (activeIdx < 0) activeIdx = line.words.length - 1;

    const fullText = texts.join(' ');
    const scale = activeIdx >= 0 ? (spec.active_scale || 1.0) : 1.0;
    const fontPx = Math.round(size * (style === 'pop' ? 1 : 1));
    ctx.save();
    ctx.font = `${style === 'clean' ? '700 ' : '900 '}${style === 'karaoke' || style === 'box' ? size : fontPx}px ${spec.font}`;
    ctx.textBaseline = 'alphabetic';
    ctx.lineJoin = 'round';
    const m = ctx.measureText(fullText);
    const totalW = m.width;
    const baseY = H - marginV; // anchor bottom of line at the MarginV baseline area
    const ascent = m.actualBoundingBoxAscent || size * 0.72;
    const descent = m.actualBoundingBoxDescent || size * 0.22;
    const padX = size * 0.22;
    const padY = size * 0.16;
    const boxH = ascent + descent + padY * 2;
    const boxY = baseY - ascent - padY; // top of box
    const boxX = (W - totalW) / 2 - padX;

    // background styles
    if (style === 'box') {
      ctx.fillStyle = 'rgba(0,0,0,0.72)';
      roundRect(ctx, boxX, boxY, totalW + padX * 2, boxH, size * 0.12);
      ctx.fill();
    }
    if (style === 'clean') {
      // soft shadow backing plate for legibility
      ctx.fillStyle = 'rgba(0,0,0,0.32)';
      roundRect(ctx, boxX - size * 0.05, boxY + size * 0.04, totalW + padX * 2 + size * 0.1, boxH - size * 0.08, size * 0.14);
      ctx.fill();
    }

    // draw each word in place; compute positions from prefix widths
    const prefixWidths = [];
    const spaceW = ctx.measureText(' ').width;
    let accW = 0;
    for (let i = 0; i < texts.length; i++) {
      prefixWidths.push(accW);
      accW += ctx.measureText(texts[i]).width + (i + 1 < texts.length ? spaceW : 0);
    }
    const laidOutW = accW;
    const startX = (W - Math.max(totalW, laidOutW)) / 2;

    if (style === 'glow') {
      ctx.save();
      ctx.shadowColor = accent;
      ctx.shadowBlur = size * 0.5;
      ctx.fillStyle = accent;
      ctx.textAlign = 'left';
      ctx.fillText(fullText, startX, baseY);
      ctx.shadowBlur = size * 0.25;
      ctx.fillText(fullText, startX, baseY);
      ctx.restore();
    }

    if (style === 'karaoke') {
      // current word gets filled accent "sweep" progress
      for (let i = 0; i < texts.length; i++) {
        const w = line.words[i];
        const x = startX + prefixWidths[i];
        const isActive = i === activeIdx;
        const isPast = i < activeIdx;
        if (isActive) {
          const evEnd = i + 1 < line.words.length ? line.words[i + 1].s : line.end;
          const frac = clamp((t - w.s) / Math.max(0.05, evEnd - w.s), 0, 1);
          // outlined base
          ctx.lineWidth = Math.max(2, size * 0.12);
          ctx.strokeStyle = '#000';
          ctx.fillStyle = '#fff';
          ctx.textAlign = 'left';
          ctx.strokeText(texts[i], x, baseY);
          ctx.fillText(texts[i], x, baseY);
          // accent progress
          const ww = ctx.measureText(texts[i]).width;
          ctx.save();
          ctx.beginPath();
          ctx.rect(x, boxY - 4, ww * frac, boxH + 8);
          ctx.clip();
          ctx.fillStyle = accent;
          ctx.fillText(texts[i], x, baseY);
          ctx.restore();
        } else {
          ctx.textAlign = 'left';
          ctx.lineWidth = Math.max(2, size * 0.12);
          ctx.strokeStyle = '#000';
          ctx.fillStyle = isPast ? accent : '#fff';
          ctx.strokeText(texts[i], x, baseY);
          ctx.fillText(texts[i], x, baseY);
        }
      }
      ctx.restore();
      return;
    }

    // word-by-word highlight for bold / box / glow / clean / pop
    for (let i = 0; i < texts.length; i++) {
      const w = line.words[i];
      const evEnd = i + 1 < line.words.length ? line.words[i + 1].s : line.end;
      const isActive = t >= w.s && t < evEnd;
      const x = startX + prefixWidths[i];
      const wWidth = ctx.measureText(texts[i]).width;

      ctx.save();
      ctx.textAlign = 'left';
      ctx.fillStyle = '#fff';
      if (style === 'clean') {
        ctx.shadowColor = 'rgba(0,0,0,0.85)';
        ctx.shadowBlur = size * 0.14;
        ctx.shadowOffsetY = size * 0.03;
      } else {
        ctx.lineWidth = Math.max(2, size * (style === 'box' ? 0.16 : style === 'glow' ? 0.10 : 0.14));
        ctx.strokeStyle = style === 'box' ? 'rgba(0,0,0,0.78)' : '#000';
        ctx.miterLimit = 2;
      }
      if (isActive) {
        ctx.fillStyle = accent;
        if (style === 'clean' || style === 'box') ctx.strokeStyle = style === 'box' ? '#000' : 'rgba(0,0,0,0.85)';
      }
      if (style !== 'clean') {
        ctx.strokeText(texts[i], x, baseY);
      }
      // scale active word about its center (approximating \fscx/\fscy)
      if (isActive && scale !== 1.0) {
        const s = style === 'pop' ? 1 + (scale - 1) * clamp((t - w.s) / 0.11, 0, 1) : scale;
        if (s !== 1) {
          ctx.translate(x + wWidth / 2, baseY - size * 0.32);
          ctx.scale(s, s);
          ctx.translate(-(x + wWidth / 2), -(baseY - size * 0.32));
        }
      }
      if (isActive && style === 'glow') {
        ctx.shadowColor = accent;
        ctx.shadowBlur = size * 0.35;
      }
      ctx.fillText(texts[i], x, baseY);
      ctx.restore();
    }
    ctx.restore();
  }

  // ---------------------------------------------------------------------
  // editor controls
  // ---------------------------------------------------------------------
  function updateTransport() {
    const dur = outputDuration();
    const label = `${fmtClock(ed.outTime)} / ${fmtClock(dur)}`;
    $('#time-label').textContent = label;
    $('#seek-dur').textContent = fmtClock(dur);
    $('#seek').max = String(Math.max(0.1, dur));
    if (document.activeElement !== $('#seek')) $('#seek').value = String(clamp(ed.outTime, 0, dur));
  }

  function setEditorTab(name) {
    $$('#ed-tabs .tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
    ['trim', 'captions', 'reframe', 'export'].forEach((n) => {
      $(`#tab-${n}`).classList.toggle('hidden', n !== name);
      $(`#tab-${n}`).classList.toggle('active', n === name);
    });
    if (name === 'export') updateExportSummary();
    if (name === 'captions') renderCaptionEditor();
    if (name === 'reframe') updateReframeInfo();
  }

  function renderStyleGrid() {
    const grid = $('#style-grid');
    grid.innerHTML = '';
    for (const st of STYLE_INFO) {
      const demo = el('span', { class: `style-demo ${st.id}`, text: st.id === 'off' ? 'Off' : 'Aa' });
      const btn = el('button', {
        class: 'style-btn' + (ed.spec.style === st.id ? ' active' : ''),
        type: 'button', dataset: { style: st.id },
        onclick: () => {
          ed.spec.style = st.id;
          $$('#style-grid .style-btn').forEach((b) => b.classList.toggle('active', b.dataset.style === st.id));
          drawPreview();
          schedulePlan(60);
        },
      }, [demo, el('span', { text: st.label })]);
      grid.appendChild(btn);
    }
  }

  function renderAccentSwatches() {
    const wrap = $('#accent-swatches');
    wrap.innerHTML = '';
    for (const color of ACCENTS) {
      const b = el('button', {
        class: 'swatch' + (ed.spec.accent.toLowerCase() === color.toLowerCase() ? ' active' : ''),
        type: 'button', title: color, style: `background:${color}`,
        onclick: () => setAccent(color),
      });
      wrap.appendChild(b);
    }
    $('#accent-custom').value = ed.spec.accent;
  }
  function setAccent(color) {
    ed.spec.accent = color;
    $$('#accent-swatches .swatch').forEach((b) => b.classList.toggle('active', (b.title || '').toLowerCase() === color.toLowerCase()));
    $('#accent-custom').value = color;
    drawPreview();
    renderStyleGridDecor();
    schedulePlan(80);
  }
  function renderStyleGridDecor() {
    // CSS demos use var(--accent) via inline style on each glow/karaoke/pop demo
    $$('#style-grid .style-btn').forEach((btn) => {
      const demo = $('.style-demo', btn);
      if (!demo) return;
      if (btn.dataset.style === 'glow') { demo.style.color = ed.spec.accent; demo.style.textShadow = `0 0 7px ${ed.spec.accent}, 0 0 14px ${ed.spec.accent}`; }
      if (btn.dataset.style === 'karaoke') demo.style.background = `linear-gradient(90deg, ${ed.spec.accent} 50%, rgba(255,255,255,.16) 50%)`;
      if (btn.dataset.style === 'pop') demo.style.background = ed.spec.accent;
    });
  }

  function specWordEditsForDisplay() {
    // word chips show original words in [spec.start, spec.end] window
    const words = ed.words || [];
    const s = ed.spec.start, e = ed.spec.end;
    const out = [];
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      if (w.e <= s + 0.001 || w.s >= e - 0.001) continue;
      out.push({ i, w });
    }
    return out;
  }

  function renderWordStrip() {
    const strip = $('#word-strip');
    strip.innerHTML = '';
    const list = specWordEditsForDisplay();
    if (!list.length) {
      strip.appendChild(el('span', { class: 'note', text: 'No speech words inside this range — widen the trim.' }));
      return;
    }
    const fillers = new Set(['um', 'uh', 'umm', 'uhh', 'uhm', 'erm', 'er', 'ah', 'ahh', 'mm', 'mmm', 'hmm', 'hm', 'mhm', 'eh']);
    list.forEach(({ i, w }) => {
      const clean = String(w.w || '').toLowerCase().replace(/[^\w']/g, '');
      const edited = ed.spec.word_edits && ed.spec.word_edits[String(i)];
      const chip = el('button', {
        class: 'wchip' + (ed.selectedWord === i ? ' selected' : '') + (fillers.has(clean) ? ' filler' : ''),
        type: 'button', title: `${w.s.toFixed(2)}s – ${w.e.toFixed(2)}s`, dataset: { wi: String(i) },
        text: edited !== undefined && edited !== null ? edited : (w.w || ''),
        onclick: () => selectWord(i),
      });
      strip.appendChild(chip);
    });
  }

  function selectWord(i) {
    ed.selectedWord = i;
    $$('#word-strip .wchip').forEach((c) => c.classList.toggle('selected', Number(c.dataset.wi) === i));
    const list = specWordEditsForDisplay();
    const hit = list.find((x) => x.i === i);
    if (!hit) return;
    // preview jumps to that word's source time (find output time roughly by seeking first segment covering it)
    if (ed.plan) {
      const targetSrc = hit.w.s + 0.02;
      const seg = ed.plan.segments.find((s) => targetSrc >= s.src_start && targetSrc < s.src_end);
      if (seg) {
        ed.outTime = seg.out_start + (targetSrc - seg.src_start);
      }
    }
    updateTransport();
    drawPreview();
  }

  function updateTrimLabels() {
    $('#trim-start').textContent = fmtClock(ed.spec.start);
    $('#trim-end').textContent = fmtClock(ed.spec.end);
    $('#trim-len').textContent = fmtClock(Math.max(0, ed.spec.end - ed.spec.start));
    const silInfo = $('#silence-info');
    if (silInfo) silInfo.textContent = ed.plan && ed.plan.cuts && ed.plan.cuts.length ? `(${ed.plan.cuts.length} cuts)` : '';
  }

  function syncSpecControls() {
    $('#opt-silences').checked = !!ed.spec.cut_silences;
    $('#opt-silence-ms').value = String(ed.spec.silence_ms || 550);
    $('#opt-fillers').checked = !!ed.spec.cut_fillers;
    $('#opt-teaser').checked = !!ed.spec.hook_teaser;
    $('#opt-punch').checked = !!ed.spec.punch_in;
    $('#opt-loud').checked = !!ed.spec.loudnorm;
    $('#opt-upper').checked = ed.spec.uppercase === true ? true : (ed.spec.uppercase === false ? false : !!(CAPTION_STYLES[ed.spec.style] || {}).upper);
    $('#opt-upper').disabled = false;
    const fscale = ed.spec.font_scale || 1;
    $('#opt-font-scale').value = String(fscale);
    $('#font-size-val').textContent = `${Math.round(fscale * 100)}%`;
    $('#accent-custom').value = ed.spec.accent;
    renderAccentSwatches();
    $$('#aspect-btns button').forEach((b) => b.classList.toggle('active', b.dataset.aspect === ed.spec.aspect));
    $$('#mode-grid button').forEach((b) => b.classList.toggle('active', b.dataset.mode === ed.spec.reframe));
    $('#opt-crop-offset').value = String(ed.spec.crop_offset || 0);
    renderStyleGrid();
    renderStyleGridDecor();
    renderWordStrip();
  }

  function updateWebcamNote() {
    const note = $('#webcam-note');
    const wc = ed.webcam;
    if (!wc || !wc.corner) { note.classList.add('hidden'); note.innerHTML = ''; return; }
    note.classList.remove('hidden');
    note.innerHTML = `Corner webcam detected (${escHtml(wc.corner)}). Try <button class="link-btn" data-set-mode="gaming">Gaming</button> or <button class="link-btn" data-set-mode="screen">Screen + Cam</button> to keep it visible. <button class="link-btn" data-set-mode="auto">Back to auto</button>`;
    $$('[data-set-mode]', note).forEach((b) => b.addEventListener('click', () => {
      ed.spec.reframe = b.dataset.setMode;
      $$('#mode-grid button').forEach((x) => x.classList.toggle('active', x.dataset.mode === ed.spec.reframe));
      note.classList.add('hidden');
      refreshPlan(true);
    }));
  }

  function updateReframeInfo() {
    const note = $('#reframe-info');
    if (!ed.plan) { note.textContent = ''; return; }
    const segs = ed.plan.segments || [];
    const layouts = {};
    segs.forEach((s) => { layouts[s.layout || 'single'] = (layouts[s.layout || 'single'] || 0) + 1; });
    const bits = Object.entries(layouts).map(([k, v]) => `${k} ×${v}`);
    note.textContent = `Output ${ed.plan.W}×${ed.plan.H} · ${segs.length} cuts · ${segs.length ? '' : 'no segments'}${bits.join(', ')}`;
  }

  function updateExportSummary() {
    const box = $('#export-summary');
    if (!ed.plan) { box.innerHTML = ''; return; }
    const p = ed.plan;
    const rows = [
      ['Output', `${p.W}×${p.H} · ${p.fps || 30} fps · H.264 + AAC`],
      ['Duration', `${fmtClock(p.duration)}${p.hook_teaser ? ' (incl. 3s hook teaser)' : ''}`],
      ['Captions', ed.spec.style === 'off' ? 'Off' : STYLE_INFO.find((s) => s.id === ed.spec.style)?.label || ed.spec.style],
      ['Reframe', `${ed.spec.reframe} · ${ed.spec.aspect}`],
      ['Cuts', `${(p.segments || []).length} segments · ${(p.cuts || []).length} removed`],
      ['Audio', ed.spec.loudnorm ? 'Leveled to -14 LUFS' : 'Original level'],
      ['Watermark', 'None'],
    ];
    box.innerHTML = rows.map(([k, v]) => `<div class="row"><span>${escHtml(k)}</span><span>${escHtml(v)}</span></div>`).join('');
  }

  function renderCaptionEditor() {
    const wrap = $('#caption-editor');
    wrap.innerHTML = '';
    if (!ed.plan) return;
    const words = ed.plan.words || [];
    if (!words.length) { wrap.textContent = 'No caption words in this clip.'; return; }
    const seen = new Set();
    words.forEach((w) => {
      if (w.i === undefined || seen.has(w.i)) return;
      seen.add(w.i);
      const input = el('input', {
        type: 'text', value: w.t !== undefined && w.t !== null ? w.t : w.w, 'aria-label': 'Caption word',
        oninput: (e) => {
          const val = e.target.value;
          if (val === w.w) delete ed.spec.word_edits[String(w.i)];
          else ed.spec.word_edits[String(w.i)] = val;
          schedulePlan(260);
        },
        onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); e.target.blur(); schedulePlan(0); } },
      });
      input.addEventListener('blur', () => schedulePlan(0));
      wrap.appendChild(input);
    });
  }

  function schedulePlan(delay) {
    clearTimeout(ed.planTimer);
    ed.planTimer = setTimeout(() => refreshPlan(false), delay || 0);
  }

  async function refreshPlan(jumpToClip) {
    if (!ed.project || !ed.spec) return;
    const seq = ++ed.planSeq;
    const wasPlaying = ed.playing;
    if (wasPlaying) stopEditorPlayback();
    try {
      const payload = { spec: { ...ed.spec, word_edits: ed.spec.word_edits || {} }, title: ed.clip.title || '' };
      const res = await api(`/api/projects/${ed.project.id}/plan`, { method: 'POST', body: payload });
      if (seq !== ed.planSeq) return;
      const prevDur = ed.plan ? ed.plan.duration : null;
      ed.plan = res.plan;
      ed.webcam = res.webcam || ed.webcam;
      ed.captionText = res.caption_text || '';
      updateTransport();
      updateTrimLabels();
      updateReframeInfo();
      updateExportSummary();
      if (jumpToClip) {
        ed.outTime = 0;
        seekOutput(0);
        renderCaptionEditor();
      } else if (prevDur !== null && ed.plan.duration < ed.outTime) {
        ed.outTime = Math.max(0, ed.plan.duration - 0.05);
        seekOutput(ed.outTime);
      }
      drawPreview();
    } catch (err) {
      if (seq !== ed.planSeq) return;
      toast(err.message, true);
    }
  }

  function setupEditorControls() {
    stopEditorPlayback();
    exportPolling += 1;
    if (ed.audioCtx) {
      try { ed.audioCtx.close(); } catch (_) { /* ignore */ }
    }
    ed.audioCtx = null;
    ed.sourceNode = null;
    ed.playing = false;
    ed.outTime = 0;
    ed.selectedWord = null;
    ed.captionText = '';
    $('#time-label').textContent = '0:00 / 0:00';
    $('#seek-dur').textContent = '0:00';
    $('#seek').value = '0';
    $('#play-overlay').classList.remove('hidden');
    $('#btn-play').textContent = '▶';
    const cap = $('#caption-editor');
    if (cap) cap.innerHTML = '';
    $('#export-progress').classList.add('hidden');
    $('#export-result').classList.add('hidden');
    $('#export-result').innerHTML = '';
    $('#export-bar').style.width = '0%';
    $('#export-msg').textContent = '';
  }

  function initEditorStatic() {
    $('#ed-back').addEventListener('click', () => {
      if (ed.project) goHash(`#/project/${ed.project.id}`);
      else goHash('#/');
    });
    $('#ed-title').addEventListener('input', (e) => { if (ed.clip) ed.clip.title = e.target.value; });
    $('#ed-title').addEventListener('blur', () => { if (!ed.clip) return; const title = $('#ed-title').value.trim(); if (title) ed.clip.title = title; });
    $$('#ed-tabs .tab').forEach((b) => b.addEventListener('click', () => setEditorTab(b.dataset.tab)));

    $('#play-overlay').addEventListener('click', () => startPlayback());
    $('#btn-play').addEventListener('click', () => {
      if (ed.playing) stopEditorPlayback(); else startPlayback();
    });
    $('#seek').addEventListener('input', (e) => {
      const wasPlaying = ed.playing;
      if (wasPlaying) stopEditorPlayback();
      seekOutput(Number(e.target.value));
      drawPreview();
    });

    // trim tab
    $('#btn-start-here').addEventListener('click', () => {
      if (ed.selectedWord === null) { toast('Click a word in the strip first'); return; }
      const w = ed.words[ed.selectedWord];
      ed.spec.start = Math.max(0, w.s - 0.12);
      if (ed.spec.start >= ed.spec.end - 0.5) { toast('Start must be before end', true); return; }
      syncSpecControls(); updateTrimLabels(); refreshPlan(true);
    });
    $('#btn-end-here').addEventListener('click', () => {
      if (ed.selectedWord === null) { toast('Click a word in the strip first'); return; }
      const w = ed.words[ed.selectedWord];
      ed.spec.end = Math.min(ed.project.duration || w.e + 0.12, w.e + 0.18);
      if (ed.spec.end <= ed.spec.start + 0.5) { toast('End must be after start', true); return; }
      syncSpecControls(); updateTrimLabels(); refreshPlan(true);
    });
    $('#btn-reset-cut').addEventListener('click', () => {
      ed.spec.start = ed.clip.start;
      ed.spec.end = ed.clip.end;
      syncSpecControls(); updateTrimLabels(); refreshPlan(true);
    });
    const toggles = [
      ['#opt-silences', 'cut_silences'], ['#opt-fillers', 'cut_fillers'],
      ['#opt-teaser', 'hook_teaser'], ['#opt-punch', 'punch_in'], ['#opt-loud', 'loudnorm'],
    ];
    for (const [sel, key] of toggles) {
      $(sel).addEventListener('change', (e) => {
        ed.spec[key] = e.target.checked;
        refreshPlan(key === 'hook_teaser');
      });
    }
    $('#opt-silence-ms').addEventListener('change', (e) => {
      ed.spec.silence_ms = Number(e.target.value);
      if (ed.spec.cut_silences) refreshPlan(false);
    });

    // captions tab
    $('#opt-font-scale').addEventListener('input', (e) => {
      ed.spec.font_scale = Number(e.target.value);
      $('#font-size-val').textContent = `${Math.round(ed.spec.font_scale * 100)}%`;
      drawPreview();
      schedulePlan(140);
    });
    $('#opt-upper').addEventListener('change', (e) => {
      ed.spec.uppercase = e.target.checked;
      drawPreview();
      schedulePlan(120);
    });
    $('#accent-custom').addEventListener('input', (e) => setAccent(e.target.value));
    $('#btn-caption-srt').addEventListener('click', downloadSrt);
    $('#btn-dl-srt').addEventListener('click', downloadSrt);

    // reframe tab
    $$('#aspect-btns button').forEach((b) => b.addEventListener('click', () => {
      ed.spec.aspect = b.dataset.aspect;
      $$('#aspect-btns button').forEach((x) => x.classList.toggle('active', x === b));
      setupCanvasSize();
      refreshPlan(false);
      drawPreview();
    }));
    $$('#mode-grid button').forEach((b) => b.addEventListener('click', () => {
      ed.spec.reframe = b.dataset.mode;
      $$('#mode-grid button').forEach((x) => x.classList.toggle('active', x === b));
      refreshPlan(false);
    }));
    $('#opt-crop-offset').addEventListener('input', (e) => {
      ed.spec.crop_offset = Number(e.target.value);
      schedulePlan(90);
    });
    $('#btn-reset-offset').addEventListener('click', () => {
      ed.spec.crop_offset = 0;
      $('#opt-crop-offset').value = '0';
      refreshPlan(false);
    });

    // drag preview sideways to nudge crop offset
    let drag = null;
    const shell = $('#preview-shell');
    shell.addEventListener('pointerdown', (e) => {
      if (!ed.plan) return;
      drag = { x: e.clientX, offset: ed.spec.crop_offset || 0 };
      shell.setPointerCapture(e.pointerId);
    });
    shell.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x;
      const rectW = shell.clientWidth || 400;
      ed.spec.crop_offset = clamp(drag.offset + dx / rectW * 1.6, -0.45, 0.45);
      $('#opt-crop-offset').value = ed.spec.crop_offset.toFixed(2);
      schedulePlan(110);
    });
    const endDrag = () => { drag = null; };
    shell.addEventListener('pointerup', endDrag);
    shell.addEventListener('pointercancel', endDrag);
    shell.addEventListener('click', (e) => {
      if (e.target.closest('.play-overlay')) return;
      if (e.detail > 0 && Math.abs(ed.spec.crop_offset || 0) < 0.01 && !ed.playing) { /* ignore clicks near center */ }
    });

    // export tab
    $('#btn-export').addEventListener('click', runExport);
    $('#ed-quick-export').addEventListener('click', () => { setEditorTab('export'); runExport(); });
    $('#btn-dl-xml').addEventListener('click', downloadXml);
    $('#btn-dl-caption').addEventListener('click', downloadCaption);

    // keyboard: space toggles playback when not typing
    document.addEventListener('keydown', (e) => {
      if ($('#view-editor').classList.contains('hidden')) return;
      const tag = (document.activeElement && document.activeElement.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      if (e.code === 'Space') { e.preventDefault(); if (ed.playing) stopEditorPlayback(); else startPlayback(); }
    });
  }

  async function downloadSrt() {
    if (!ed.project || !ed.spec) return;
    try {
      const res = await fetch(`/api/projects/${ed.project.id}/srt`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ spec: ed.spec }),
      });
      if (!res.ok) throw new Error('Could not build SRT');
      const blob = await res.blob();
      triggerDownload(blob, `${safeName(ed.clip.title || 'clip')}.srt`);
    } catch (err) { toast(err.message, true); }
  }
  function safeName(s) { return String(s || 'clip').replace(/[^\w\- ]+/g, '').trim().slice(0, 60) || 'clip'; }
  function triggerDownload(blobOrUrl, filename) {
    const url = typeof blobOrUrl === 'string' ? blobOrUrl : URL.createObjectURL(blobOrUrl);
    const a = el('a', { href: url, download: filename });
    document.body.appendChild(a);
    a.click();
    a.remove();
    if (typeof blobOrUrl !== 'string') setTimeout(() => URL.revokeObjectURL(url), 4000);
  }

  async function downloadXml() {
    if (!ed.exportId) { toast('Export the MP4 first — XML is generated with the export'); return; }
    triggerDownload(`/api/exports/${ed.exportId}/xml`, `${safeName(ed.clip.title || 'clip')}.xml`);
  }
  async function downloadCaption() {
    if (!ed.exportId) {
      if (!ed.captionText) { toast('Nothing to copy yet'); return; }
      try { await navigator.clipboard.writeText(ed.captionText); toast('Post caption copied'); } catch (_) { toast(ed.captionText); }
      return;
    }
    triggerDownload(`/api/exports/${ed.exportId}/caption`, `${safeName(ed.clip.title || 'clip')}-caption.txt`);
  }

  let exportPolling = 0;
  async function runExport() {
    if (!ed.project || !ed.spec) return;
    const btn = $('#btn-export');
    const prog = $('#export-progress');
    const bar = $('#export-bar');
    const msg = $('#export-msg');
    const resultBox = $('#export-result');
    stopEditorPlayback();
    btn.disabled = true;
    btn.textContent = 'Rendering…';
    prog.classList.remove('hidden');
    resultBox.classList.add('hidden');
    bar.style.width = '0%';
    msg.textContent = 'Starting render…';
    const myToken = ++exportPolling;
    try {
      const payload = { spec: { ...ed.spec, word_edits: ed.spec.word_edits || {} }, title: ed.clip.title || 'Clip' };
      const res = await api(`/api/projects/${ed.project.id}/export`, { method: 'POST', body: payload });
      for (;;) {
        await sleep(650);
        if (myToken !== exportPolling) return;
        const job = await api(`/api/jobs/${res.job_id}`);
        const pct = Math.round((job.progress || 0) * 100);
        bar.style.width = `${pct}%`;
        msg.textContent = job.message || 'Rendering…';
        if (job.state === 'done') {
          ed.exportId = job.result.export_id;
          ed.exportUrl = job.result.download_url;
          showExportResult(job.result);
          toast('Export ready');
          break;
        }
        if (job.state === 'error') {
          throw new Error(job.error || job.message || 'Export failed');
        }
      }
    } catch (err) {
      prog.classList.add('hidden');
      toast(err.message, true);
      resultBox.classList.remove('hidden');
      resultBox.innerHTML = `<h4 style="color:var(--err)">Export failed</h4><pre>${escHtml(err.message)}</pre>`;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Export MP4';
    }
  }

  function showExportResult(r) {
    const box = $('#export-result');
    const title = safeName(ed.clip.title || 'clip');
    const size = r.info && r.info.size_bytes ? fmtBytes(r.info.size_bytes) : (r.size_bytes ? fmtBytes(r.size_bytes) : '');
    box.innerHTML = '';
    box.appendChild(el('h4', { text: `Ready — ${r.W}×${r.H}, ${fmtClock(r.duration)}${size ? ', ' + size : ''}` }));
    if (r.download_url) {
      const vid = el('video', { controls: true, playsinline: true, preload: 'metadata', src: r.download_url });
      box.appendChild(vid);
    }
    const row = el('div', { class: 'dl-row' }, [
      el('a', { class: 'primary', href: r.download_url, download: `${title}.mp4`, text: 'Download MP4' }),
      el('a', { href: r.srt_url, download: `${title}.srt`, text: 'Subtitles .srt' }),
      el('a', { href: r.xml_url, download: `${title}.xml`, text: 'Timeline .xml' }),
      el('a', { href: r.caption_url, download: `${title}-caption.txt`, text: 'Post caption' }),
    ]);
    box.appendChild(row);
    if (r.caption_text) {
      box.appendChild(el('pre', { text: r.caption_text }));
    }
    $('#export-progress').classList.add('hidden');
    box.classList.remove('hidden');
  }

  // ---------------------------------------------------------------------
  // settings dialog + boot
  // ---------------------------------------------------------------------
  function initSettings() {
    const dialog = $('#settings-dialog');
    $('#btn-settings').addEventListener('click', async () => {
      if (!state.settings) await loadSettings();
      fillSettingsForm();
      dialog.showModal();
    });
    $('#set-provider').addEventListener('change', updateProviderFields);
    $('#btn-save-settings').addEventListener('click', saveSettings);
    $('#settings-form').addEventListener('submit', (e) => {
      if (e.submitter && e.submitter.id === 'btn-save-settings') { e.preventDefault(); saveSettings(); return; }
      // cancel button closes via method=dialog
    });
    dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
    $('#set-model').addEventListener('change', () => { /* persisted on save */ });
  }

  async function boot() {
    initHome();
    initResults();
    initEditorStatic();
    initSettings();
    await Promise.all([loadSettings(), loadInfo()]);
    await route();
    if (location.hash.startsWith('#how') || location.hash.startsWith('#features')) {
      const target = $(location.hash);
      if (target) setTimeout(() => target.scrollIntoView(), 60);
    }
  }

  boot().catch((err) => {
    console.error(err);
    toast(`Startup error: ${err.message}`, true);
  });
})();
