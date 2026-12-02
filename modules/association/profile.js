function mountProfile(page) {
  const content = page.querySelector('#profile-content');
  const notice = page.querySelector('#notice');
  const form = page.querySelector('#profile-form');
  const edit = page.querySelector('#edit');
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
    page.querySelector('#identity').textContent = `账号 ${data.name} · ${roles[data.role]}`;
    page.querySelector('#intro').textContent = data.bio;
    page.querySelector('#balance').textContent = `余额 · ${data.balance} 铜币`;
    drawList('#tasks', data.tasks, q => `【${q.mark}】${q.name} · ${q.status === 'done' ? '已交付' : '进行中'}`, '还没有领取任务。');
    drawList('#orders', data.orders, o => `${o.title} · ${o.cost} 铜币 · ${new Date(o.created*1000).toLocaleString('zh-CN')}`, '还没有兑换记录。');
    content.hidden = false;
  }

  function toggleEdit(open) {
    form.hidden = !open;
    edit.setAttribute('aria-expanded', String(open));
    if (open) {
      form.elements.nickname.value = profile.nickname;
      form.elements.bio.value = profile.bio;
      form.elements.nickname.focus();
    } else edit.focus();
  }
  function failed(problem) {
    notice.textContent = problem.message;
    if (problem.status === 401) content.hidden = true;
  }
  edit.addEventListener('click', () => toggleEdit(form.hidden));
  page.querySelector('#cancel').addEventListener('click', () => toggleEdit(false));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (form.inert) return;
    form.inert = true;
    edit.disabled = true;
    try {
      render(await guildRequest('profile', Object.fromEntries(new FormData(form))));
      edit.disabled = false;
      toggleEdit(false);
      notice.textContent = '个人资料已保存。';
    } catch (problem) { failed(problem); }
    finally { form.inert = false; edit.disabled = false; }
  });
  guildRequest('profile').then(state => {
    render(state);
    if (page.isConnected) startGuildMusic();
  }).catch(failed);
}
