'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const url = 'https://manager.example.invalid/pwa/share';
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j+6kAAAAASUVORK5CYII=', 'base64');
const image = new File([png], 'photo.png', {type: 'image/png'});

function fixture() {
  let owner = 'signed-in-owner';
  const stored = new Map();
  const store = {
    async owner() { return owner; },
    async list() { return [...stored].map(([key, value]) => ({key, value})); },
    async remove(collection, key, expectedOwner) {
      assert.equal(collection, 'tavern-incoming-shares');
      assert.equal(expectedOwner, owner);
      stored.delete(key);
    },
    async put(collection, key, value, expectedOwner) {
      assert.equal(collection, 'tavern-incoming-shares');
      assert.equal(expectedOwner, owner);
      stored.set(key, value);
    },
  };
  const context = vm.createContext({XTYFPwaLocal: store, URL, Response, File, Blob, crypto: webcrypto});
  vm.runInContext(fs.readFileSync('static/pwa/share-worker.js', 'utf8'), context);
  return {stored, store, receive: context.XTYFPwaShareRequest.receive, setOwner: value => { owner = value; }};
}

function shareRequest(files = [image], headers = {}) {
  const body = new FormData();
  for (const file of files) body.append('images', file);
  return new Request(url, {method: 'POST', body, headers});
}

function redirectCode(response) {
  assert.equal(response.status, 303);
  const destination = new URL(response.headers.get('Location'));
  assert.equal(destination.origin, new URL(url).origin);
  assert.equal(destination.pathname, '/association/');
  return destination.searchParams.get('shared-picture');
}

test('an incoming image is saved locally and only its random ID is returned to the tavern', async () => {
  const f = fixture();
  const code = redirectCode(await f.receive(shareRequest([image], {'Sec-Fetch-Site': 'none'})));
  assert.match(code, /^[0-9a-f-]{36}$/);
  assert.equal(f.stored.size, 1);
  const saved = f.stored.get(code);
  assert.equal(saved.file.name, 'photo.png');
  assert.equal(saved.file.type, 'image/png');
  assert.deepEqual(Buffer.from(await saved.file.arrayBuffer()), png);
  assert.ok(saved.expiresAt > Date.now());
});

test('two concurrent shares preserve one pending image and an expired image is replaced', async () => {
  const f = fixture();
  const [first, second] = (await Promise.all([f.receive(shareRequest()), f.receive(shareRequest())])).map(redirectCode);
  assert.equal([first, second].filter(code => code === 'pending').length, 1);
  const pending = first === 'pending' ? second : first;
  assert.deepEqual([...f.stored.keys()], [pending]);
  f.stored.get(pending).expiresAt = 0;
  const current = redirectCode(await f.receive(shareRequest()));
  assert.match(current, /^[0-9a-f-]{36}$/);
  assert.notEqual(current, pending);
  assert.deepEqual([...f.stored.keys()], [current]);
});

test('cross-site submissions, expired sessions and an account switch never create a pending image', async () => {
  const f = fixture();
  assert.equal(redirectCode(await f.receive(shareRequest([image], {'Sec-Fetch-Site': 'cross-site'}))), 'unavailable');
  assert.equal(redirectCode(await f.receive(shareRequest([image], {Origin: 'https://elsewhere.invalid'}))), 'unavailable');
  f.setOwner(null);
  assert.equal(redirectCode(await f.receive(shareRequest())), 'session');
  let queries = 0;
  f.store.owner = async () => ++queries === 1 ? 'account-before-reading' : 'another-account';
  assert.equal(redirectCode(await f.receive(shareRequest())), 'session');
  assert.equal(f.stored.size, 0);
});

test('rejects multiple, mismatched and oversized files including a request with no length header', async () => {
  const f = fixture();
  const bad = new File([png], 'fake.jpg', {type: 'image/jpeg'});
  assert.equal(redirectCode(await f.receive(shareRequest([bad]))), 'format');
  assert.equal(redirectCode(await f.receive(shareRequest([image, image]))), 'format');
  for (const size of [5 * 1024 * 1024 + 1, 6 * 1024 * 1024]) {
    const request = shareRequest([new File([Buffer.alloc(size)], 'big.png', {type: 'image/png'})]);
    assert.equal(request.headers.get('Content-Length'), null);
    assert.equal(redirectCode(await f.receive(request)), 'size');
  }
  assert.equal(f.stored.size, 0);
});
