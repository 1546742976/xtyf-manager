"""Public install metadata; no business pages or account state belong here."""
import hashlib
import hmac
import json
import os
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, jsonify, redirect, request, session

from common import current_user
from modules.asset_cache import static_bytes

bp = Blueprint('pwa', __name__)
PUBLIC_ENDPOINTS = frozenset({'pwa.manifest', 'pwa.worker', 'pwa.public_resource'})
# Resources required for offline startup are preinstalled. Other public UI
# resources are loaded on demand through the browser's HTTP cache.
PUBLIC_FILES = {
    'pwa/offline.html': 'text/html',
    'pwa/icon-192.png': 'image/png',
    'pwa/icon-512.png': 'image/png',
    'pwa/maskable-512.png': 'image/png',
    'pwa/apple-touch-icon.png': 'image/png',
    'pwa.js': 'text/javascript',
    'pwa.css': 'text/css',
    'pwa/local-store.js': 'text/javascript',
    'pwa/favorites.js': 'text/javascript',
    'pwa/offline-workspace.js': 'text/javascript',
    'pwa/offline-workspace.css': 'text/css',
    'assets.css': 'text/css',
    'asset-camera.js': 'text/javascript',
    'asset-zxing-worker.js': 'text/javascript',
    'vendor/asset-tools/zxing.js': 'text/javascript',
}
WORKER_SCRIPTS = ('pwa/local-store.js', 'pwa/share-worker.js', 'pwa/sw.js')
MAX_FILE_BYTES = 512 * 1024
MAX_CACHE_BYTES = 2 * 1024 * 1024
RETIRE_WORKER = """'use strict';
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil((async () => {
  await self.clients.claim();
  for (const name of await caches.keys()) {
    if (name.startsWith('xtyf-pwa-public-')) await caches.delete(name);
  }
  await self.registration.unregister();
})()));
"""


def build_config(root, *, public_bytes=None):
    """Content version works in a git checkout and a HEAD source deployment."""
    root = Path(root)
    resources = {}
    for name, mime in PUBLIC_FILES.items():
        data = static_bytes(root / 'static', name)
        if len(data) > MAX_FILE_BYTES:
            raise RuntimeError('PWA resource exceeds cache limit: ' + name)
        if public_bytes is not None:
            public_bytes[name] = data
        resources['/static/' + name] = {
            'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data), 'type': mime,
        }
    if sum(item['size'] for item in resources.values()) > MAX_CACHE_BYTES:
        raise RuntimeError('PWA resources exceed total cache limit')
    source = '\n'.join((root / 'static' / name).read_text(encoding='utf-8') for name in WORKER_SCRIPTS)
    version = hashlib.sha256((source + json.dumps(resources, sort_keys=True)).encode()).hexdigest()[:24]
    return {'version': version, 'resources': resources}, source


def init_pwa(app):
    refresh_public_resources(app, app.root_path)
    app.config['PWA_ENABLED'] = os.environ.get('PROGRESS_PWA_ENABLED', '1').lower() not in {'0', 'false', 'no'}
    @app.before_request
    def bound_push_payload():
        if request.endpoint != "association.push_settings" or request.method != "POST":
            return None
        limit = 8 * 1024
        if request.content_length is not None and request.content_length > limit:
            return jsonify(error="通知请求过大"), 413
        request.max_content_length = limit
        return None

    app.register_blueprint(bp)
    app.context_processor(lambda: {
        'pwa_enabled': app.config['PWA_ENABLED'],
        'pwa_local_owner': local_owner,
    })


def refresh_public_resources(app, root):
    # Resolve the worker manifest and its public resources from the same snapshot.
    public_bytes = {}
    config, source = build_config(root, public_bytes=public_bytes)
    app.extensions['pwa'] = config | {
        'public_bytes': public_bytes,
        'worker': source.replace('__PWA_CONFIG__', json.dumps(config, sort_keys=True)),
    }


def local_account():
    user = current_user()
    assets = bool(user and not user['must_change_password'])
    if assets:
        identity = f"member:{user['id']}:{user['session_version']}"
    elif token := session.get('guild_token'):
        from modules.association.manager_bridge import has_valid_local_session
        if not has_valid_local_session():
            return {'owner': None, 'assets': False}
        identity = f'guild-session:{token}'
    else:
        return {'owner': None, 'assets': False}
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    owner = hmac.digest(secret, ('pwa-local:' + identity).encode(), 'sha256').hex()
    return {'owner': owner, 'assets': assets}


def local_owner():
    return local_account()['owner']


@bp.get('/pwa/device-account')
def device_account():
    account = local_account() if current_app.config['PWA_ENABLED'] else {'owner': None, 'assets': False}
    return jsonify(account)


@bp.post('/pwa/share')
def share():
    # A supporting installed app handles the incoming photo in its worker.
    # With no worker, discard the request body and offer the normal file picker.
    response = redirect('/association/?shared-picture=unavailable', code=303)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/manifest.webmanifest')
def manifest():
    resources = current_app.extensions['pwa']['resources']

    def icon(name):
        path = f'/static/pwa/{name}.png'
        return f'{path}?v={resources[path]["sha256"]}'

    data = {
        'id': '/', 'name': '巡天御风管理系统', 'short_name': '巡天御风',
        'lang': 'zh-CN', 'start_url': '/', 'scope': '/', 'display': 'standalone',
        'background_color': '#f5f5f7', 'theme_color': '#f5f5f7',
        'description': '巡天御风团队管理工作台；业务操作需联网。',
        'shortcuts': [
            {'name': '冒险家酒馆', 'url': '/association/'},
            {'name': '扫一扫', 'url': '/assets?scan=1'},
            {'name': '我的委托', 'url': '/association/profile.html?view=tasks'},
            {'name': '离线收藏', 'url': '/static/pwa/offline.html#favorites'},
        ],
        'share_target': {
            'action': '/pwa/share', 'method': 'POST', 'enctype': 'multipart/form-data',
            'params': {'files': [{'name': 'images', 'accept': ['image/jpeg', 'image/png', 'image/webp']}]},
        },
        'icons': [
            {'src': icon(f'icon-{size}'), 'sizes': f'{size}x{size}',
             'type': 'image/png', 'purpose': 'any'} for size in (192, 512)
        ] + [{'src': icon('maskable-512'), 'sizes': '512x512',
              'type': 'image/png', 'purpose': 'maskable'}],
    }
    response = Response(json.dumps(data, ensure_ascii=False), content_type='application/manifest+json; charset=utf-8',
                        headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})
    response.add_etag()
    return response.make_conditional(request)


@bp.get('/pwa/resources/<version>/<path:name>')
def public_resource(version, name):
    bundle = current_app.extensions['pwa']
    payload = bundle['public_bytes'].get(name)
    if not current_app.config['PWA_ENABLED'] or version != bundle['version'] or payload is None:
        abort(404)
    return Response(payload, mimetype=PUBLIC_FILES[name],
                    headers={'Cache-Control': 'public, max-age=31536000, immutable, no-transform',
                             'X-Content-Type-Options': 'nosniff'})


@bp.get('/sw.js')
def worker():
    source = current_app.extensions['pwa']['worker'] if current_app.config['PWA_ENABLED'] else RETIRE_WORKER
    response = Response(source, content_type='text/javascript; charset=utf-8',
                        headers={'Cache-Control': 'no-cache', 'Service-Worker-Allowed': '/',
                                 'X-Content-Type-Options': 'nosniff'})
    response.add_etag()
    return response.make_conditional(request)
