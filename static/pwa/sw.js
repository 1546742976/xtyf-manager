/* Only this generated, exact public allowlist may enter Cache Storage. */
'use strict';
const CONFIG = __PWA_CONFIG__;
const PREFIX = 'xtyf-pwa-public-';
const CACHE = PREFIX + CONFIG.version;
const OFFLINE = '/static/pwa/offline.html';
const OFFLINE_SCRIPTS = new Set(['/static/pwa/local-store.js', '/static/pwa/favorites.js']);
const WORKSPACE_RESOURCES = new Map([
  ['/static/pwa/offline-workspace.css', 'style'], ['/static/pwa/offline-workspace.js', 'script'],
  ['/static/assets.css', 'style'], ['/static/pwa/icon-192.png', 'image'],
  ['/static/asset-camera.js', 'script'], ['/static/asset-zxing-worker.js', 'worker'],
  ['/static/vendor/asset-tools/zxing.js', 'script'],
]);
const PAGES = new Set(['/', '/login', '/account', '/tasks', '/manage', '/members',
  '/assets', '/assets/detail', '/funds/', '/invoices/', '/discussions', '/discussions/', '/updates', '/admin/security', '/guild',
  '/association', '/association/', '/association/index.html', '/association/profile.html', '/association/rewards.html']);
const resourceURL = path => path + '?v=' + CONFIG.version;

function publicPath(request) {
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin ||
      request.headers.has('Range') || request.headers.has('Authorization') || !Object.hasOwn(CONFIG.resources, url.pathname) ||
      url.search !== '?v=' + CONFIG.version) return null;
  return url.pathname;
}

async function validationError(response, path) {
  const expected = CONFIG.resources[path];
  const mime = (response?.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase();
  if (!response || response.status !== 200 || response.type === 'opaque' || response.redirected) {
    return `HTTP ${response?.status ?? 'missing response'}`;
  }
  if (response.headers.has('Set-Cookie') || response.headers.has('X-CSRF-Token') ||
      /(?:no-store|private)/i.test(response.headers.get('Cache-Control') || '') ||
      response.headers.get('Vary')?.split(',').some(value => ['*', 'cookie', 'authorization'].includes(value.trim().toLowerCase()))) return 'non-public response headers';
  if (mime !== expected.type && !(expected.type === 'text/javascript' && mime === 'application/javascript')) {
    return `unexpected content type ${mime || '(missing)'}`;
  }
  const length = response.headers.get('Content-Length');
  // Fetch decodes gzip/br; Content-Length may describe the compressed transfer.
  if (length !== null && !response.headers.has('Content-Encoding') && Number(length) !== expected.size) return 'unexpected Content-Length';
  const reader = response.clone().body?.getReader();
  if (!reader) return 'missing response body';
  const chunks = [];
  let size = 0;
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > expected.size) { reader.cancel().catch(() => {}); return 'unexpected body size'; }
    chunks.push(value);
  }
  if (size !== expected.size) return 'unexpected body size';
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  const actual = [...new Uint8Array(digest)].map(value => value.toString(16).padStart(2, '0')).join('');
  return actual === expected.sha256 ? null : 'checksum mismatch';
}

async function verified(response, path) {
  return (await validationError(response, path)) === null;
}

function fetchPublic(path) {
  // Never send session cookies to this public-resource-only cache path.
  return fetch(resourceURL(path), {credentials: 'omit', cache: 'no-cache', redirect: 'error'});
}

async function fetchBundleResource(path) {
  const url = '/pwa/resources/' + CONFIG.version + path.slice('/static'.length);
  let response;
  let issue;
  try {
    response = await fetch(url, {credentials: 'omit', cache: 'no-store', redirect: 'error'});
    issue = await validationError(response, path);
  } catch (error) {
    throw new Error('Failed to read public install resource: ' + path, {cause: error});
  }
  if (issue) throw new Error('Invalid public install resource: ' + path + ' (' + issue + ')');
  // Cache under the normal static URL, which also resolves relative resource URLs.
  return new Response(response.body, {headers: {'Content-Type': response.headers.get('Content-Type')}});
}

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    try {
      const responses = [];
      for (const path of Object.keys(CONFIG.resources)) {
        responses.push([path, await fetchBundleResource(path)]);
      }
      const cache = await caches.open(CACHE);
      for (const [path, response] of responses) await cache.put(resourceURL(path), response);
    } catch (error) {
      await caches.delete(CACHE);
      throw error;
    }
    // A verified update waits for the user to choose when to apply it.
  })());
});

