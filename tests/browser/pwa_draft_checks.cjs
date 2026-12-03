'use strict';
const assert = require('node:assert/strict');

module.exports = async function checkTaskProgressDraft({page, context, base, taskId}) {
  const progressPath = `/api/task/${taskId}/progress`;
  const note = 'PWA 合成草稿 · 断网时仍可补充进度和图片';
  const form = page.locator('#progress-form');
  const openTask = async () => {
    await page.waitForFunction(id => state.tasks.some(task => Number(task.id) === Number(id)), taskId);
    await page.evaluate(id => openTaskModal(id), taskId);
    await form.waitFor();
    await page.waitForFunction(() => document.getElementById('progress-form')?.hasAttribute('data-pwa-draft'));
  };
  await page.goto(`${base}/tasks`);
  await openTask();
  const encoded = await page.evaluate(() => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 24;
    canvas.getContext('2d').fillRect(0, 0, 24, 24);
    return canvas.toDataURL('image/png').split(',')[1];
  });
  await context.setOffline(true);
  try {
    await form.locator('[name=progress]').fill('31');
    await form.locator('[name=note]').fill(note);
    await form.locator('[name=files]').setInputFiles({
      name: 'offline-progress.png', mimeType: 'image/png', buffer: Buffer.from(encoded, 'base64'),
    });
    await page.evaluate(async () => { await XTYFDrafts.flush(); await XTYFPwaLocal.flush(); });
    await form.getByRole('button', {name: '提交进度记录'}).click();
    await form.locator('.form-message').filter({hasText: '网络连接中断'}).waitFor();
    assert.equal(await form.locator('[name=note]').inputValue(), note);
  } finally {
    await context.setOffline(false);
  }

  await page.reload();
  await openTask();
  assert.equal(await form.locator('[name=progress]').inputValue(), '31');
  assert.equal(await form.locator('[name=progress_slider]').inputValue(), '31');
  assert.equal(await form.locator('[name=note]').inputValue(), note);
  await form.getByText('已选图片：offline-progress.png').waitFor();
  const posted = page.waitForResponse(response => response.url().endsWith(progressPath) && response.request().method() === 'POST');
  await form.getByRole('button', {name: '提交进度记录'}).click();
  const response = await posted;
  assert.equal(response.status(), 200, await response.text());
  await form.waitFor({state: 'detached'});
  assert.deepEqual(await page.evaluate(id => Promise.all([
    XTYFPwaLocal.get('task-progress', String(id)),
    XTYFPwaLocal.get('task-progress', `${id}:images`),
  ]), taskId), [null, null]);
  const saved = await page.evaluate(async url => (await (await fetch(url)).json()).updates[0], progressPath);
  assert.equal(saved.note, note);
  assert.equal(saved.progress, 31);
  assert.equal(saved.images[0].name, 'offline-progress.png');
};
