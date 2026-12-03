/* Web Share Target intake stays in this browser until a quest is selected. */
(() => {
  'use strict';
  const collection = 'tavern-incoming-shares';
  const maxPictureBytes = 5 * 1024 * 1024;
  const maxRequestBytes = maxPictureBytes + 64 * 1024;
  const keepFor = 24 * 60 * 60 * 1000;
  let writes = Promise.resolve();

  function redirect(request, result) {
    const target = new URL('/association/', request.url);
    target.searchParams.set('shared-picture', result);
    return Response.redirect(target, 303);
  }

  async function readForm(request, type) {
    const length = request.headers.get('Content-Length');
    if (length !== null && Number(length) > maxRequestBytes) return null;
    const reader = request.body?.getReader();
    if (!reader) throw new Error('Missing share data');
    const chunks = [];
    let size = 0;
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxRequestBytes) {
        reader.cancel().catch(() => {});
        return null;
      }
      chunks.push(value);
    }
    return new Response(new Blob(chunks), {headers: {'Content-Type': type}}).formData();
  }

  async function pictureType(file) {
    const bytes = new Uint8Array(await file.slice(0, 12).arrayBuffer());
    if ([0xff, 0xd8, 0xff].every((byte, index) => bytes[index] === byte)) return 'image/jpeg';
    if ([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a].every((byte, index) => bytes[index] === byte)) return 'image/png';
    const header = String.fromCharCode(...bytes);
    if (header.startsWith('RIFF') && header.slice(8, 12) === 'WEBP') return 'image/webp';
    return null;
  }

  function save(file, owner) {
    const store = globalThis.XTYFPwaLocal;
    // Keep one photo awaiting selection, even when two shares arrive together.
    const write = writes.then(async () => {
      if (await store.owner() !== owner) return 'session';
      const now = Date.now();
      for (const {key, value} of await store.list(collection, owner)) {
        if (value?.expiresAt > now) return 'pending';
        await store.remove(collection, key, owner);
      }
      const id = crypto.randomUUID();
      const stored = await store.put(collection, id, {file, expiresAt: now + keepFor}, owner);
      if (stored === false) return await store.owner() === owner ? 'storage' : 'session';
      return id;
    });
    writes = write.catch(() => {});
    return write;
  }

  async function receive(request) {
    const site = request.headers.get('Sec-Fetch-Site');
    const origin = request.headers.get('Origin');
    if ((site && site !== 'same-origin' && site !== 'none') ||
        (origin && origin !== 'null' && origin !== new URL(request.url).origin)) {
      return redirect(request, 'unavailable');
    }
    const type = request.headers.get('Content-Type') || '';
    if (!/^multipart\/form-data(?:\s*;|$)/i.test(type)) return redirect(request, 'format');

    let owner;
    try { owner = await globalThis.XTYFPwaLocal?.owner(); }
    catch { return redirect(request, 'storage'); }
    if (!owner) return redirect(request, 'session');

    let candidate;
    try {
      const form = await readForm(request, type);
      if (!form) return redirect(request, 'size');
      const fields = [...form.entries()];
      if (fields.length !== 1 || fields[0][0] !== 'images' || !(fields[0][1] instanceof File)) {
        return redirect(request, 'format');
      }
      candidate = fields[0][1];
      if (candidate.size > maxPictureBytes) return redirect(request, 'size');
      const mime = await pictureType(candidate);
      if (!mime || (candidate.type && candidate.type !== 'application/octet-stream' && candidate.type !== mime)) {
        return redirect(request, 'format');
      }
      const extension = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp'}[mime];
      const name = candidate.name.split(/[\\/]/).pop().replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 100);
      candidate = new File([candidate], name || `分享图片.${extension}`, {type: mime});
    } catch {
      return redirect(request, 'format');
    }
    try { return redirect(request, await save(candidate, owner)); }
    catch { return redirect(request, 'storage'); }
  }

  globalThis.XTYFPwaShareRequest = Object.freeze({receive});
})();
