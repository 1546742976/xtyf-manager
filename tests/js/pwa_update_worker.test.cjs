'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

test('verified updates wait for an explicit activation request from a same-origin window', async () => {
  const origin = 'https://manager.example.invalid';
  const listeners = new Map();
  let activations = 0;
  const config = {version: 'pwa-update-test', resources: {}};
  const worker = fs.readFileSync('static/pwa/sw.js', 'utf8').replace('__PWA_CONFIG__', JSON.stringify(config));
  vm.runInNewContext(worker, {
    self: {
      location: {origin},
      addEventListener: (name, handler) => listeners.set(name, handler),
      skipWaiting: async () => { activations++; },
    },
    caches: {keys: async () => [], open: async () => ({put: async () => {}})},
  });
  async function dispatch(name, data = {}) {
    const pending = [];
    listeners.get(name)({...data, waitUntil: promise => pending.push(promise)});
    await Promise.all(pending);
  }
  await dispatch('install');
  const request = {origin, source: {type: 'window'}, data: {type: 'xtyf:pwa-activate-update'}};
  await dispatch('message', {...request, data: {type: 'unrelated'}});
  await dispatch('message', {...request, origin: 'https://other.example.invalid'});
  await dispatch('message', {...request, source: {type: 'worker'}});
  assert.equal(activations, 0);
  await dispatch('message', request);
  assert.equal(activations, 1);
});