self.addEventListener('message', event => {
  if (event.data?.type !== 'xtyf:pwa-activate-update' || event.source?.type !== 'window' ||
      event.origin !== self.location.origin) return;
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith(PREFIX) && name !== CACHE) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

async function navigation(request) {
  try {
    // Dynamic pages always hit the server, including history/session checks.
    // HTTP errors and redirects retain their original meaning.
    return await fetch(request, {cache: 'no-store'});
  } catch (error) {
    const response = await caches.match(resourceURL(OFFLINE), {cacheName: CACHE});
    if (await verified(response, OFFLINE)) return response;
    // Browser's offline error is safer than an old private page.
    throw error;
  }
}

async function publicResource(path) {
  try {
    return await fetchPublic(path);
  } catch (error) {
    // Runtime is read-only. In-flight old requests can never recreate a cache
    // removed by an upgrade/retirement. The public allowlist is installed
    // atomically and contains the offline workspace and its dependencies.
    const response = await caches.match(resourceURL(path), {cacheName: CACHE});
    if (await verified(response, path)) return response;
    throw error;
  }
}

async function offlineResource(path) {
  const saved = await caches.match(resourceURL(path), {cacheName: CACHE});
  if (await verified(saved, path)) return saved;
  return fetchBundleResource(path);
}

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.method === 'POST' && request.mode === 'navigate' &&
      url.pathname === '/pwa/share' && !url.search) {
    event.respondWith(globalThis.XTYFPwaShareRequest.receive(request));
    return;
  }
  if (request.method !== 'GET') return;
  const offlineShell = !url.search && ((url.pathname === OFFLINE && request.mode === 'navigate') ||
    (OFFLINE_SCRIPTS.has(url.pathname) && request.destination === 'script'));
  const offlineAsset = url.search === '?offline=1' && WORKSPACE_RESOURCES.get(url.pathname) === request.destination;
  if ((offlineShell || offlineAsset) && Object.hasOwn(CONFIG.resources, url.pathname) &&
      !request.headers.has('Range') && !request.headers.has('Authorization')) {
    event.respondWith(offlineResource(url.pathname));
    return;
  }
  // Navigation fallback only. Never turn an API/download failure into HTML.
  if (request.mode === 'navigate' && request.destination === 'document' && PAGES.has(url.pathname)) {
    event.respondWith(navigation(request));
    return;
  }
  const path = publicPath(request);
  if (path) event.respondWith(publicResource(path));
});

const NOTIFICATIONS = new Map([
  ['quest', ['酒馆有新委托', '打开酒馆查看可接取的任务。', '/association/?view=commissions']],
  ['review', ['交付审核有新进展', '打开冒险家名册查看结果。', '/association/profile.html']],
  ['reward_queue', ['柜台有兑换待处理', '打开冒险家协会查看兑换记录。', '/guild']],
  ['reward_update', ['柜台兑换有新进展', '打开冒险家名册查看兑换记录。', '/association/profile.html']],
  ['assignment', ['你有新的任务指派', '打开任务中心查看安排。', '/tasks']],
  ['personal_digest', ['个人任务简报已就绪', '打开工作台查看个人任务。', '/']],
  ['team_digest', ['团队项目晚报已就绪', '打开工作台查看团队进展。', '/']],
  ['countdown', ['目标倒计时提醒', '打开工作台查看当前目标。', '/']],
  ['mail_test', ['巡天御风测试通知', '这台设备可以收到与测试邮件并行的通知。', '/account']],
  ['test', ['酒馆通知测试', '这台设备可以收到酒馆通知。', '/association/']],
]);

self.addEventListener('push', event => {
  let payload;
  try { payload = event.data?.json(); } catch { return; }
  const notice = NOTIFICATIONS.get(payload?.kind);
  if (!notice) return;
  const [title, body] = notice;
  event.waitUntil(self.registration.showNotification(title, {
    body, icon: resourceURL('/static/pwa/icon-192.png'), tag: 'guild-' + payload.kind,
    data: {kind: payload.kind},
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const notice = NOTIFICATIONS.get(event.notification.data?.kind);
  if (!notice) return;
  const target = new URL(notice[2], self.location.origin).href;
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    const existing = clients.find(client => client.url === target);
    if (existing) return existing.focus();
    return self.clients.openWindow(target);
  })());
});
