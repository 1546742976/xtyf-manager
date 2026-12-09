function mountHall(page, signal) {
  const login = page.querySelector('#login');
  const hall = page.querySelector('#hall');
  const form = page.querySelector('#signin');
  const account = page.querySelector('#account');
  const password = page.querySelector('#password');
  const error = page.querySelector('#error');
  const sessionKey = 'xtyf.tavern.demo';
  const progressKey = sessionKey + '.quests';
  const questMarks = Object.freeze({ vision: '视', mechanics: '机', control: '控', publicity: '宣', hardware: '硬' });
  const offline = location.protocol === 'file:';
  let isInternalUser = false;
  if (integratedGuild) {
    login.hidden = true;
    hall.hidden = true;
  } else if (!offline) {
    page.querySelector('#account-actions').hidden = false;
    page.querySelector('#login-hint').hidden = true;
    setupAccountDialog(page, account, password, 'signup');
    setupAccountDialog(page, account, password, 'reset');
  }
  let currentRole = 'member';
  let quests = [
    { id: 'hearth', mark: questMarks.control, name: '给壁炉添柴', detail: '从后院搬来一捆干柴，堆在炉边。', coins: 5 },
    { id: 'cellar', mark: questMarks.vision, name: '清点地窖酒桶', detail: '数清地窖里的麦酒桶，记在账簿上。', coins: 8 },
    { id: 'letter', mark: questMarks.publicity, name: '送信到驿站', detail: '把盖着协会火漆的信送到北门驿站。', coins: 12 },
  ];
  const notices = page.querySelector('#notices');
  const pages = notices.querySelector('.notice-pages');
  let noticeRequest = 0;
  let noticeOpener;
  page.querySelectorAll('[data-read-notices]').forEach(button => button.addEventListener('click', async () => {
    noticeOpener = button;
    const request = ++noticeRequest;
    pages.textContent = '正在读取公告…';
    notices.showModal();
    notices.querySelector('h2').focus();
    try {
      const {items} = offline ? {items: []} : await guildRequest('announcements');
      if (request !== noticeRequest || !notices.open) return;
      pages.textContent = items.length ? '' : '暂无酒馆公告';
      for (const item of items) {
        const entry = document.createElement('details');
        const title = document.createElement('summary');
        const date = document.createElement('time');
        const body = document.createElement('p');
        const published = new Date(item.published * 1000);
        title.textContent = item.title;
        date.dateTime = published.toISOString();
        date.textContent = published.toLocaleDateString('zh-CN');
        body.textContent = item.content;
        entry.open = !pages.childElementCount;
        entry.append(title, date, body);
        pages.append(entry);
      }
    } catch (problem) {
      if (request === noticeRequest) pages.textContent = problem.message;
    }
  }));
  notices.querySelector('button').addEventListener('click', () => notices.close());
  bindBackdropDismiss(notices, () => true, () => notices.close());
  notices.addEventListener('close', () => { noticeRequest++; noticeOpener?.focus(); });
  const board = page.querySelector('#board');
  const showInstall = window.XTYFPWA?.mountGuildInstallHint(board.querySelector('[data-guild-install]'), signal);
  let boardLift = null;
  let boardCommand = 0;
  const entries = page.querySelector('#entries');
  const boardTitle = page.querySelector('#board-title');
  const speech = page.querySelector('#speech');
  const conversation = page.querySelector('.conversation');
  const take = page.querySelector('#take');
  const turnIn = page.querySelector('#turn-in');
  const sharedPicture = integratedGuild ? window.XTYFPwaShare : null;
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const greeting = '冒险家，今天是来领份差事，还是来交差？';
  const finished = '今天的差事都办妥了。';
  let progress = {};
  let signedIn = false;

  // Some browsers disable storage for locally opened files.
  try {
    signedIn = offline && sessionStorage.getItem(sessionKey) === 'guest';
    if (signedIn) progress = JSON.parse(sessionStorage.getItem(progressKey)) || {};
  } catch {}

  function allDone() {
    return quests.length > 0 && quests.every(quest => progress[quest.id] === 'done');
  }

  function saveProgress() {
    try {
      if (signedIn) sessionStorage.setItem(progressKey, JSON.stringify(progress));
      else sessionStorage.removeItem(progressKey);
    } catch {}
  }

  async function animate(element, frames, options) {
    if (reduceMotion.matches) return;
    const animation = element.animate(frames, options);
    await animation.finished;
  }

  async function arrive() {
    if (!integratedGuild) {
      login.inert = true;
      await animate(login.querySelector('.register'), [{ opacity: 1 }, { opacity: 0 }], 150);
    }
    setSession(true);
    showPage();
    login.inert = false;
    hall.inert = true;
    playArrivalDoors();
    await Promise.all([
      animate(hall.querySelector('.wide-shot'), [{ transform: 'scale(1)' }, { transform: 'scale(1.65)' }], 1050),
      animate(hall.querySelector('.close-shot'), [{ opacity: 0 }, { opacity: 0, offset: .28 }, { opacity: 1 }], 1050),
      animate(conversation, [{ opacity: 0 }, { opacity: 0, offset: .66 }, { opacity: 1 }], 1050),
    ]);
    hall.inert = false;
    page.querySelector('#hall-title').focus({ preventScroll: true });
  }

  const delivery = page.querySelector('#delivery');
  const sendDelivery = page.querySelector('#send-delivery');
  const contractClose = page.querySelector('#contract-close');
  const contractReviewNote = page.querySelector('#contract-review-note');
  const acceptsPicture = file => ['image/jpeg','image/png','image/webp'].includes(file.type);
  const pictureLimit = 5 * 1024 * 1024;
  let deliveryDraft;
  delivery.addEventListener('submit', async event => {
    event.preventDefault();
    if (delivery.inert || delivery.hidden || currentRole === 'reader') return;
    const quest = inspectedQuest;
    const draft = deliveryDraft;
    const {picture, note} = delivery.elements;
    const message = contractStatus;
    const file = draft ? draft.files()[0] : picture.files[0];
    if (!note.value.trim()) { message.textContent = '请填写完成备注'; note.focus(); return; }
    if (!file || !acceptsPicture(file) || file.size > pictureLimit) {
      message.textContent = '请选择 5 MB 以内的 JPG、PNG 或 WebP 图片';
      return;
    }
    delivery.inert = sendDelivery.disabled = contractBusy = true;
    contractClose.hidden = true;
    message.textContent = '正在提交…';
    try {
      const revisions = await draft?.submitted();
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error('读取图片失败，请重新选择'));
        reader.readAsDataURL(file);
      });
      const receipt = { id: quest.id, action: 'deliver', note: note.value.trim(), image: dataUrl.split(',')[1] };
      if (offline) {
        const preview = new Image();
        preview.src = dataUrl;
        await preview.decode();
      } else {
        await guildRequest('action', receipt);
      }
      progress[quest.id] = offline ? 'done' : 'submitted';
      if (offline) saveProgress();
      await draft?.removeSubmitted(revisions).catch(() => {});
    } catch (problem) {
      message.textContent = problem.message || '提交失败，请重试';
      delivery.inert = sendDelivery.disabled = contractBusy = false;
      contractClose.hidden = false;
      return;
    }
    delivery.hidden = sendDelivery.hidden = contractReviewNote.hidden = true;
    message.textContent = offline ? '任务已交付' : '已提交审核，审核通过后发放铜币';
    if (page.isConnected) playCue('receipt');
    await pause(3000);
    message.textContent = '';
    await sealContract();
    await closeBoard();
    if (page.isConnected && signedIn) {
      speech.textContent = offline
        ? keeperReply('deliver') + ` 报酬 · ${quest.coins} 枚铜币。${allDone() ? finished : ''}`
        : keeperReply('deliver') + ` 交付材料已提交审核，审核通过后发放 ${quest.coins} 枚铜币。`;
    }
  });

  const contract = page.querySelector('#contract');
  const sign = page.querySelector('#sign');
  let contractBusy = false;
  const contractStatus = page.querySelector('#contract-status');
  let inspectedQuest;

  function remainingSlots(quest) {
    return Math.max(0, (quest.capacity ?? 1) - (quest.claimed ?? 0));
  }

  function inspectContract(quest, delivering) {
    inspectedQuest = quest;
    contract.classList.toggle('hand-in', delivering);
    deliveryDraft?.destroy();
    delivery.reset();
    delivery.hidden = sendDelivery.hidden = !delivering || currentRole === 'reader';
    delivery.inert = sendDelivery.disabled = false;
    deliveryDraft = delivery.hidden ? null : window.XTYFDrafts?.bind(delivery, {
      collection: 'tavern-delivery', key: String(quest.id), fields: ['note'], fileField: 'picture',
      maxFiles: 1, maxBytes: pictureLimit, accepts: acceptsPicture, title: quest.name,
    });
    contract.classList.remove('folding','sealed','departing');
    contract.querySelector('.signature').hidden = true;
    contractStatus.classList.remove('visually-hidden');
    page.querySelector('#scroll-kind').textContent = delivering ? '协会交付回执' : '协会委托书';
    page.querySelector('#contract-title').textContent = quest.name;
    page.querySelector('#contract-detail').textContent = quest.detail;
    page.querySelector('#contract-reward').textContent = `委托报酬 · ${quest.coins} 铜币`;
    window.XTYFPwaFavorites?.bindSave(
      page.querySelector('#contract-save-offline'),
      page.querySelector('#contract-offline-status'),
      {kind: 'quest', id: quest.id, title: quest.name, detail: quest.detail}
    );
    if (delivering && quest.review_status === 'rejected' && quest.review_note) {
      contractReviewNote.textContent = `上次交付未通过审核：${quest.review_note}（请修改后重新提交）`;
      contractReviewNote.hidden = false;
    } else {
      contractReviewNote.textContent = '';
      contractReviewNote.hidden = true;
    }
    contract.querySelector('.wax').hidden = true;
    contractStatus.textContent = currentRole === 'reader' ? '只读账号可查阅委托。' : '';
    contractBusy = false;
    contractClose.hidden = false;
    const full = remainingSlots(quest) === 0;
    sign.disabled = full;
    if (!delivering) {
      page.querySelector('#contract-reward').append(' · 剩余 ' + remainingSlots(quest) + ' 个名额');
      if (full) contractStatus.textContent = '任务名额已满';
    }
    sign.hidden = delivering || full || currentRole === 'reader';
    contract.showModal();
    playCue('open');
    page.querySelector('#contract-title').focus({preventScroll:true});
    contract.querySelector('.scroll-writing').scrollTop = 0;
  }

  async function attachSharedPicture(quest, file) {
    if (!signedIn || currentRole === 'reader' || progress[quest.id] !== 'taken' || contractBusy) return false;
    if (!contract.open || inspectedQuest.id !== quest.id || delivery.hidden) inspectContract(quest, true);
    const draft = deliveryDraft;
    if (!draft) return false;
    await draft.ready;
    if (deliveryDraft !== draft || !contract.open) return false;
    if (draft.files().length && !window.confirm('用分享进来的图片替换草稿中的图片？')) return false;
    return draft.attachFiles([file]);
  }

  function bindBackdropDismiss(dialog, canClose, onClose) {
    let pointerDownOutside = false;
    const isOutside = event => {
      if (event.target !== dialog) return false;
      const rect = dialog.getBoundingClientRect();
      return event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom;
    };
    dialog.addEventListener('pointerdown', event => {
      pointerDownOutside = event.button === 0 && isOutside(event);
    });
    dialog.addEventListener('click', event => {
      const dismiss = pointerDownOutside && isOutside(event);
      pointerDownOutside = false;
      if (dismiss && canClose()) onClose();
    });
  }

  contractClose.addEventListener('click', () => {
    if (!contractBusy) contract.close();
  });
  bindBackdropDismiss(contract, () => !contractBusy, () => contract.close());
  contract.addEventListener('cancel', event => { if (contractBusy) event.preventDefault(); });
  contract.addEventListener('close', () => {
    if (contract.open) return;
    deliveryDraft?.destroy();
    deliveryDraft = null;
  });
  signal?.addEventListener('abort', () => deliveryDraft?.destroy(), {once: true});
  function drawSignature(nickname) {
    const signature = contract.querySelector('.signature');
    let hash = 2166136261;
    for (const char of nickname) hash = Math.imul(hash ^ char.codePointAt(0), 16777619) >>> 0;
    const curl = 5 + hash % 12;
    const tip = 6 + (hash >>> 8) % 11;
    const height = 2 + (hash >>> 16) % 10;
    const flourish = `M2 29 Q18 ${height} 27 19 C${30+curl} 34 9 34 19 18 S46 ${height} 53 18 Q69 34 80 12 Q${80-tip} 28 73 22 Q69 16 80 4`;
    for (const path of signature.querySelectorAll('path')) path.setAttribute('d', flourish);
    signature.querySelector('span').textContent = nickname;
    signature.classList.toggle('long-name', Array.from(nickname).length > 12);
    signature.hidden = false;
  }

  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  sign.addEventListener('click', async () => {
    if (sign.disabled || currentRole === 'reader') return;
    const quest = inspectedQuest;
    sign.disabled = contractBusy = true;
    contractClose.hidden = true;
    let nickname = 'guest';
    try {
      if (!offline) nickname = (await guildRequest('action', { id: quest.id, action: 'take' })).nickname;
    } catch (problem) {
      contractBusy = false;
      contractClose.hidden = false;
      if (problem.status === 409) {
        contract.close();
        await openBoard(false);
        return;
      }
      sign.disabled = [401,403].includes(problem.status);
      contractStatus.textContent = problem.message;
      return;
    }
    progress[quest.id] = 'taken';
    if (offline) saveProgress();
    page.querySelector('#scroll-kind').textContent = '协会委托契约';
    contractStatus.textContent = '契约已签订，委托已领取。';
    contractStatus.classList.add('visually-hidden');
    sign.hidden = true;
    drawSignature(nickname);
    if (page.isConnected) playCue('ink');
    await Promise.all(contract.querySelector('.signature').getAnimations({subtree:true}).map(effect => effect.finished));
    await pause(3000);
    await sealContract();
    await closeBoard();
    if (page.isConnected && signedIn) speech.textContent = `「${quest.name}」` + keeperReply('take');
  });

  async function sealContract() {
    contract.classList.add('folding');
    if (page.isConnected) playCue('fold');
    await Promise.all(contract.querySelector('.scroll-sheet').getAnimations({subtree:true}).map(effect => effect.finished));
    contract.classList.add('sealed');
    if (page.isConnected) playCue('seal');
    contract.querySelector('.wax').hidden = false;
    await pause(950);
    contract.classList.add('departing');
    await Promise.all(contract.getAnimations().map(effect => effect.finished));
    contract.close();
  }

  async function openBoard(delivering) {
    const opening = ++boardCommand;
    if (!offline) {
      try {
        const result = await guildRequest('quests');
        if (!signedIn || signal.aborted || opening !== boardCommand) return;
        currentRole = result.role;
        quests = result.quests;
        progress = Object.fromEntries(quests.map(q => [q.id, q.status]));
      } catch (problem) {
        if (opening === boardCommand) reportProblem(problem);
        return;
      }
    }
    let incoming = delivering && sharedPicture ? await sharedPicture.pending() : null;
    if (!page.isConnected || !signedIn || opening !== boardCommand) return;
    boardTitle.textContent = delivering ? '交付任务' : '领取任务';
    entries.replaceChildren();
    const available = delivering
      ? quests.filter(quest => progress[quest.id] === 'taken')
      : [
          ...quests.filter(quest => !progress[quest.id] && remainingSlots(quest) > 0),
          ...quests.filter(quest => !progress[quest.id] && remainingSlots(quest) === 0),
        ];
    let sharingBusy = false;
    const shareNotice = document.createElement('section');
    shareNotice.className = 'empty';
    const shareStatus = document.createElement('p');
    shareStatus.setAttribute('role', 'status');
    async function removeIncoming() {
      await sharedPicture.remove(incoming);
      incoming = null;
      shareNotice.remove();
    }
    if (incoming) {
      const instruction = currentRole === 'reader' ? '只读账号可移除图片。' : '选择委托，将图片添加到交付草稿。';
      shareStatus.textContent = `已收到「${incoming.file.name}」。${instruction}`;
      const discard = document.createElement('button');
      discard.type = 'button';
      discard.textContent = '移除分享图片';
      discard.addEventListener('click', async () => {
        if (sharingBusy) return;
        sharingBusy = discard.disabled = true;
        try { await removeIncoming(); }
        catch { shareStatus.textContent = '暂时无法移除分享图片，请重试。'; }
        finally { sharingBusy = discard.disabled = false; }
      });
      shareNotice.append(shareStatus, discard);
      entries.append(shareNotice);
    }
    for (const quest of available) {
      const plank = document.createElement('button');
      plank.type = 'button';
      plank.className = 'quest title-plank';
      plank.setAttribute('aria-haspopup', 'dialog');
      const mark = document.createElement('span');
      mark.className = 'illuminated';
      mark.textContent = quest.mark;
      const titleSpan = document.createElement('span');
      titleSpan.className = 'plank-title';
      titleSpan.textContent = quest.name;
      const metaSpan = document.createElement('span');
      metaSpan.className = 'plank-meta';
      const slots = remainingSlots(quest);
      metaSpan.textContent = delivering
        ? (quest.review_status === 'rejected' ? `${quest.coins} 铜币 · 已打回，待重交` : `${quest.coins} 铜币 · 待交付`)
        : slots > 0
          ? `${quest.coins} 铜币 · 余 ${slots}/${quest.capacity ?? 1}`
          : `${quest.coins} 铜币 · 已满额`;
      plank.append(mark, titleSpan, metaSpan);
      plank.addEventListener('click', async () => {
        if (!incoming || currentRole === 'reader') { inspectContract(quest, delivering); return; }
        if (sharingBusy) return;
        sharingBusy = true;
        try {
          const current = await sharedPicture.pending();
          if (!board.open || !shareNotice.isConnected) return;
          if (!current || current.id !== incoming.id || current.owner !== incoming.owner) {
            incoming = null;
            shareNotice.remove();
            inspectContract(quest, delivering);
            return;
          }
          if (await attachSharedPicture(quest, current.file)) {
            try { await removeIncoming(); }
            catch { contractStatus.textContent = '图片已加入草稿，可在任务板移除暂存的图片。'; }
          }
        } catch { shareStatus.textContent = '无法读取分享图片，请重试。'; }
        finally { sharingBusy = false; }
      });
      entries.append(plank);
    }
    if (!available.length) {
      const empty = document.createElement('div');
      empty.className = 'empty';
      const message = document.createElement('p');
      const pendingReviewCount = quests.filter(quest => progress[quest.id] === 'submitted').length;
      message.textContent = !quests.length
        ? '暂无委托，等待管理员发布。'
        : allDone()
          ? finished
          : delivering
            ? (pendingReviewCount ? '已提交的交付正在等待审核，通过后将自动发放铜币。' : '你还没接差事。')
            : '暂无可领取的委托。';
      empty.append(message);
      const canSwap = delivering
        ? quests.some(q => !progress[q.id] && remainingSlots(q) > 0)
        : quests.some(q => progress[q.id] === 'taken');
      if (canSwap) {
        const swap = document.createElement('button');
        swap.type = 'button';
        swap.textContent = delivering ? '去领取' : '去交付';
        swap.addEventListener('click', () => openBoard(!delivering));
        empty.append(swap);
      }
      entries.append(empty);
    }
    showInstall?.(!delivering);
    if (!board.open) {
      board.showModal();
      hall.classList.add('board-raised');
      if (!reduceMotion.matches) {
        boardLift = board.animate(
          [{ transform: 'translateY(calc(100% + var(--board-bottom)))' }, { transform: 'translateY(0)' }],
          { duration: 400, easing: 'cubic-bezier(.22,.68,.24,1)' }
        );
      }
    }
    boardTitle.focus({ preventScroll: true });
  }

  async function closeBoard() {
    if (!board.open || board.inert) return;
    boardCommand++;
    board.inert = true;
    hall.classList.remove('board-raised');
    if (boardLift) {
      if (!reduceMotion.matches) {
        boardLift.reverse();
        await boardLift.finished;
      }
      boardLift.cancel();
      boardLift = null;
    }
    board.close();
    board.inert = false;
  }

  take.addEventListener('click', () => openBoard(false));
  turnIn.addEventListener('click', () => openBoard(true));
  page.querySelector('#lower').addEventListener('click', closeBoard);
  bindBackdropDismiss(board, () => !contract.open && !board.inert, closeBoard);
  board.addEventListener('cancel', event => {
    event.preventDefault();
    closeBoard();
  });

  function setSession(active) {
    signedIn = active;
    if (!offline) return;
    try {
      if (active) sessionStorage.setItem(sessionKey, 'guest');
      else sessionStorage.removeItem(sessionKey);
    } catch {}
  }

  function showPage(moveFocus = false) {
    if (integratedGuild && !signedIn) {
      location.assign('/login?portal=association');
      return;
    }
    const route = signedIn ? '#/home' : '#/login';
    if (!page.isConnected) return;
    if (location.hash !== route) history.replaceState(null, '', route);
    login.hidden = signedIn || integratedGuild;
    hall.hidden = !signedIn;
    syncTavernChrome();
    document.title = (signedIn ? '酒馆吧台' : '登录') + ' · 巡天御风冒险家协会';
    if (moveFocus) (signedIn ? page.querySelector('#hall-title') : account).focus();
  }

  form.addEventListener('input', () => {
    error.textContent = '';
    password.removeAttribute('aria-describedby');
  });

  function reportProblem(problem) {
    if (problem.status === 401) {
      setSession(false);
      stopGuildSounds();
      if (integratedGuild) {
        location.assign('/login?portal=association');
        return;
      }
      showPage(true);
    }
    (signedIn ? speech : error).textContent = problem.message;
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (login.inert || signedIn) return;
    if (!offline) {
      form.inert = true;
      try {
        const result = await guildRequest('login', {
          name: account.value, password: password.value, next: new URLSearchParams(location.search).get('next')
        });
        if (result.redirect && result.redirect !== '/association/') { location.assign(result.redirect); return; }
        currentRole = result.role;
      }
      catch (problem) { error.textContent = problem.message; return; }
      finally { form.inert = false; }
    } else if (account.value.trim() !== 'guest' || password.value !== 'tavern') {
      error.textContent = '账号或密码有误，请重新输入。';
      password.setAttribute('aria-describedby', 'error');
      password.focus();
      password.select();
      return;
    }
    form.reset();
    error.textContent = '';
    speech.textContent = greeting;
    startGuildMusic();
    arrive();
  });

  const offlineLogout = page.querySelector('#logout, [data-action="logout"]');
  if (offlineLogout && !integratedGuild) {
    offlineLogout.addEventListener('click', async () => {
      if (!offline) {
        try { await guildRequest('logout', {}); }
        catch (problem) { reportProblem(problem); return; }
      }
      stopGuildSounds();
      theme.currentTime = 0;
      setSession(false);
      progress = {};
      if (offline) saveProgress();
      showPage(true);
    });
  }
  window.addEventListener('hashchange', () => showPage(), {signal});
  speech.textContent = allDone() ? finished : greeting;
  async function initializeHall() {
    if (!offline) {
      try {
        const [me, meta] = await Promise.all([
          guildRequest('me'),
          integratedGuild ? guildRequest('session-meta').catch(() => null) : Promise.resolve(null),
        ]);
        currentRole = me.role;
        isInternalUser = meta?.account_type === 'internal';
        signedIn = true;
      }
      catch (problem) { if (problem.status !== 401) error.textContent = problem.message; }
    }
    if (signedIn && location.hash === '#arrive') await arrive();
    else showPage();
    if (page.isConnected && signedIn) {
      window.XTYFPwaFavorites?.showLink(page.querySelector('#tavern-offline-favorites'));
      startGuildMusic();
      if (sharedPicture) {
        const arrival = sharedPicture.arrival();
        const incoming = await sharedPicture.pending();
        if (!page.isConnected || !signedIn) return;
        if (arrival.message) speech.textContent = arrival.message;
        else if (incoming) speech.textContent = '收到一张分享图片，可以在交付任务时添加到草稿。';
        else if (arrival.id) speech.textContent = '这张分享图片已处理或已过期。';
        if (incoming && arrival.id === incoming.id) {
          await openBoard(true);
          return;
        }
      }
      const url = new URL(location.href);
      const view = url.searchParams.get('view');
      if (integratedGuild && (view === 'commissions' || view === 'deliveries')) {
        url.searchParams.delete('view');
        history.replaceState(history.state, '', url);
        await openBoard(view === 'deliveries');
      }
    }
  }
  initializeHall();
}

