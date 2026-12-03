function mountProfile(page, signal) {
  const content = page.querySelector('#profile-content');
  const notice = page.querySelector('#notice');
  const form = page.querySelector('#profile-form');
  const emailForm = page.querySelector('#email-form');
  const edit = page.querySelector('#edit');
  const editEmail = page.querySelector('#edit-email');
  const sendEmailCodeBtn = page.querySelector('#send-email-code');
  const emailStatus = page.querySelector('#email-status');
  const emailHint = page.querySelector('#email-hint');
  const managerAccountLink = page.querySelector('#manager-account-link');
  const roles = { admin: '管理员', member: '成员', reader: '只读' };
  let profile;

  function drawList(selector, rows, format, empty) {
    const list = page.querySelector(selector);
    list.replaceChildren();
    const items = rows.length ? rows.map(format) : [empty];
    for (const item of items) {
      const li = document.createElement('li');
      li.textContent = item;
      list.append(li);
    }
  }

  function render(data) {
    profile = data;
    page.querySelector('#display-name').textContent = data.nickname;
    const kindLabel = data.account_type === 'internal' ? ' · 内部成员' : '';
    page.querySelector('#identity').textContent = `账号 ${data.name} · ${roles[data.role] || data.role}${kindLabel}`;
    page.querySelector('#meta-real-name').textContent = data.real_name || '未填写';
    page.querySelector('#meta-student-id').textContent = data.student_id || '未填写';
    page.querySelector('#meta-email').textContent = data.email || '未绑定';
    page.querySelector('#current-email-text').textContent = data.email || '未绑定';

    const badge = page.querySelector('#meta-email-badge');
    if (data.email) {
      badge.hidden = false;
      badge.textContent = data.email_verified ? '已验证' : '待验证';
      badge.classList.toggle('is-verified', Boolean(data.email_verified));
      badge.classList.toggle('is-pending', !data.email_verified);
    } else {
      badge.hidden = true;
    }

    if (data.account_type === 'internal') {
      emailHint.textContent = '内部成员在此换绑邮箱并验证后，将同步更新内部工作台登录及提醒邮箱。';
      managerAccountLink.hidden = false;
      if (data.account_url) {
        managerAccountLink.querySelector('a').setAttribute('href', data.account_url);
      }
    } else if (data.dev_auth_bypass) {
      emailHint.textContent = '开发调试模式已开启：可点击「发送换绑验证码」在下方回显调试验证码，也可留空直接确认换绑。';
      managerAccountLink.hidden = true;
    } else {
      emailHint.textContent = '向新邮箱发送 6 位验证码并确认后完成换绑，换绑后可使用新邮箱登录和找回密码。';
      managerAccountLink.hidden = true;
    }

    emailForm.elements.code.required = !(data.account_type === 'external' && data.dev_auth_bypass);
    page.querySelector('#intro').textContent = data.bio;
    page.querySelector('#balance').textContent = `余额 · ${data.balance} 铜币`;
    drawList('#tasks', data.tasks, q => {
      if (q.status === 'done') return `【${q.mark}】${q.name} · 已通过（+${q.coins} 铜币）`;
      if (q.status === 'submitted') return `【${q.mark}】${q.name} · 待审核（通过后发放 ${q.coins} 铜币）`;
      if (q.review_status === 'rejected') return `【${q.mark}】${q.name} · 已打回待重交（${q.review_note || '请修改后重新提交'}）`;
      return `【${q.mark}】${q.name} · 进行中`;
    }, '还没有领取任务。');
    drawList('#orders', data.orders, describeGuildRedemption, '还没有兑换记录。');
    content.hidden = false;
  }

  function toggleEmail(open, moveFocus = true) {
    emailForm.hidden = !open;
    editEmail.setAttribute('aria-expanded', String(open));
    if (open) {
      toggleEdit(false, false);
      emailForm.reset();
      emailStatus.textContent = '';
      emailStatus.classList.remove('is-error');
      emailForm.elements.email.focus();
    } else if (moveFocus) {
      editEmail.focus();
    }
  }

  function toggleEdit(open, moveFocus = true) {
    form.hidden = !open;
    edit.setAttribute('aria-expanded', String(open));
    if (open) {
      toggleEmail(false, false);
      form.elements.nickname.value = profile.nickname || '';
      form.elements.real_name.value = profile.real_name || '';
      form.elements.student_id.value = profile.student_id || '';
      form.elements.bio.value = profile.bio || '';
      form.elements.nickname.focus();
    } else if (moveFocus) {
      edit.focus();
    }
  }

  function failed(problem) {
    notice.textContent = problem.message;
    if (problem.status === 401) content.hidden = true;
  }

  edit.addEventListener('click', () => toggleEdit(form.hidden));
  editEmail.addEventListener('click', () => toggleEmail(emailForm.hidden));
  page.querySelector('#cancel').addEventListener('click', () => toggleEdit(false));
  page.querySelector('#cancel-email').addEventListener('click', () => toggleEmail(false));

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (form.inert) return;
    form.inert = true;
    edit.disabled = true;
    editEmail.disabled = true;
    try {
      render(await guildRequest('profile', Object.fromEntries(new FormData(form))));
      toggleEdit(false);
      notice.textContent = '个人资料已保存。';
    } catch (problem) {
      failed(problem);
    } finally {
      form.inert = false;
      edit.disabled = false;
      editEmail.disabled = false;
    }
  });

  sendEmailCodeBtn.addEventListener('click', async () => {
    const emailInput = emailForm.elements.email;
    if (!emailInput.reportValidity()) return;
    sendEmailCodeBtn.disabled = true;
    emailStatus.textContent = '正在发送换绑验证码…';
    emailStatus.classList.remove('is-error');
    try {
      const res = await guildRequest('profile/email/code', { email: emailInput.value });
      if (res.dev_code) {
        emailForm.elements.code.value = res.dev_code;
        emailStatus.textContent = `开发模式验证码：${res.dev_code}（已自动填入，点击确认换绑即可）`;
      } else {
        emailStatus.textContent = res.message || '验证码已发送至新邮箱，请查收并填写 6 位数字验证码。';
      }
      emailForm.elements.code.focus();
    } catch (problem) {
      emailStatus.textContent = problem.message;
      emailStatus.classList.add('is-error');
    } finally {
      sendEmailCodeBtn.disabled = false;
    }
  });

  emailForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (emailForm.inert) return;
    emailForm.inert = true;
    edit.disabled = true;
    editEmail.disabled = true;
    emailStatus.classList.remove('is-error');
    try {
      const res = await guildRequest('profile/email/confirm', {
        email: emailForm.elements.email.value,
        code: emailForm.elements.code.value,
      });
      render(await guildRequest('profile'));
      toggleEmail(false);
      notice.textContent = res.message || `邮箱已换绑为 ${profile.email || emailForm.elements.email.value}。`;
    } catch (problem) {
      emailStatus.textContent = problem.message;
      emailStatus.classList.add('is-error');
    } finally {
      emailForm.inert = false;
      edit.disabled = false;
      editEmail.disabled = false;
    }
  });

  guildRequest('profile').then(state => {
    if (signal.aborted) return;
    render(state);
    const pwa = window.XTYFPWA;
    if (pwa) {
      const settings = page.querySelector('#app-settings');
      pwa.mountGuildInstall(settings.querySelector('[data-guild-install-settings]'), signal);
      mountGuildPush(settings.querySelector('[data-guild-push]'), pwa, signal);
      settings.hidden = false;
      if (location.hash === '#app-settings') {
        settings.querySelector('h2').focus({preventScroll: true});
        settings.scrollIntoView();
      }
    }
    if (new URLSearchParams(location.search).get('view') === 'tasks') {
      const heading = page.querySelector('#guild-profile-tasks');
      heading.focus({preventScroll: true});
      heading.scrollIntoView({block: 'start'});
    }
    if (page.isConnected) startGuildMusic();
  }).catch(failed);
}

