const integratedGuild = location.pathname.startsWith('/association/');
let guildCsrf;
async function guildRequest(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  if (integratedGuild && body !== undefined) {
    if (!guildCsrf) guildCsrf = (await (await fetch('/api/csrf')).json()).csrf_token;
    options.headers['X-CSRF-Token'] = guildCsrf;
  }
  let endpoint = 'api/' + path;
  if (integratedGuild && path === 'login') {
    endpoint = '/login';
    options.body = JSON.stringify({ username: body.name, password: body.password, next: body.next });
  }
  const response = await fetch(endpoint, options);
  if (integratedGuild) guildCsrf = response.headers.get('X-CSRF-Token') || guildCsrf;
  const result = await response.json();
  if (!response.ok) {
    const problem = new Error(result.error || '请求失败');
    problem.status = response.status;
    throw problem;
  }
  return result;
}
const theme = new Audio('assets/kamuras-song-of-purification.mp3');
theme.id = 'theme';
theme.loop = true;
theme.preload = 'none';
theme.volume = 0.45;
document.head.append(theme);
let soundEnabled = true;
try { soundEnabled = sessionStorage.getItem('xtyf.tavern.demo.music') !== 'off'; } catch {}

function updateMusicButton() {
  const button = document.querySelector('#music');
  if (!button) return;
  button.setAttribute('aria-pressed', String(soundEnabled));
  button.title = soundEnabled ? '关闭所有声音' : '开启所有声音';
}
function startGuildMusic() {
  if (soundEnabled && theme.paused) theme.play().catch(updateMusicButton);
}
// Each cue is a short mono sample cached after the first user gesture.
const cueLengths = {click:.08, board:.19, open:.34, fold:.45, ink:.52, seal:.17, receipt:.22, coins:.28};
const cueBuffers = new Map();
const activeCues = new Set();
let soundContext;
function unlockSound() {
  if (!soundEnabled) return;
  try {
    soundContext ??= new AudioContext();
    if (soundContext.state === 'suspended') soundContext.resume().catch(() => {});
  } catch { /* The interface also works without Web Audio. */ }
}

function cueBuffer(kind) {
  if (cueBuffers.has(kind)) return cueBuffers.get(kind);
  const rate = soundContext.sampleRate;
  const duration = cueLengths[kind];
  const buffer = soundContext.createBuffer(1, Math.ceil(rate * duration), rate);
  const samples = buffer.getChannelData(0);
  const woodPitch = {click:540, board:175, seal:93}[kind];
  let previousNoise = 0;
  for (let i = 0; i < samples.length; i++) {
    const t = i / rate;
    const phase = 2 * Math.PI * t;
    const noise = 2 * Math.random() - 1;
    const attack = Math.min(1, t / .003);
    let sample;
    if (woodPitch) {
      sample = (.62 * Math.sin(woodPitch * phase) + .24 * Math.sin(2.7 * woodPitch * phase) + .14 * noise)
        * Math.exp(-6 * t / duration);
    } else if (kind === 'receipt' || kind === 'coins') {
      const pitch = kind === 'coins' ? 1270 : 550;
      sample = (.56 * Math.sin(pitch * phase) + .23 * Math.sin(2.34 * pitch * phase)) * Math.exp(-26 * t);
      if (t > .085) sample += .44 * Math.sin(phase * pitch * 1.4) * Math.exp(-28 * (t - .085));
    } else {
      const pulses = {open:5, fold:8, ink:13}[kind];
      const friction = kind === 'ink' ? (noise - previousNoise) * .32 : (noise + previousNoise) * .42;
      sample = friction * Math.sin(Math.PI * t / duration) * (.55 + .45 * Math.sin(phase * pulses));
    }
    previousNoise = noise;
    samples[i] = .24 * attack * Math.min(1, (duration - t) / .01) * sample;
  }
  cueBuffers.set(kind, buffer);
  return buffer;
}

function playCue(kind) {
  if (!soundEnabled || soundContext?.state !== 'running') return;
  const source = soundContext.createBufferSource();
  source.buffer = cueBuffer(kind);
  source.connect(soundContext.destination);
  activeCues.add(source);
  source.onended = () => { activeCues.delete(source); source.disconnect(); };
  source.start();
}

