"""Content-addressed browser caching for public UI files."""
import hashlib
import json
import re
import stat
from functools import lru_cache
from pathlib import Path

from flask import Response, abort, current_app, request, send_from_directory
from werkzeug.security import safe_join

MAX_AGE = 365 * 24 * 60 * 60

STATIC_REFERENCES = {
    'themes.css': ('theme-assets/xueli-atlas.png', 'theme-assets/xueli-atlas.webp'),
    'association-login.css': (
        '/association/assets/CloisterBlack.ttf', '/association/assets/tavern-chinese.ttf',
        '/association/assets/tavern.webp', '/association/assets/oak-plank.webp',
    ),
    'asset-camera.js': ('asset-zxing-worker.js',),
    'asset-zxing-worker.js': ('./vendor/asset-tools/zxing.js',),
}
REWRITTEN_STATIC = STATIC_REFERENCES.keys() | {'asset-labels.js'}
VENDOR_ICONS_CSS = 'bootstrap-icons/bootstrap-icons.min.css'
ICON_FONTS = re.compile(r'"(fonts/bootstrap-icons\.woff2?)(?:\?[^"]*)?"')


def digest(data):
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=256)
def _file_digest(path, fingerprint):
    # The stat values invalidate this memo without changing URLs for identical bytes.
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def file_version(directory, name):
    safe_path = safe_join(str(directory), name)
    if safe_path is None:
        return None
    path = Path(safe_path)
    if path.is_symlink():
        return None
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            return _file_digest(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    except FileNotFoundError:
        pass
    return None


def pinned(url, version):
    return f'{url}?v={version}' if version else url


def static_bytes(directory, name):
    data = (Path(directory) / name).read_bytes()
    if name == 'asset-labels.js':
        version, _ = pdf_vendor_lock(Path(directory).parent / 'clients/frontend')
        if version:
            data = data.replace(b"'/vendor/pdfjs/'", f"'/vendor/pdfjs/v/{version}/'".encode())
    for reference in STATIC_REFERENCES.get(name, ()):
        if reference.startswith('/association/assets/'):
            version = file_version(Path(directory).parent / 'modules/association/assets', Path(reference).name)
        else:
            version = static_version(directory, reference.removeprefix('./'))
        for quote in ('"', "'"):
            data = data.replace(f'{quote}{reference}{quote}'.encode(), f'{quote}{pinned(reference, version)}{quote}'.encode())
    return data


def static_version(directory, name):
    if name in REWRITTEN_STATIC:
        return digest(static_bytes(directory, name))
    return file_version(directory, name)


def vendor_icons_bytes(directory):
    data = (Path(directory) / VENDOR_ICONS_CSS).read_text(encoding='utf-8')
    return ICON_FONTS.sub(lambda match: '"' + pinned(
        match[1], file_version(directory, 'bootstrap-icons/' + match[1]),
    ) + '"', data).encode()


@lru_cache(maxsize=4)
def _pdf_vendor_lock(path, revision):
    entries = json.loads(path.read_bytes())['files']
    files = {name.removeprefix('pdfjs/'): version for name, version in entries.items() if name.startswith('pdfjs/')}
    return digest(json.dumps(files, sort_keys=True).encode()), files


def pdf_vendor_lock(frontend):
    revision = file_version(frontend, 'vendor-lock.json')
    return _pdf_vendor_lock(frontend / 'vendor-lock.json', revision) if revision else (None, {})


def _immutable(version):
    return bool(version and request.args.getlist('v') == [version] and len(request.args) == 1)


def _public(response, immutable):
    response.cache_control.public = True
    if immutable:
        response.cache_control.immutable = True
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    return response


def send_public_file(directory, name, version, *, legacy_max_age=None, pinned_path=False, mime=None):
    immutable = pinned_path or _immutable(version)
    max_age = legacy_max_age if not request.args else None
    if immutable:
        max_age = MAX_AGE
    response = send_from_directory(directory, name, etag=version or True, max_age=max_age, mimetype=mime)
    return _public(response, immutable)


def send_public_bytes(data, mime, *, legacy_max_age=None):
    version = digest(data)
    immutable = _immutable(version)
    response = Response(data, mimetype=mime)
    response.set_etag(version)
    if immutable:
        response.cache_control.max_age = MAX_AGE
    elif legacy_max_age is not None and not request.args:
        response.cache_control.max_age = legacy_max_age
    else:
        response.cache_control.no_cache = True
    return _public(response.make_conditional(request), immutable)


def init_asset_cache(app, vendor_files):
    original_static = app.view_functions['static']
    vendor_directory = Path(app.static_folder) / 'vendor'

    @app.url_defaults
    def version_public_url(endpoint, values):
        if 'v' in values:
            return
        version = None
        if endpoint == 'static' and (name := values.get('filename')):
            resource = current_app.extensions.get('pwa', {}).get('resources', {}).get('/static/' + name)
            version = resource['sha256'] if resource else static_version(current_app.static_folder, name)
        elif endpoint == 'web_vendor' and (name := values.get('rel')) in vendor_files:
            version = (digest(vendor_icons_bytes(vendor_directory)) if name == VENDOR_ICONS_CSS
                       else file_version(vendor_directory, name))
        if version:
            values['v'] = version

    def serve_static(filename):
        directory = current_app.static_folder
        if filename in REWRITTEN_STATIC:
            data = static_bytes(directory, filename)
            mime = 'text/css' if filename.endswith('.css') else 'text/javascript'
            return send_public_bytes(data, mime)
        if request.args.get('v'):
            version = file_version(directory, filename)
            if version:
                return send_public_file(directory, filename, version)
        return original_static(filename=filename)

    app.view_functions['static'] = serve_static


def serve_vendor(directory, name, vendor_files):
    if name not in vendor_files:
        abort(404)
    if name == VENDOR_ICONS_CSS:
        return send_public_bytes(vendor_icons_bytes(directory), 'text/css', legacy_max_age=604800)
    return send_public_file(directory, name, file_version(directory, name), legacy_max_age=604800)
