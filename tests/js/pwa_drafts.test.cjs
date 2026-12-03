'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../static/pwa-drafts.js'), 'utf8');
const picture = name => new File(['example image'], name, {type: 'image/png'});
const config = {
  collection: 'task-progress', key: '5', fields: ['progress', 'note'], fileField: 'files',
  maxFiles: 5, maxBytes: 10 * 1024 * 1024, version: 1,
};

function device() {
  const values = new Map();
  const writes = [];
  const window = new EventTarget();
  window.XTYFPwaLocal = {
    async owner() { return 'member'; },
    async get(collection, key) { return values.get(`${collection}/${key}`) || null; },
    async put(collection, key, value) {
      writes.push(key);
      values.set(`${collection}/${key}`, value);
    },
    async removeIf(collection, key, revision) {
      const path = `${collection}/${key}`;
      return values.get(path)?.revision === revision && values.delete(path);
    },
  };
  vm.runInNewContext(source, {window, Blob, AbortController, crypto});
  return {values, writes, drafts: window.XTYFDrafts, window};
}

function form(progress = '10') {
  const form = new EventTarget();
  form.toggleAttribute = (_name, exists) => { form.isProtected = exists; };
  form.removeAttribute = () => { form.isProtected = false; };
  const files = Object.assign(new EventTarget(), {files: [], required: false});
  Object.defineProperty(files, 'value', {set() { files.files = []; }});
  form.elements = {note: {value: '', name: 'note'}, progress: {value: progress, name: 'progress'}, files};
  const parts = {
    '[data-pwa-draft-message]': {textContent: ''},
    '[data-pwa-draft-files]': {textContent: ''},
    '[data-pwa-draft-discard]': new EventTarget(),
    '[data-pwa-draft-remove-files]': new EventTarget(),
  };
  form.querySelector = () => ({querySelector: selector => parts[selector]});
  function fill(name, value) {
    const event = new Event('input');
    form.elements[name].value = value;
    Object.defineProperty(event, 'target', {value: form.elements[name]});
    form.dispatchEvent(event);
  }
  return {form, parts, fill};
}

test('recovers only the selected task and preserves its images independently of text edits', async () => {
  const {drafts, writes} = device();
  const first = form();
  const draft = drafts.bind(first.form, config);
  await draft.ready;
  first.fill('progress', '36');
  first.fill('note', '待补交的验证记录');
  first.form.elements.files.files = [picture('validation.png')];
  first.form.elements.files.dispatchEvent(new Event('change'));
  await drafts.flush();
  assert.equal(writes.filter(key => key === '5:images').length, 1);
  assert.equal(first.form.isProtected, true);
  draft.destroy();

  const other = form();
  await drafts.bind(other.form, {...config, key: '6'}).ready;
  assert.equal(other.form.elements.note.value, '');
  const reopened = form('12');
  const restored = drafts.bind(reopened.form, {...config, version: 2});
  await restored.ready;
  assert.equal(reopened.form.elements.progress.value, '36');
  assert.equal(reopened.form.elements.note.value, '待补交的验证记录');
  assert.match(reopened.parts['[data-pwa-draft-message]'].textContent, /任务已更新/);
  assert.deepEqual(Array.from(restored.files(), item => item.name), ['validation.png']);
  assert.match(reopened.parts['[data-pwa-draft-files]'].textContent, /validation\.png/);
  reopened.parts['[data-pwa-draft-remove-files]'].dispatchEvent(new Event('click'));
  await drafts.flush();
  assert.equal(restored.files().length, 0);
  assert.equal(reopened.form.elements.note.value, '待补交的验证记录');
});

test('saves edits typed before hydration even if the dialog closes immediately', async () => {
  const {drafts, window} = device();
  const original = window.XTYFPwaLocal.owner;
  let release;
  const wait = new Promise(resolve => { release = resolve; });
  window.XTYFPwaLocal.owner = async () => { await wait; return original(); };
  const first = form();
  const draft = drafts.bind(first.form, config);
  first.fill('note', '先录入，随即关闭');
  draft.destroy();
  const reopened = form();
  const restored = drafts.bind(reopened.form, config);
  release();
  await restored.ready;
  assert.equal(reopened.form.elements.note.value, '先录入，随即关闭');
});

test('shared files confirm a durable write and submission clears only the submitted revisions', async () => {
  const {drafts, values} = device();
  const view = form();
  const draft = drafts.bind(view.form, config);
  await draft.ready;
  view.fill('note', '原草稿');
  assert.equal(await draft.attachFiles([picture('share.png')]), true);
  const revisions = await draft.submitted();
  assert.ok(values.has('task-progress/5:images'));
  values.set('task-progress/5', {revision: 'later-tab', fields: {note: '另一个标签页的修改'}});
  await draft.removeSubmitted(revisions);
  assert.equal(values.has('task-progress/5:images'), false);
  assert.equal(values.get('task-progress/5').fields.note, '另一个标签页的修改');
});

test('a save completing for the previous picture does not protect an invalid new selection', async () => {
  const {drafts, window} = device();
  const original = window.XTYFPwaLocal.put;
  let release;
  const wait = new Promise(resolve => { release = resolve; });
  window.XTYFPwaLocal.put = async (...args) => { await wait; return original(...args); };
  const view = form();
  const draft = drafts.bind(view.form, {...config, maxFiles: 1});
  await draft.ready;
  view.form.elements.files.files = [picture('valid.png')];
  view.form.elements.files.dispatchEvent(new Event('change'));
  view.form.elements.files.files = [picture('too-many-1.png'), picture('too-many-2.png')];
  view.form.elements.files.dispatchEvent(new Event('change'));
  release();
  await drafts.flush();
  assert.equal(view.form.isProtected, false);
  assert.match(view.parts['[data-pwa-draft-message]'].textContent, /超出草稿支持范围/);
});

test('account boundary erases the visible local picture and note', async () => {
  const {drafts, window} = device();
  const view = form();
  const draft = drafts.bind(view.form, config);
  await draft.ready;
  view.fill('note', '当前账号的内容');
  await draft.attachFiles([picture('current.png')]);
  window.dispatchEvent(new Event('xtyf:pwa-owner-changed'));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.form.elements.note.value, '当前账号的内容');
  window.XTYFPwaLocal.owner = async () => null;
  window.dispatchEvent(new Event('xtyf:pwa-owner-changed'));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.form.elements.note.value, '');
  assert.equal(draft.files().length, 0);
  assert.equal(await draft.attachFiles([picture('late.png')]), false);
});