const keeperLines = {
  take: ['这份差事就交给你了。路上当心。', '契约我收好了，办妥了就回来找我。'],
  deliver: ['干得漂亮！拿好，这是你的报酬。', '辛苦了，这几枚铜币是你应得的。']
};
const nextLine = {take:0, deliver:0};
let keeperVoice;
let voiceTimer;
function stopKeeper() {
  clearTimeout(voiceTimer);
  if (keeperVoice) keeperVoice.pause();
  keeperVoice = null;
  theme.volume = .45;
}
function keeperReply(kind) {
  stopKeeper();
  const index = nextLine[kind];
  nextLine[kind] = (index + 1) % keeperLines[kind].length;
  if (soundEnabled) {
    if (kind === 'deliver') playCue('coins');
    voiceTimer = setTimeout(() => {
      const voice = new Audio('assets/keeper-' + kind + '-' + (index + 1) + '.wav');
      keeperVoice = voice;
      theme.volume = .14;
      const restore = () => { if (keeperVoice === voice) stopKeeper(); };
      voice.onended = voice.onerror = restore;
      voice.play().catch(restore);
    }, kind === 'deliver' ? 220 : 0);
  }
  return keeperLines[kind][index];
}
function stopGuildSounds() {
  stopKeeper();
  for (const cue of activeCues) cue.stop();
  activeCues.clear();
  theme.pause();
}

document.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button || button.disabled || button.id === 'music') return;
  unlockSound();
  if (button.matches('#sign, #send-delivery, .title-plank')) return;
  const kind = button.matches('#take, #turn-in, #lower, #entries .empty button') ? 'board' : 'click';
  if (soundContext?.state === 'suspended') soundContext.resume().then(() => playCue(kind)).catch(() => {});
  else playCue(kind);
}, true);

const screens = {
  'index.html': ['tavern', 'mountHall'],
  'admin.html': ['admin', 'mountAdmin'],
  'rewards.html': ['rewards', 'mountRewards'],
  'profile.html': ['profile', 'mountProfile']
};
const loadedScripts = new Map();
function screenFor(url) {
  const file = url.pathname.split('/').pop() || 'index.html';
  return Object.hasOwn(screens, file) ? screens[file] : null;
}
function loadScreen([script, mount]) {
  if (!loadedScripts.has(script)) {
    loadedScripts.set(script, new Promise((resolve, reject) => {
      const tag = document.createElement('script');
      tag.src = script + '.js';
      tag.onload = () => resolve(window[mount]);
      tag.onerror = () => { loadedScripts.delete(script); reject(new Error('页面加载失败')); };
      document.head.append(tag);
    }));
  }
  return loadedScripts.get(script);
}

let activePath = location.pathname;
let activeScreen = new AbortController();
let navigationId = 0;
async function visit(url, push) {
  const id = ++navigationId;
  try {
    const [response, mount] = await Promise.all([fetch(url), loadScreen(screenFor(url))]);
    if (!response.ok) throw new Error('页面加载失败');
    const next = new DOMParser().parseFromString(await response.text(), 'text/html');
    if (id !== navigationId) return;
    stopKeeper();
    activeScreen.abort();
    activeScreen = new AbortController();
    if (push) history.pushState(null, '', url);
    activePath = url.pathname;
    document.title = next.title;
    document.body.replaceWith(document.importNode(next.body, true));
    mount(document.body, activeScreen.signal);
    updateMusicButton();
    window.scrollTo(0, 0);
  } catch {
    if (id === navigationId) location.assign(url.href);
  }
}
document.addEventListener('click', event => {
  if (event.target.closest('#music')) {
    soundEnabled = !soundEnabled;
    if (soundEnabled) { unlockSound(); startGuildMusic(); }
    else stopGuildSounds();
    updateMusicButton();
    try { sessionStorage.setItem('xtyf.tavern.demo.music', soundEnabled ? 'on' : 'off'); } catch {}
    return;
  }
  const link = event.target.closest('a[href]');
  if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.shiftKey ||
      event.metaKey || event.altKey || link.target || link.hasAttribute('download')) return;
  const url = new URL(link.href);
  if (location.protocol === 'file:' || url.origin !== location.origin || !screenFor(url) || url.pathname === activePath) return;
  event.preventDefault();
  startGuildMusic();
  visit(url, true);
});
window.addEventListener('popstate', () => {
  if (location.pathname !== activePath) visit(new URL(location.href), false);
  else navigationId++;
});
loadScreen(screenFor(new URL(location.href))).then(mount => {
  mount(document.body, activeScreen.signal);
  updateMusicButton();
});
