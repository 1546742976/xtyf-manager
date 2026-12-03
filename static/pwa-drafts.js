(() => {
  'use strict';

  const pending = new Set();
  function track(operation) {
    pending.add(operation);
    const remove = () => pending.delete(operation);
    operation.then(remove, remove);
    return operation;
  }

  function bind(form, {collection, key, fields, fileField, maxFiles, maxBytes, accepts, version, title, onRestore}) {
    const store = window.XTYFPwaLocal;
    const controls = form.querySelector('[data-pwa-draft-controls]');
    if (!store || !controls) return null;

    const message = controls.querySelector('[data-pwa-draft-message]');
    const fileSummary = controls.querySelector('[data-pwa-draft-files]');
    const discard = controls.querySelector('[data-pwa-draft-discard]');
    const removeFiles = controls.querySelector('[data-pwa-draft-remove-files]');
    const fileInput = form.elements[fileField];
    const required = fileInput.required;
    const baseline = Object.fromEntries(fields.map(name => [name, form.elements[name].value]));
    const changedFields = new Map();
    const text = {key, savedRevision: null, operation: null, durable: true};
    const images = {key: `${key}:images`, savedRevision: null, operation: null, durable: true};
    const listeners = new AbortController();
    const options = {signal: listeners.signal};
    let selected = [];
    let selectedChanged = false;
    let loaded = false;
    let owner;
    let closed = false;
    let owned = false;
    let invalidated = false;

    const validFiles = files => files.length <= maxFiles && files.every(file =>
      file instanceof Blob && typeof file.name === 'string' && file.size > 0 && file.size <= maxBytes && (!accepts || accepts(file)));

    function changedValues() {
      return Object.fromEntries(fields.map(name => [name, form.elements[name].value])
        .filter(([name, value]) => value !== baseline[name]));
    }

    function render(status = '') {
      form.toggleAttribute('data-pwa-draft', owned && !closed && text.durable && images.durable);
      fileInput.required = required && !selected.length;
      fileSummary.textContent = selected.length && !fileInput.files.length ? `已选图片：${selected.map(file => file.name).join('、')}` : '';
      message.textContent = status;
      removeFiles.hidden = !selected.length;
      discard.hidden = !selected.length && !Object.keys(changedValues()).length && !text.savedRevision && !images.savedRevision;
      controls.hidden = !status && !selected.length && discard.hidden;
    }

    function save(part, value) {
      if (!owned || invalidated) return Promise.resolve(false);
      part.durable = false;
      form.removeAttribute('data-pwa-draft');
      const revision = `${Date.now()}-${crypto.randomUUID?.() || Math.random().toString(36).slice(2)}`;
      const operation = track(store.put(collection, part.key, {revision, version, title, ...value}).then(saved => {
        if (saved === false) throw new Error('Draft storage is unavailable');
        part.savedRevision = revision;
        if (part.operation === operation) {
          part.durable = true;
          if (!closed) render(text.durable && images.durable ? '已暂存本机草稿' : message.textContent);
        }
        return true;
      }).catch(() => {
        if (!closed && part.operation === operation) render('未能保存本机草稿，请先保留此页面');
        return false;
      }));
      part.operation = operation;
      return operation;
    }

    function saveImages() {
      if (!validFiles(selected)) {
        images.durable = false;
        // A previous selection may still be writing. It cannot protect the new one.
        images.operation = images.operation?.then(() => false);
        if (!closed) render('这次选取的图片超出草稿支持范围，请检查格式、张数和大小');
        return Promise.resolve(false);
      }
      return save(images, {files: selected});
    }

    function selectedFromInput() {
      selectedChanged = true;
      selected = Array.from(fileInput.files);
      render();
      if (loaded) saveImages();
    }

    function reset() {
      for (const name of fields) form.elements[name].value = baseline[name];
      fileInput.value = '';
      selected = [];
      onRestore?.();
    }

    function destroy() {
      closed = true;
      listeners.abort();
      form.removeAttribute('data-pwa-draft');
      fileInput.required = required;
      controls.hidden = true;
    }

    form.addEventListener('input', event => {
      const name = event.target.name;
      if (!fields.includes(name)) return;
      changedFields.set(name, form.elements[name].value);
      if (loaded) save(text, {fields: changedValues()});
    }, options);
    fileInput.addEventListener('change', selectedFromInput, options);
    removeFiles.addEventListener('click', () => {
      fileInput.value = '';
      selectedFromInput();
    }, options);
    window.addEventListener('xtyf:pwa-owner-changed', async () => {
      if (!owner || await store.owner().catch(() => null) === owner || closed) return;
      invalidated = true;
      reset();
      destroy();
    }, options);

    const previousWork = [...pending];
    const ready = track((async () => {
      try {
        await Promise.allSettled(previousWork);
        owner = await store.owner();
        if (!owner || invalidated) return;
        const [savedText, savedImages] = await Promise.all([store.get(collection, text.key), store.get(collection, images.key)]);
        if (invalidated) return;
        text.savedRevision = savedText?.revision || null;
        images.savedRevision = savedImages?.revision || null;
        const restored = Object.fromEntries(fields.map(name => [name, changedFields.has(name)
          ? changedFields.get(name) : savedText?.fields?.[name]])
          .filter(([name, value]) => typeof value === 'string' && value !== baseline[name]));
        if (!selectedChanged && Array.isArray(savedImages?.files) && validFiles(savedImages.files)) selected = savedImages.files;
        owned = true;
        loaded = true;
        if (!closed) {
          for (const [name, value] of Object.entries(restored)) form.elements[name].value = value;
          onRestore?.();
          const hadContents = Object.keys(restored).length || selected.length;
          const versionChanged = [savedText, savedImages].some(draft => draft && draft.version !== version && version !== undefined);
          render(hadContents ? (versionChanged ? '已恢复本机草稿。任务已更新，提交前请核对进度。' : '已恢复本机草稿') : '');
        }
        await Promise.all([
          changedFields.size ? save(text, {fields: restored}) : null,
          selectedChanged ? saveImages() : null,
        ]);
      } catch {
        if (!closed) render('暂时无法读取本机草稿');
      }
    })());

    async function submitted() {
      await ready;
      await Promise.all([text.operation, images.operation]);
      return [text.savedRevision, images.savedRevision];
    }

    function removeSubmitted(revisions) {
      return Promise.all([text, images].map(async (part, index) => {
        const revision = revisions[index];
        if (!revision) return;
        const removed = await store.removeIf(collection, part.key, revision);
        if (removed && part.savedRevision === revision) part.savedRevision = null;
      }));
    }

    discard.addEventListener('click', async () => {
      discard.disabled = true;
      form.inert = true;
      const revisions = await submitted();
      if (closed) return;
      try {
        await removeSubmitted(revisions);
        if (closed) return;
        reset();
        text.durable = images.durable = true;
        render('已清空当前输入');
      } catch {
        if (!closed) render('暂时无法清除本机草稿');
      } finally {
        if (!closed) form.inert = discard.disabled = false;
      }
    }, options);

    return {
      ready, submitted, removeSubmitted, destroy,
      files: () => selected,
      async attachFiles(files) {
        await ready;
        if (closed || !owned || !validFiles(files)) return false;
        fileInput.value = '';
        selected = files;
        render();
        return saveImages();
      },
    };
  }

  window.XTYFDrafts = {
    bind,
    async flush() {
      while (pending.size) await Promise.allSettled(pending);
    },
  };
})();
