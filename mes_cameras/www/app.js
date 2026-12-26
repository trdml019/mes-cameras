import {VideoRTC} from './video-rtc.js';

const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.filter(k => k != null));
  return n;
};
const BRANDS = {tapo: 'Tapo', ring: 'Ring', v380: 'V380 Pro', '360eyes': '360Eyes Pro', blurams: 'blurams', ubox: 'UBox', other: 'Autre', ha: 'Home Assistant'};
const PLAY = '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>';

class CamVideo extends VideoRTC {
  constructor() {
    super();
    this.mode = 'mse,mjpeg';
    this.DISCONNECT_TIMEOUT = 300;
    this.visibilityThreshold = 0.05; // rien ne joue hors de l'écran
  }
  oninit() {
    super.oninit();
    this.video.controls = false;
    this.video.muted = true;
    this.video.addEventListener('playing', () => this.report('playing'));
    this.video.addEventListener('loadeddata', () => this.report('playing')); // images MJPEG
  }
  onopen() {
    const modes = super.onopen();
    this.onmessage.etat = m => { if (m.type === 'error') this.report('error'); };
    return modes;
  }
  onclose() {
    this.report('retry');
    return super.onclose();
  }
  onmjpeg() {
    super.onmjpeg();
    const show = this.ondata; // une image reçue = la caméra répond
    this.ondata = data => { show(data); this.report('playing'); };
  }
  report(state) { this.dispatchEvent(new CustomEvent('etat', {detail: state})); }
  stop() { this.remove(); }
}
customElements.define('cam-video', CamVideo);

