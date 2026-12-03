/* Present a locally received image to the signed-in adventurer. */
(() => {
  'use strict';
  const collection = 'tavern-incoming-shares';
  const parameter = 'shared-picture';
  const messages = Object.freeze({
    format: '请从相册分享一张 JPG、PNG 或 WebP 图片。',
    size: '分享的图片超过 5 MB，请压缩后重试。',
    storage: '图片暂存失败，请打开交付单重新选择照片。',
    session: '请先登录酒馆，然后从相册重新分享。',
    unavailable: '当前环境无法接收系统分享，可在交付单里选择图片。',
    pending: '还有一张分享图片待处理。请先将它添加到委托，或移除后重新分享。',
  });

  function arrival() {
    const url = new URL(location.href);
    const code = url.searchParams.get(parameter);
    if (code === null) return {id: null, message: ''};
    url.searchParams.delete(parameter);
    history.replaceState(history.state, '', url);
    return {
      id: /^[0-9a-f-]{36}$/.test(code) ? code : null,
      message: Object.hasOwn(messages, code) ? messages[code] : '',
    };
  }

  async function pending() {
    const store = globalThis.XTYFPwaLocal;
    try {
      const owner = await store?.owner();
      if (!owner) return null;
      const shares = await store.list(collection, owner);
      for (const {key, value} of shares) {
        if (value?.expiresAt > Date.now() && value.file instanceof File) return {id: key, file: value.file, owner};
        await store.remove(collection, key, owner);
      }
    } catch { /* The existing file picker remains available. */ }
    return null;
  }

  async function remove(item) {
    await globalThis.XTYFPwaLocal.remove(collection, item.id, item.owner);
  }

  globalThis.XTYFPwaShare = Object.freeze({arrival, pending, remove});
})();