function mountGuildPush(panel, pwa, signal) {
  const toggle = panel.querySelector('[data-push-toggle]');
  const test = panel.querySelector('[data-push-test]');
  const message = panel.querySelector('[data-push-status]');
  let settings, manager, subscription;
  let busy = false;

  function render() {
    const permitted = window.Notification?.permission !== 'denied';
    toggle.hidden = !settings?.endpoint && (!settings?.public_key || !manager || !permitted);
    toggle.textContent = settings?.endpoint ? '关闭此设备通知' : '开启此设备通知';
    test.hidden = !settings?.endpoint || !permitted || subscription?.endpoint !== settings.endpoint;
    toggle.disabled = test.disabled = busy;
  }

  async function refresh() {
    settings = await guildRequest('push');
    if (signal.aborted) return;
    manager = null;
    subscription = null;
    if (!settings.public_key) {
      message.textContent = '酒馆暂未启用消息推送。';
      return;
    }
    if (pwa.appleMobile && !pwa.standalone()) {
      message.textContent = '先添加到主屏幕，再从主屏幕打开酒馆来开启通知。';
      return;
    }
    if (!('PushManager' in window) || !('Notification' in window)) {
      message.textContent = '当前浏览器不支持消息推送。';
      return;
    }
    const registration = await pwa.registration;
    if (registration?.waiting) {
      message.textContent = '酒馆有新版待启用，请保存工作并关闭本站所有窗口，再重新打开。';
      return;
    }
    if (!registration?.active) {
      message.textContent = '通知服务正在准备，请稍后重新打开设置。';
      return;
    }
    manager = registration.pushManager;
    subscription = await manager.getSubscription();
    if (Notification.permission === 'denied') {
      message.textContent = '浏览器已屏蔽通知，可在站点权限里调整。';
    } else if (settings.endpoint && subscription?.endpoint !== settings.endpoint) {
      message.textContent = '原有通知订阅已失效，请关闭后重新开启。';
    } else {
      message.textContent = settings.endpoint ? '已开启此设备的应用通知。' : '开启后可在设备上收到委托、审核和兑换提醒。';
    }
  }

  async function run(operation) {
    if (busy || signal.aborted) return;
    busy = true;
    render();
    try { await operation(); }
    catch (error) { message.textContent = error.status ? error.message : '操作未完成，请稍后重试。'; }
    finally { busy = false; render(); }
  }

  panel.addEventListener('toggle', () => { if (panel.open) run(refresh); }, {signal});
  toggle.addEventListener('click', () => run(async () => {
    if (settings.endpoint) {
      await guildRequest('push', {action: 'disable'});
      settings.endpoint = null;
      await subscription?.unsubscribe().catch(() => {});
      await refresh();
      return;
    }
    const key = settings.public_key;
    const applicationServerKey = Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')),
      char => char.charCodeAt(0));
    if (subscription) {
      const oldKey = new Uint8Array(subscription.options.applicationServerKey);
      if (oldKey.length !== applicationServerKey.length ||
          oldKey.some((value, index) => value !== applicationServerKey[index])) {
        await subscription.unsubscribe();
        subscription = null;
      }
    }
    // subscribe() requests the browser permission directly from this user gesture.
    try {
      subscription ??= await manager.subscribe({userVisibleOnly: true, applicationServerKey});
    } catch (problem) {
      if (problem.name !== 'NotAllowedError') throw problem;
      message.textContent = '尚未授予通知权限，可在浏览器的站点设置里调整。';
      return;
    }
    await guildRequest('push', {action: 'enable', public_key: key, ...subscription.toJSON()});
    await refresh();
  }), {signal});
  test.addEventListener('click', () => run(async () => {
    await guildRequest('push', {action: 'test'});
    message.textContent = '测试通知已排队，请查看设备的通知中心。';
  }), {signal});
}