async function api(path, method = 'GET', body) {
  let r, d;
  try {
    r = await fetch('api/' + path, {method, cache: 'no-store', ...(body && {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})});
    d = await r.json();
  } catch { throw new Error('Connexion au module perdue. Réessayez.'); }
  if (!r.ok) throw new Error(d.error || 'Une erreur est survenue.');
  return d;
}
const memo = {
  get(k) { try { return localStorage.getItem('mc_' + k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem('mc_' + k, v); } catch { /* sans gravité */ } },
};
let toastTimer;
function toast(t) {
  $('toast').textContent = t; $('toast').classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').classList.remove('on'), 3500);
}

// ------------------------------------------------------------------ mosaïque
let cams = [], showHidden = false, current = null, loaded = false;
const tiles = new Map();
const visible = () => cams.filter(c => showHidden || !c.hidden);

function player(cam, light, box, stateBox) {
  const v = document.createElement('cam-video');
  const slow = cam.brand === 'ubox' || cam.brand === 'ring';
  stateBox.textContent = slow ? 'Réveil de la caméra…' : 'Connexion…';
  v.addEventListener('etat', e => {
    if (e.detail === 'playing') return box.classList.add('playing');
    box.classList.remove('playing');
    stateBox.textContent = e.detail === 'error' ? 'Pas d’image. Nouvel essai…' : 'Reconnexion…';
  });
  if (cam.still) v.mode = 'mjpeg'; // une photo par seconde
  const u = new URL('ws', location.href);
  u.searchParams.set('src', cam.id);
  if (light) u.searchParams.set('light', '1');
  v.src = u;
  return v;
}

function makeTile(cam) {
  const state = el('div', {className: 'state'});
  const hit = el('button', {className: 'hit', onclick: () => openViewer(cam.id)});
  const box = el('div', {className: 'cam'}, state, el('div', {className: 'label'}, el('span'), el('small')), hit);
  return {box, state, hit, video: null};
}

function render() {
  const list = visible();
  const keep = new Set(list.map(c => c.id));
  for (const [id, t] of tiles) if (!keep.has(id)) { t.box.remove(); tiles.delete(id); }
  $('grid').querySelector('.empty')?.remove();
  list.forEach((cam, i) => {
    let t = tiles.get(cam.id);
    if (!t) tiles.set(cam.id, t = makeTile(cam));
    t.box.querySelector('.label span').textContent = cam.name;
    t.box.querySelector('.label small').textContent = BRANDS[cam.brand] || '';
    t.hit.setAttribute('aria-label', 'Voir ' + cam.name + ' en grand');
    const play = cam.auto && cam.online && !current;
    if (play && !t.video) { t.video = player(cam, true, t.box, t.state); t.box.prepend(t.video); }
    if (!play) {
      if (t.video) { t.video.stop(); t.video = null; t.box.classList.remove('playing'); }
      if (!cam.online) t.state.textContent = 'Hors ligne';
      else t.state.innerHTML = PLAY + '<span>Toucher pour voir</span>';
    }
    if ($('grid').children[i] !== t.box) $('grid').insertBefore(t.box, $('grid').children[i] || null);
  });
  if (loaded && !list.length) {
    $('grid').append(el('div', {className: 'empty'}, el('h2', {textContent: 'Aucune caméra pour l’instant'}),
      el('p', {textContent: 'Ajoutez-les une marque à la fois. Celles qui sont déjà dans Home Assistant apparaissent ici toutes seules.'}),
      el('button', {className: 'primary', textContent: 'Ajouter une caméra', onclick: chooseBrand})));
  }
  $('count').textContent = list.length ? list.length + (matchMedia('(min-width:420px)').matches ? (list.length > 1 ? ' caméras' : ' caméra') : '') : '';
  const h = cams.filter(c => c.hidden).length;
  $('hiddenline').hidden = !h;
  $('showhidden').textContent = showHidden ? 'Cacher les caméras masquées' : `Afficher ${h} caméra${h > 1 ? 's' : ''} masquée${h > 1 ? 's' : ''}`;
}

async function refresh() {
  try { cams = (await api('cams')).cams; loaded = true; render(); } catch (e) { if (!loaded) toast(e.message); }
}

// ------------------------------------------------------------------ plein écran
function openViewer(id) {
  const cam = cams.find(c => c.id === id);
  if (!cam) return closeViewer();
  if (!current) history.pushState({v: 1}, '');
  current = id;
  $('viewer').hidden = false;
  $('vname').textContent = cam.name;
  const state = el('div', {className: 'state'});
  const stage = $('vstage');
  stage.className = '';
  stage.replaceChildren(state);
  stage.prepend(player(cam, false, stage, state));
  sound(false);
  const many = visible().length > 1;
  $('vprev').disabled = $('vnext').disabled = !many;
  document.body.style.overflow = 'hidden';
  render();
  $('vclose').focus();
}
function closeViewer() {
  if (!current) return;
  const back = tiles.get(current);
  current = null;
  $('viewer').hidden = true; $('vstage').replaceChildren();
  document.body.style.overflow = '';
  render();
  back?.hit.focus();
}
function step(d) {
  const l = visible(), i = l.findIndex(c => c.id === current);
  openViewer(l[(i + d + l.length) % l.length].id);
}
function sound(on) {
  const v = $('vstage').querySelector('video');
  if (v) v.muted = !on;
  $('vsound').textContent = on ? 'Couper le son' : 'Activer le son';
}
$('vclose').onclick = () => history.back();
addEventListener('popstate', closeViewer);
$('vprev').onclick = () => step(-1);
$('vnext').onclick = () => step(1);
$('vsound').onclick = () => { const v = $('vstage').querySelector('video'); if (v) sound(v.muted); };
$('vshot').onclick = () => {
  const v = $('vstage').querySelector('video');
  if (!v || (!v.videoWidth && !v.poster)) return toast('Attendez que l’image apparaisse.');
  const name = `${$('vname').textContent.replace(/[^\p{L}\p{N}_-]+/gu, '_')}_${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.jpg`;
  const save = href => { el('a', {href, download: name}).click(); toast('Photo enregistrée dans Téléchargements.'); };
  if (!v.videoWidth) return save(v.poster);
  const c = el('canvas', {width: v.videoWidth, height: v.videoHeight});
  c.getContext('2d').drawImage(v, 0, 0);
  save(c.toDataURL('image/jpeg', .92));
};
$('vopt').onclick = () => settings(cams.find(c => c.id === current));
addEventListener('keydown', e => {
  if (!current || $('sheet').open) return;
  if (e.key === 'Escape') history.back();
  if (e.key === 'ArrowLeft') step(-1);
  if (e.key === 'ArrowRight') step(1);
});

// ------------------------------------------------------------------ panneaux
function sheet(...kids) {
  $('sheetbody').replaceChildren(...kids);
  if (!$('sheet').open) $('sheet').showModal();
  $('sheet').scrollTop = 0;
}
$('sheet').addEventListener('click', e => { if (e.target === $('sheet')) $('sheet').close(); });
const field = (label, name, props = {}) => el('label', {}, label, el('input', {name, autocomplete: 'off', autocapitalize: 'none', spellcheck: false, ...props}));
const check = (label, name, checked) => el('label', {className: 'check'}, el('input', {type: 'checkbox', name, checked}), label);
const html = s => { const t = document.createElement('template'); t.innerHTML = s; return t.content; };

function form(kids, action, busyText, submit) {
  const err = el('p', {className: 'err', hidden: true, role: 'alert'});
  const go = el('button', {className: 'primary', textContent: action});
  const cancel = el('button', {type: 'button', textContent: 'Annuler', onclick: () => $('sheet').close()});
  const f = el('form', {}, ...kids, err, el('div', {className: 'row'}, cancel, go));
  f.onsubmit = async e => {
    e.preventDefault();
    const d = Object.fromEntries([...f.elements].filter(i => i.name).map(i => [i.name, i.type === 'checkbox' ? i.checked : i.value]));
    err.hidden = true; go.disabled = true; go.textContent = busyText;
    try { await submit(d, f); } catch (x) { err.textContent = x.message; err.hidden = false; err.scrollIntoView({block: 'nearest'}); }
    go.disabled = false; go.textContent = action;
  };
  return f;
}

function chooseBrand() {
  const b = (t, s, fn) => el('button', {type: 'button', onclick: fn}, el('b', {textContent: t}), el('small', {textContent: s}));
  sheet(el('h2', {textContent: 'Quelle marque ?'}), el('div', {className: 'brands'},
    b('Tapo', 'Adresse IP et compte caméra', () => addIP('tapo')),
    b('Ring', 'Votre compte Ring, toutes les caméras d’un coup', addRing),
    b('V380 Pro', 'Adresse IP, après activation d’ONVIF', () => addIP('v380')),
    b('360Eyes Pro', 'Adresse IP, après activation d’ONVIF', () => addIP('360eyes')),
    b('blurams', 'Par Home Assistant', () => viaHA('blurams')),
    b('UBox', 'Par Home Assistant', () => viaHA('ubox')),
    b('Autre caméra', 'Adresse RTSP, HTTP ou ONVIF', addOther)),
    el('button', {textContent: 'Fermer', onclick: () => $('sheet').close()}));
}

const HELP = {
  tapo: `<ol><li>Dans l’appli Tapo, ouvrez la caméra, puis Réglages, Réglages avancés, <b>Compte caméra</b>. Créez un nom et un mot de passe : ce sont eux qu’il faut entrer ici, pas ceux de votre compte Tapo.</li><li>L’adresse IP est dans Réglages, Infos sur l’appareil.</li><li>Les Tapo à batterie n’offrent pas cette connexion.</li></ol>`,
  v380: `<ol><li>Dans V380 Pro, ouvrez les réglages avancés de la caméra et activez <b>ONVIF</b> si l’option existe. Notez le mot de passe demandé.</li><li>Pas d’option ? Sur une carte microSD, créez à la racine un fichier <b>ceshi.ini</b> avec ce texte, insérez-la et redémarrez la caméra :<pre>[CONST_PARAM]
rtsp = 1</pre>Sans effet ? Remplacez la deuxième ligne par <b>rtsp_enable = 1</b>.</li><li>Certains modèles restent fermés malgré tout. Laissez le mot de passe vide si vous n’en avez pas créé.</li></ol>`,
  '360eyes': `<ol><li>Dans 360Eyes Pro, ouvrez les réglages de la caméra et activez <b>ONVIF</b>.</li><li>Entrez le nom et le mot de passe affichés à cet endroit. Souvent : admin et 123456.</li><li>Si l’option ONVIF n’apparaît pas, ce modèle ne s’ouvre probablement qu’avec son appli.</li></ol>`,
};

function addIP(brand) {
  const ip = field('Adresse IP', 'ip', {required: true, inputMode: 'decimal', placeholder: '192.168.1.50'});
  const found = el('div', {className: 'found'});
  const search = el('button', {type: 'button', className: 'link', textContent: 'Chercher les caméras sur mon réseau'});
  search.onclick = async () => {
    search.disabled = true; search.textContent = 'Recherche…';
    try {
      const l = await api('discover');
      found.replaceChildren(...(l.length ? l.map(x => el('button', {type: 'button', textContent: x.ip + (x.info ? '  ' + x.info : ''), onclick: () => { ip.querySelector('input').value = x.ip; }}))
        : [el('p', {textContent: 'Aucune trouvée. L’adresse IP est aussi dans l’appli de la caméra ou dans votre routeur.'})]));
    } catch (e) { found.textContent = e.message; }
    search.disabled = false; search.textContent = 'Chercher encore';
  };
  sheet(el('h2', {textContent: 'Ajouter une ' + BRANDS[brand]}),
    form([el('details', {open: true}, el('summary', {textContent: 'À faire d’abord dans l’appli'}), html(HELP[brand])),
      field('Nom de la caméra', 'name', {required: true, placeholder: 'Garage', maxLength: 60, autocapitalize: 'sentences'}), ip, search, found,
      field('Nom d’utilisateur', 'user', {value: brand === 'tapo' ? '' : 'admin'}), field('Mot de passe', 'password', {type: 'password', autocomplete: 'new-password'})],
    'Ajouter', 'Recherche de la vidéo…', async d => {
      await api('cams', 'POST', {...d, brand});
      $('sheet').close(); toast('Caméra ajoutée.'); await refresh();
    }));
}

function addRing() {
  const code = field('Code reçu par texto ou courriel', 'code', {inputMode: 'numeric', autocomplete: 'one-time-code'});
  code.hidden = true;
  sheet(el('h2', {textContent: 'Connecter Ring'}),
    form([el('p', {textContent: 'Ring vous enverra un code. Votre mot de passe sert une seule fois et n’est pas conservé ; seule l’autorisation d’accès l’est, sur votre Raspberry Pi.'}),
      field('Courriel', 'email', {type: 'email', required: true}), field('Mot de passe', 'password', {type: 'password', required: true, autocomplete: 'off'}), code],
    'Continuer', 'Connexion à Ring…', async d => {
      const r = await api('ring', 'POST', d);
      if (r.needs_code) {
        const again = !code.hidden;
        code.hidden = false; code.querySelector('input').focus();
        if (again) throw new Error('Code refusé. Vérifiez-le ou attendez-en un nouveau.');
        return;
      }
      $('sheet').close(); toast(r.added ? `${r.added} caméra${r.added > 1 ? 's' : ''} Ring ajoutée${r.added > 1 ? 's' : ''}.` : 'Aucune nouvelle caméra Ring.'); await refresh();
    }));
}

function addOther() {
  sheet(el('h2', {textContent: 'Autre caméra'}), form([field('Nom de la caméra', 'name', {required: true, maxLength: 60, autocapitalize: 'sentences'}),
    field('Adresse du flux', 'url', {required: true, placeholder: 'rtsp://nom:motdepasse@192.168.1.50:554/…'})],
  'Ajouter', 'Vérification…', async d => {
    await api('cams', 'POST', {...d, brand: 'other'});
    $('sheet').close(); toast('Caméra ajoutée.'); await refresh();
  }));
}

function viaHA(brand) {
  const steps = brand === 'ubox'
    ? `<p>UBox n’ouvre pas ses caméras. On passe par <b>UBox Relay</b>, une intégration non officielle.</p><ol><li>Il faut HACS et Home Assistant 2026.10 ou plus récent.</li><li><a target="_blank" rel="noopener" href="https://my.home-assistant.io/redirect/hacs_repository/?owner=plangenh&repository=ubox-relay-bridge&category=integration">Ajouter UBox Relay dans HACS</a>, puis redémarrez Home Assistant.</li><li><a target="_blank" rel="noopener" href="https://my.home-assistant.io/redirect/config_flow_start/?domain=ubox_relay">Configurer UBox Relay</a> avec votre compte UBox. Répétez pour chaque caméra.</li></ol>`
    : `<p>blurams n’ouvre pas ses caméras. On passe par <b>Ease Life Camera</b>, une intégration non officielle pour les caméras Ease Life, blurams et Closeli.</p><ol><li>Il faut HACS et Home Assistant 2026.</li><li><a target="_blank" rel="noopener" href="https://my.home-assistant.io/redirect/hacs_repository/?owner=asmsaifs&repository=ease_life&category=integration">Ajouter Ease Life Camera dans HACS</a>, puis redémarrez Home Assistant.</li><li><a target="_blank" rel="noopener" href="https://my.home-assistant.io/redirect/config_flow_start/?domain=ease_life">Configurer Ease Life</a> avec votre compte. Si votre compte blurams est refusé, votre modèle n’est pas pris en charge.</li></ol>`;
  sheet(el('h2', {textContent: BRANDS[brand]}), html(steps), el('p', {textContent: 'Ensuite, les caméras apparaissent ici toutes seules en moins d’une minute.'}),
    el('div', {className: 'row'}, el('button', {textContent: 'Retour', onclick: chooseBrand}), el('button', {className: 'primary', textContent: 'Compris', onclick: () => $('sheet').close()})));
}

function settings(cam) {
  if (!cam) return;
  const slow = cam.brand === 'ring' || cam.brand === 'ubox';
  const f = form([field('Nom', 'name', {value: cam.name, required: true, maxLength: 60, autocapitalize: 'sentences'}),
    check('Jouer automatiquement dans la mosaïque', 'auto', cam.auto),
    slow ? el('p', {textContent: 'Laissez décoché si la caméra est à batterie : la vidéo en continu la vide rapidement.'}) : null,
    check('Masquer cette caméra', 'hidden', cam.hidden)],
  'Enregistrer', 'Enregistrement…', async d => {
    await api('cams/' + encodeURIComponent(cam.id), 'POST', d);
    $('sheet').close(); $('vname').textContent = d.name; await refresh();
  });
  if (!cam.ha) {
    let sure = false;
    const del = el('button', {type: 'button', className: 'danger', textContent: 'Retirer la caméra'});
    del.onclick = async () => {
      if (!sure) { sure = true; del.textContent = 'Toucher encore pour retirer'; return; }
      try { await api('cams/' + encodeURIComponent(cam.id), 'DELETE'); $('sheet').close(); history.back(); await refresh(); } catch (e) { toast(e.message); }
    };
    f.append(el('div', {className: 'row'}, del));
  }
  sheet(el('h2', {textContent: 'Réglages'}), f);
}

// ------------------------------------------------------------------ départ
$('add').onclick = chooseBrand;
$('showhidden').onclick = () => { showHidden = !showHidden; render(); };
const setSize = s => { $('grid').classList.toggle('small', s); memo.set('small', s ? '1' : ''); };
setSize(memo.get('small') === '1');
$('layout').onclick = () => setSize(!$('grid').classList.contains('small'));
refresh();
setInterval(() => { if (!document.hidden && !$('sheet').open) refresh(); }, 15000);