function setupAccountDialog(page, account, password, id) {
  const signup = id === 'signup';
  const action = signup ? 'register' : 'password-reset';
  const dialog = page.querySelector(`#${id}`);
  const form = page.querySelector(`#${id}-form`);
  const send = page.querySelector(`#send-${id}-code`);
  const feedback = page.querySelector(`#${id}-status`);
  const success = page.querySelector('#signup-success');
  const opener = page.querySelector(`#open-${id}`);
  const {student, email, code} = form.elements;
  if (!signup && integratedGuild) {
    student.parentElement.firstChild.textContent = '登录账号';
    student.removeAttribute('pattern');
    student.inputMode = 'text';
    student.maxLength = 64;
    form.elements.password.removeAttribute('pattern');
    form.elements.password.maxLength = 1024;
    form.elements.password.parentElement.firstChild.textContent = '新密码（至少 8 位）';
  }
  const codeField = page.querySelector('#signup-code-field');
  const submit = form.querySelector('[type="submit"]');
  function setCodeVisible(visible) {
    codeField.hidden = code.disabled = submit.disabled = !visible;
    code.value = '';
    send.textContent = visible ? '重新发送验证码' : '发送验证码';
    send.setAttribute('aria-expanded', String(visible));
  }
  if (signup) {
    for (const field of [student, email]) {
      field.addEventListener('input', () => {
        setCodeVisible(false);
        feedback.textContent = '';
      });
    }
  }
  opener.addEventListener('click', () => {
    feedback.textContent = '';
    success.textContent = '';
    if (!signup && (integratedGuild || /^[0-9]{9}$/.test(account.value))) student.value = account.value;
    dialog.showModal();
  });
  page.querySelector(`#close-${id}`).addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => {
    if (form.inert) event.preventDefault();
  });
  async function request(action, data, done) {
    if (form.inert) return;
    form.inert = true;
    feedback.textContent = action.endsWith('/code') ? '正在发送验证码…' : '正在提交…';
    try {
      const result = await guildRequest(action, data);
      form.inert = false;
      done(result);
    } catch (problem) {
      feedback.textContent = problem.message;
    } finally {
      form.inert = false;
    }
  }
  send.addEventListener('click', () => {
    if (!student.reportValidity() || (signup && !email.reportValidity())) return;
    const data = {student: student.value};
    if (signup) data.email = email.value;
    request(action + '/code', data, () => {
      if (signup) setCodeVisible(true);
      feedback.textContent = signup ? '验证码已发送，请查收邮件。' :
        '如该学号已绑定邮箱，请查收验证码。若未收到，可在 60 秒后重试。';
      code.focus();
    });
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (signup && code.disabled) return;
    request(action, Object.fromEntries(new FormData(form)), result => {
      form.reset();
      if (signup) setCodeVisible(false);
      dialog.close();
      page.querySelector('#error').textContent = '';
      account.value = result.name;
      password.value = '';
      success.textContent = signup ? '注册成功，请输入密码登录。' : '密码已重置，请使用新密码登录。';
      password.focus();
    });
  });
}
