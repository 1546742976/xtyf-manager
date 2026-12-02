(() => {
  const feedbackEl = document.getElementById('guild-feedback');
  const statsEl = document.getElementById('guild-stats');
  const tabsEl = document.getElementById('guild-tabs');
  const panes = [...document.querySelectorAll('.guild-pane')];

  let state = null;
  let activeTab = 'quests';

  const MARK_LABELS = { '视': '视觉', '机': '机械', '控': '电控', '宣': '宣传', '硬': '硬件' };
  const ROLE_LABELS = { member: '成员', reader: '只读', admin: '协会管理员' };
  const ACTION_LABELS = { publish: '发布', edit: '修改', withdraw: '撤回', restore: '恢复发布', approve: '审核通过', reject: '审核打回' };
  const CATEGORY_LABELS = { quests: '委托任务', deliveries: '交付审核', users: '外部用户', rewards: '奖赏柜台', mail: '邮件配置' };
  const MAIL_SOURCE_LABELS = {
    preview: '当前使用主系统开发预览模式（输出 .eml 至预览目录）',
    manager: '当前继承主系统 SMTP 邮件服务',
    override: '当前使用协会独立 SMTP 覆盖配置',
    dev_bypass: '当前处于开发跳过模式（DEV_AUTH_BYPASS=1）',
    off: '当前主系统未启用邮件服务且未配置独立覆盖，验证码与通知发送将不可用',
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatTime(epoch) {
    if (!epoch) return '—';
    return new Date(epoch * 1000).toLocaleString('zh-CN');
  }

  function setFeedback(message, isError = false) {
    feedbackEl.textContent = message;
    feedbackEl.classList.toggle('error', isError);
    feedbackEl.hidden = !message;
  }

  async function apiJson(url, payload) {
    const options = payload === undefined ? {} : {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    };
    const res = await BusinessUI.fetch(url, options);
    const data = await res.json().catch(() => ({ ok: false, error: '服务端响应异常' }));
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || '操作失败');
    }
    return data;
  }

  function openDialog(id) {
    document.getElementById(id)?.showModal();
  }

  function closeDialog(id) {
    const dialog = document.getElementById(id);
    if (dialog?.open) dialog.close();
  }

  document.querySelectorAll('[data-close-dialog]').forEach(btn => {
    btn.addEventListener('click', () => closeDialog(btn.dataset.closeDialog));
  });

  function switchTab(name) {
    activeTab = name;
    tabsEl.querySelectorAll('[data-tab]').forEach(btn => {
      const active = btn.dataset.tab === name;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', String(active));
    });
    panes.forEach(pane => {
      pane.hidden = pane.dataset.pane !== name;
    });
  }

  tabsEl.addEventListener('click', event => {
    const btn = event.target.closest('[data-tab]');
    if (btn) switchTab(btn.dataset.tab);
  });

  function renderStats() {
    const s = state.stats;
    const deliveriesTab = document.getElementById('guild-tab-deliveries');
    if (deliveriesTab) {
      deliveriesTab.textContent = s.pending_reviews > 0 ? `交付审核 (${s.pending_reviews})` : '交付审核';
    }
    const cards = [
      ['发布中委托', s.active_quests],
      ['已撤回委托', s.withdrawn_quests],
      ['待审核交付', s.pending_reviews || 0],
      ['累计领取 / 已通过', `${s.total_claims} / ${s.total_deliveries}`],
      ['外部冒险家（封禁）', `${s.external_users}（${s.banned_users}）`],
      ['在架奖赏', s.active_rewards],
    ];
    statsEl.replaceChildren(...cards.map(([label, value]) => {
      const card = el('div', 'guild-stat-card');
      card.append(el('small', '', label), el('strong', '', value));
      return card;
    }));
  }

  function renderQuests() {
    const list = document.getElementById('guild-quests-list');
    const q = (document.getElementById('quest-filter-q').value || '').trim().toLowerCase();
    const statusFilter = document.getElementById('quest-filter-status').value;
    const markFilter = document.getElementById('quest-filter-mark').value;

    const filtered = state.quests.filter(item => {
      if (statusFilter && item.status !== statusFilter) return false;
      if (markFilter && item.mark !== markFilter) return false;
      if (q) {
        const hay = `${item.name} ${item.detail} ${item.created_by_name}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    document.getElementById('quest-match-count').textContent = `${filtered.length} 条委托`;

    if (!filtered.length) {
      list.replaceChildren(el('p', 'ux-note', '暂无符合条件的委托。'));
      return;
    }

    list.replaceChildren(...filtered.map(item => {
      const card = el('article', `guild-quest-card${item.status === 'withdrawn' ? ' is-withdrawn' : ''}`);
      const top = el('div', 'guild-quest-top');
      const titleRow = el('div', 'guild-quest-title-row');
      titleRow.append(
        el('span', 'guild-badge is-mark', `${item.mark} · ${MARK_LABELS[item.mark] || item.mark}`),
        el('h3', '', `#${item.id} ${item.name}`),
        el('span', `guild-badge ${item.status === 'withdrawn' ? 'is-withdrawn' : 'is-active'}`,
           item.status === 'withdrawn' ? '已撤回' : '发布中'),
        el('span', 'guild-badge', `${item.coins} 铜币`),
        el('span', 'guild-badge', `名额 ${item.claimed}/${item.capacity}`),
      );

      const actions = el('div', 'guild-quest-actions');
      const editBtn = el('button', 'btn sm', '编辑');
      editBtn.type = 'button';
      editBtn.addEventListener('click', () => openQuestDialog(item));

      const historyBtn = el('button', 'btn sm', '变更记录');
      historyBtn.type = 'button';
      historyBtn.addEventListener('click', () => openQuestHistory(item.id));

      actions.append(editBtn, historyBtn);
      if (item.status === 'withdrawn') {
        const restoreBtn = el('button', 'btn sm primary', '恢复发布');
        restoreBtn.type = 'button';
        restoreBtn.addEventListener('click', async () => {
          try {
            await apiJson(`/api/guild-hub/quests/${item.id}/restore`, {});
            setFeedback(`委托「${item.name}」已恢复发布。`);
            await refresh();
          } catch (err) {
            setFeedback(err.message, true);
          }
        });
        actions.append(restoreBtn);
      } else {
        const withdrawBtn = el('button', 'btn sm danger', '撤回');
        withdrawBtn.type = 'button';
        withdrawBtn.addEventListener('click', () => openWithdrawDialog(item));
        actions.append(withdrawBtn);
      }

      top.append(titleRow, actions);
      const detail = el('p', 'guild-quest-detail', item.detail);
      const meta = el('div', 'guild-quest-meta');
      meta.append(
        el('span', '', `发布人：${item.created_by_name || '系统'}`),
        el('span', '', `发布时间：${formatTime(item.created_at)}`),
        el('span', '', `最近更新：${item.updated_by_name || '—'} · ${formatTime(item.updated_at)}`),
      );
      if (item.status === 'withdrawn') {
        meta.append(el('span', '', `撤回人：${item.withdrawn_by_name || '—'}（${item.withdrawn_reason || '未填写原因'}）`));
      }

      card.append(top, detail, meta);
      if (item.claims.length) {
        const claimsWrap = el('div', 'guild-claims-list');
        for (const c of item.claims) {
          const stLabel = c.status === 'done'
            ? '已通过'
            : c.status === 'submitted'
              ? '待审核'
              : (c.review_status === 'rejected' ? '已打回·待重交' : '进行中');
          const chip = el('span', 'guild-claim-chip',
            `${c.display_name}（${c.name}）· ${stLabel}`);
          if (c.submission) {
            const viewBtn = el('button', 'btn sm', '看图');
            viewBtn.type = 'button';
            viewBtn.addEventListener('click', () => openSubmissionPreview(c.submission, item.name, c.display_name, c.note));
            chip.append(viewBtn);
          }
          claimsWrap.append(chip);
        }
        card.append(claimsWrap);
      }
      return card;
    }));
  }

  function effectiveReviewState(d) {
    if (d.progress_status === 'done' || d.review_status === 'approved') return 'approved';
    if (d.review_status === 'rejected') return 'rejected';
    return 'pending';
  }

  function openRejectDialog(d) {
    const form = document.getElementById('guild-reject-form');
    const err = document.getElementById('guild-reject-error');
    err.hidden = true;
    form.reset();
    form.elements.submission_id.value = d.submission;
    const mailTarget = d.user_email ? `并将发送邮件通知至 ${d.user_email}` : '（该外部账号未绑定邮箱，仅在酒馆内展示打回原因）';
    document.getElementById('guild-reject-desc').textContent =
      `打回「${d.display_name}」对委托「${d.quest_name}」的交付，任务将退回待完成状态，暂不发放 ${d.coins} 铜币，${mailTarget}。`;
    openDialog('guild-reject-dialog');
  }

  function renderDeliveries() {
    const list = document.getElementById('guild-deliveries-list');
    const q = (document.getElementById('delivery-filter-q').value || '').trim().toLowerCase();
    const statusFilter = document.getElementById('delivery-filter-status')?.value || '';
    const filtered = state.deliveries.filter(d => {
      const rState = effectiveReviewState(d);
      if (statusFilter && rState !== statusFilter) return false;
      if (!q) return true;
      return `${d.quest_name} ${d.user_name} ${d.display_name} ${d.note || ''} ${d.review_note || ''}`.toLowerCase().includes(q);
    });
    document.getElementById('delivery-match-count').textContent = `${filtered.length} 条记录`;
    if (!filtered.length) {
      list.replaceChildren(el('p', 'ux-note', '暂无匹配的交付记录。'));
      return;
    }
    list.replaceChildren(...filtered.map(d => {
      const rState = effectiveReviewState(d);
      const card = el('article', 'guild-quest-card');
      const top = el('div', 'guild-quest-top');
      const titleRow = el('div', 'guild-quest-title-row');
      titleRow.append(
        el('span', 'guild-badge is-mark', d.quest_mark),
        el('h3', '', d.quest_name),
        el('span', 'guild-badge', `${d.coins} 铜币`),
        el(
          'span',
          `guild-badge ${rState === 'approved' ? 'is-active' : rState === 'rejected' ? 'is-withdrawn' : 'is-pending'}`,
          rState === 'approved' ? `已通过 · 已发 ${d.coins} 铜币` : rState === 'rejected' ? '已打回 · 退回待完成' : '待审核',
        ),
      );
      if (d.quest_status === 'withdrawn') {
        titleRow.append(el('span', 'guild-badge is-withdrawn', '原委托已撤回'));
      }
      const actions = el('div', 'guild-quest-actions');
      if (d.submission) {
        const btn = el('button', 'btn sm', '查看交付图片');
        btn.type = 'button';
        btn.addEventListener('click', () => openSubmissionPreview(d.submission, d.quest_name, d.display_name, d.note));
        actions.append(btn);
      }
      if (rState === 'pending') {
        const approveBtn = el('button', 'btn sm primary', '审核通过（发铜币）');
        approveBtn.type = 'button';
        approveBtn.addEventListener('click', async () => {
          approveBtn.disabled = true;
          try {
            const res = await apiJson(`/api/guild-hub/deliveries/${d.submission}/approve`, {});
            setFeedback(`已审核通过「${d.display_name}」的交付，发放 ${res.coins} 铜币。`);
            await refresh();
          } catch (err) {
            setFeedback(err.message, true);
          } finally {
            approveBtn.disabled = false;
          }
        });
        const rejectBtn = el('button', 'btn sm danger', '打回重交');
        rejectBtn.type = 'button';
        rejectBtn.addEventListener('click', () => openRejectDialog(d));
        actions.append(approveBtn, rejectBtn);
      }
      top.append(titleRow, actions);
      const meta = el('div', 'guild-quest-meta');
      meta.append(
        el('span', '', `交付人：${d.display_name}（${d.user_name}）`),
        el('span', '', `提交时间：${formatTime(d.submitted_at || d.updated)}`),
      );
      if (d.reviewed_at) {
        meta.append(el('span', '', `审核人：${d.reviewed_by_name || '—'} · ${formatTime(d.reviewed_at)}`));
      }
      card.append(top, el('p', 'guild-quest-detail', `完成备注：${d.note || '无'}`), meta);
      if (d.review_note) {
        card.append(el('p', 'ux-note', `${rState === 'rejected' ? '打回原因' : '审核备注'}：${d.review_note}`));
      }
      return card;
    }));
  }

  function renderLogs() {
    const tbody = document.getElementById('guild-logs-body');
    const cat = document.getElementById('log-filter-category').value;
    const q = (document.getElementById('log-filter-q').value || '').trim().toLowerCase();
    const filtered = state.logs.filter(item => {
      if (cat && item.category !== cat) return false;
      if (q) {
        const hay = `${item.actor_name} ${item.action} ${item.target} ${JSON.stringify(item.details)}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    if (!filtered.length) {
      const tr = el('tr');
      const td = el('td', '', '暂无操作日志。');
      td.colSpan = 6;
      tr.append(td);
      tbody.replaceChildren(tr);
      return;
    }
    tbody.replaceChildren(...filtered.map(item => {
      const tr = el('tr');
      const detailText = Object.entries(item.details || {})
        .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`)
        .join('；');
      const cell = (label, text, kind) => {
        const td = el('td', '', text);
        td.dataset.label = label;
        if (kind) td.dataset.cell = kind;
        return td;
      };
      tr.append(
        cell('时间', formatTime(item.created_at)),
        cell('分类', CATEGORY_LABELS[item.category] || item.category),
        cell('操作人', item.actor_name || '—'),
        cell('动作', item.action),
        cell('目标', item.target || '—'),
        cell('详情', detailText || '—', 'detail'),
      );
      return tr;
    }));
  }

  function renderUsers() {
    const tbody = document.getElementById('guild-users-body');
    if (!tbody || !state.users) return;
    const q = (document.getElementById('user-filter-q').value || '').trim().toLowerCase();
    const status = document.getElementById('user-filter-status').value;
    const filtered = state.users.filter(u => {
      if (status === 'active' && u.is_banned) return false;
      if (status === 'banned' && !u.is_banned) return false;
      if (q) {
        const hay = `${u.name} ${u.nickname} ${u.real_name} ${u.student_id || ''} ${u.email}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    document.getElementById('user-match-count').textContent = `${filtered.length} 位外部用户`;
    if (!filtered.length) {
      const tr = el('tr');
      const td = el('td', '', '暂无匹配的外部用户。');
      td.colSpan = 7;
      tr.append(td);
      tbody.replaceChildren(tr);
      return;
    }

    tbody.replaceChildren(...filtered.map(u => {
      const tr = el('tr');
      const nickLine = [u.nickname, u.real_name, u.student_id].filter(Boolean).join(' / ') || '—';
      const cell = (label, text) => {
        const td = el('td', '', text);
        td.dataset.label = label;
        return td;
      };
      const roleCell = el('td');
      roleCell.dataset.label = '角色';
      const roleSelect = el('select');
      for (const [val, label] of Object.entries(ROLE_LABELS)) {
        roleSelect.add(new Option(label, val));
      }
      roleSelect.value = u.role;
      roleSelect.addEventListener('change', async () => {
        try {
          await apiJson(`/api/guild-hub/users/${encodeURIComponent(u.name)}/role`, { role: roleSelect.value });
          setFeedback(`已将 ${u.name} 的角色更新为「${ROLE_LABELS[roleSelect.value]}」。`);
          await refresh();
        } catch (err) {
          roleSelect.value = u.role;
          setFeedback(err.message, true);
        }
      });
      roleCell.append(roleSelect);

      const statusCell = el('td');
      statusCell.dataset.label = '状态';
      statusCell.append(
        el('span', `guild-badge ${u.is_banned ? 'is-banned' : 'is-active'}`, u.is_banned ? '已封禁' : '正常'),
      );
      if (u.is_banned && u.banned_reason) {
        statusCell.append(el('div', 'ux-note', `原因：${u.banned_reason}`));
      }

      const opsCell = el('td');
      opsCell.dataset.label = '操作';
      opsCell.dataset.cell = 'actions';
      const ops = el('div', 'guild-inline-actions');
      const addOp = (label, cls, handler) => {
        const btn = el('button', `btn sm ${cls}`, label);
        btn.type = 'button';
        btn.addEventListener('click', handler);
        ops.append(btn);
      };
      addOp(u.is_banned ? '解封' : '封禁', u.is_banned ? 'primary' : '', () => {
        if (u.is_banned) {
          apiJson(`/api/guild-hub/users/${encodeURIComponent(u.name)}/ban`, { banned: false, reason: '' })
            .then(() => { setFeedback(`已解封账号「${u.name}」。`); return refresh(); })
            .catch(err => setFeedback(err.message, true));
        } else {
          openUserAction('ban', u);
        }
      });
      addOp('重置密码', '', () => openUserAction('reset-password', u));
      addOp('改邮箱', '', () => openUserAction('email', u));
      addOp('改用户名', '', () => openUserAction('rename', u));
      addOp('彻底删除', 'danger', () => openUserAction('delete', u));
      opsCell.append(ops);

      tr.append(
        cell('用户名', u.name),
        cell('昵称 / 姓名 / 学号', nickLine),
        cell('邮箱', u.email || '未绑定'),
        roleCell,
        cell('铜币 / 任务', `${u.balance} 铜币 · 领${u.claimed_count}/交${u.done_count}`),
        statusCell,
        opsCell,
      );
      return tr;
    }));
  }

  function renderRewardsAndMail() {
    const grid = document.getElementById('guild-rewards-grid');
    if (!grid || !state.rewards) return;
    if (!state.rewards.length) {
      grid.replaceChildren(el('p', 'ux-note', '暂无在架奖赏。'));
    } else {
      grid.replaceChildren(...state.rewards.map(item => {
        const card = el('article', 'guild-reward-card');
        const img = new Image();
        img.alt = item.title;
        apiJson(`/api/guild-hub/rewards/${item.id}/photo`)
          .then(res => { img.src = res.image; })
          .catch(() => { img.alt = '图片加载失败'; });

        const stockForm = el('form', 'guild-inline-actions');
        const stockInput = document.createElement('input');
        stockInput.type = 'number';
        stockInput.min = '0';
        stockInput.step = '1';
        stockInput.required = true;
        stockInput.value = item.stock;
        stockInput.style.width = '88px';
        const saveBtn = el('button', 'btn sm', '保存库存');
        saveBtn.type = 'submit';
        stockForm.append(stockInput, saveBtn);
        stockForm.addEventListener('submit', async e => {
          e.preventDefault();
          try {
            await apiJson(`/api/guild-hub/rewards/${item.id}/stock`, {
              stock: Number(stockInput.value),
              previous: item.stock,
            });
            setFeedback(`奖赏「${item.title}」库存已更新。`);
            await refresh();
          } catch (err) {
            setFeedback(err.message, true);
          }
        });

        const delBtn = el('button', 'btn sm danger', '下架');
        delBtn.type = 'button';
        delBtn.addEventListener('click', async () => {
          if (!confirm(`确认下架「${item.title}」？历史兑换记录会保留。`)) return;
          try {
            await apiJson(`/api/guild-hub/rewards/${item.id}/remove`, {});
            setFeedback(`奖赏「${item.title}」已下架。`);
            await refresh();
          } catch (err) {
            setFeedback(err.message, true);
          }
        });

        card.append(img, el('h3', '', item.title), el('p', 'ux-note', `${item.price} 铜币 · 库存 ${item.stock} 件`), stockForm, delBtn);
        return card;
      }));
    }

    const redemptionsEl = document.getElementById('guild-redemptions-list');
    if (redemptionsEl) {
      if (!state.redemptions.length) {
        redemptionsEl.replaceChildren(el('p', 'ux-note', '暂无兑换记录。'));
      } else {
        redemptionsEl.replaceChildren(...state.redemptions.map(r => el(
          'div',
          'guild-mini-item',
          `#${r.id} · ${r.member} · ${r.title} · ${r.cost} 铜币 · ${formatTime(r.created)} · 邮件：${r.mail}`
        )));
      }
    }

    const mail = state.mail;
    if (mail) {
      document.getElementById('guild-mail-status').textContent =
        `${MAIL_SOURCE_LABELS[mail.effective_source] || mail.effective_source}（主系统模式：${mail.manager_mode}）`;
      const mailForm = document.getElementById('guild-mail-form');
      const toggle = document.getElementById('guild-mail-override-toggle');
      const fields = document.getElementById('guild-mail-override-fields');
      if (!mailForm.contains(document.activeElement)) {
        toggle.checked = Boolean(mail.use_override);
        fields.hidden = !toggle.checked;
        mailForm.elements.recipient.value = mail.recipient || '';
        if (mail.override) {
          mailForm.elements.sender.value = mail.override.sender || '';
          mailForm.elements.host.value = mail.override.host || '';
          mailForm.elements.mode.value = mail.override.mode || 'ssl';
          mailForm.elements.port.value = mail.override.port || 465;
          mailForm.elements.username.value = mail.override.username || '';
        }
        mailForm.elements.password.value = '';
      }
    }
  }

  function openQuestDialog(quest = null) {
    const form = document.getElementById('guild-quest-form');
    const err = document.getElementById('guild-quest-form-error');
    err.hidden = true;
    form.reset();
    form.elements.id.value = quest ? quest.id : '';
    document.getElementById('guild-quest-dialog-title').textContent = quest ? `编辑委托 #${quest.id}` : '发布新委托';
    if (quest) {
      form.elements.name.value = quest.name;
      form.elements.mark.value = quest.mark;
      form.elements.coins.value = quest.coins;
      form.elements.capacity.value = quest.capacity;
      form.elements.detail.value = quest.detail;
      form.elements.capacity.min = Math.max(1, quest.claimed || 0);
    } else {
      form.elements.capacity.min = 1;
    }
    openDialog('guild-quest-dialog');
  }

  function openWithdrawDialog(quest) {
    const form = document.getElementById('guild-withdraw-form');
    const err = document.getElementById('guild-withdraw-error');
    err.hidden = true;
    form.reset();
    form.elements.id.value = quest.id;
    document.getElementById('guild-withdraw-desc').textContent =
      `确认撤回委托「${quest.name}」？撤回后酒馆委托板不再显示且无法继续领取或交付，已有历史与已获铜币保留。`;
    openDialog('guild-withdraw-dialog');
  }

  async function openQuestHistory(qid) {
    const host = document.getElementById('guild-history-body');
    host.replaceChildren(el('p', 'ux-note', '正在加载变更记录…'));
    openDialog('guild-history-dialog');
    try {
      const data = await apiJson(`/api/guild-hub/quests/${qid}/history`);
      document.getElementById('guild-history-title').textContent = `委托历史 · #${data.quest.id} ${data.quest.name}`;
      if (!data.history.length) {
        host.replaceChildren(el('p', 'ux-note', '暂无变更记录。'));
        return;
      }
      host.replaceChildren(...data.history.map(item => {
        const card = el('div', 'guild-history-item');
        card.append(
          el('strong', '', `${ACTION_LABELS[item.action] || item.action} · ${item.summary}`),
          el('small', 'ux-note', `操作人：${item.actor_name} · 时间：${formatTime(item.created_at)}`),
        );
        const diffLines = [];
        if (Object.keys(item.before || {}).length) diffLines.push(`变更前：${JSON.stringify(item.before)}`);
        if (Object.keys(item.after || {}).length) diffLines.push(`变更后：${JSON.stringify(item.after)}`);
        if (diffLines.length) card.append(el('div', 'guild-history-diff', diffLines.join('\n')));
        return card;
      }));
    } catch (err) {
      host.replaceChildren(el('p', 'error', err.message));
    }
  }

  async function openSubmissionPreview(sid, title, owner, note) {
    document.getElementById('guild-image-title').textContent = `交付材料 · ${title}`;
    document.getElementById('guild-image-meta').textContent = `交付人：${owner}`;
    document.getElementById('guild-image-note').textContent = `备注：${note || '无'}`;
    const host = document.getElementById('guild-image-host');
    host.replaceChildren(el('p', 'ux-note', '正在加载图片…'));
    openDialog('guild-image-dialog');
    try {
      const data = await apiJson(`/api/guild-hub/submissions/${sid}`);
      const img = new Image();
      img.alt = `${owner} 交付图片`;
      img.src = data.image;
      await img.decode();
      host.replaceChildren(img);
    } catch (err) {
      host.replaceChildren(el('p', 'error', err.message));
    }
  }

  function openUserAction(mode, user) {
    const form = document.getElementById('guild-user-action-form');
    const err = document.getElementById('guild-user-action-error');
    const title = document.getElementById('guild-user-action-title');
    const desc = document.getElementById('guild-user-action-desc');
    const label = document.getElementById('guild-user-action-label');
    const submitBtn = document.getElementById('guild-user-action-submit');
    const input = form.elements.value;

    err.hidden = true;
    form.reset();
    form.elements.mode.value = mode;
    form.elements.target.value = user.name;
    input.type = 'text';
    input.required = false;
    input.placeholder = '';
    submitBtn.className = 'btn primary';

    if (mode === 'ban') {
      title.textContent = `封禁外部账号：${user.name}`;
      desc.textContent = '封禁后该账号将被立即踢出登录状态，无法继续访问酒馆。';
      label.textContent = '封禁原因（可选）';
      input.maxLength = 200;
      input.placeholder = '例如：违反社区规范';
      submitBtn.textContent = '确认封禁';
      submitBtn.className = 'btn danger';
    } else if (mode === 'reset-password') {
      title.textContent = `重置外部账号密码：${user.name}`;
      desc.textContent = '输入 8–256 位新密码，或留空自动生成随机临时密码。重置后原登录会话将失效。';
      label.textContent = '新密码（留空自动生成）';
      input.type = 'password';
      input.maxLength = 256;
      submitBtn.textContent = '重置密码';
    } else if (mode === 'email') {
      title.textContent = `修改外部账号邮箱：${user.name}`;
      desc.textContent = '填写新邮箱以绑定/更换；清空后提交将解除该账号的邮箱绑定。';
      label.textContent = '绑定邮箱';
      input.type = 'email';
      input.maxLength = 254;
      input.value = user.email || '';
      submitBtn.textContent = '保存邮箱';
    } else if (mode === 'rename') {
      title.textContent = `修改外部账号用户名：${user.name}`;
      desc.textContent = '将级联更新该账号的所有任务进度、交付材料、兑换记录与资料，并清空其当前登录会话。';
      label.textContent = '新用户名（2–48 位，不含空格与 @）';
      input.maxLength = 48;
      input.required = true;
      input.value = user.name;
      submitBtn.textContent = '确认重命名';
    } else if (mode === 'delete') {
      title.textContent = `彻底删除外部账号：${user.name}`;
      desc.textContent = `警告：此操作不可恢复！将永久清除「${user.name}」的账号、资料、任务进度、交付图片及兑换记录。`;
      label.textContent = `请输入「${user.name}」确认删除`;
      input.maxLength = 48;
      input.required = true;
      input.placeholder = user.name;
      submitBtn.textContent = '确认彻底删除';
      submitBtn.className = 'btn danger';
    }
    openDialog('guild-user-action-dialog');
  }

  document.getElementById('guild-open-publish').addEventListener('click', () => openQuestDialog(null));
  document.getElementById('guild-refresh').addEventListener('click', () => refresh().catch(err => setFeedback(err.message, true)));

  ['quest-filter-q', 'quest-filter-status', 'quest-filter-mark'].forEach(id => {
    document.getElementById(id).addEventListener('input', () => state && renderQuests());
  });
  ['delivery-filter-q', 'delivery-filter-status'].forEach(id => {
    document.getElementById(id)?.addEventListener('input', () => state && renderDeliveries());
  });
  ['log-filter-category', 'log-filter-q'].forEach(id => {
    document.getElementById(id).addEventListener('input', () => state && renderLogs());
  });
  ['user-filter-q', 'user-filter-status'].forEach(id => {
    document.getElementById(id)?.addEventListener('input', () => state && renderUsers());
  });

  document.getElementById('guild-quest-form').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const err = document.getElementById('guild-quest-form-error');
    err.hidden = true;
    const qid = form.elements.id.value;
    const payload = {
      name: form.elements.name.value,
      detail: form.elements.detail.value,
      mark: form.elements.mark.value,
      coins: Number(form.elements.coins.value),
      capacity: Number(form.elements.capacity.value),
    };
    try {
      await apiJson(qid ? `/api/guild-hub/quests/${qid}/edit` : '/api/guild-hub/quests', payload);
      closeDialog('guild-quest-dialog');
      setFeedback(qid ? `委托 #${qid} 已更新并记入历史。` : `委托「${payload.name}」已发布。`);
      await refresh();
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
    }
  });

  document.getElementById('guild-withdraw-form').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const err = document.getElementById('guild-withdraw-error');
    err.hidden = true;
    const qid = form.elements.id.value;
    try {
      await apiJson(`/api/guild-hub/quests/${qid}/withdraw`, { reason: form.elements.reason.value });
      closeDialog('guild-withdraw-dialog');
      setFeedback(`委托 #${qid} 已撤回。`);
      await refresh();
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
    }
  });

  document.getElementById('guild-reject-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const err = document.getElementById('guild-reject-error');
    err.hidden = true;
    const sid = form.elements.submission_id.value;
    try {
      const res = await apiJson(`/api/guild-hub/deliveries/${sid}/reject`, { reason: form.elements.reason.value });
      closeDialog('guild-reject-dialog');
      setFeedback(`已打回该交付并退回待完成。${res.mail_note || ''}`);
      await refresh();
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
    }
  });

  document.getElementById('guild-open-create-user')?.addEventListener('click', () => {
    const form = document.getElementById('guild-user-create-form');
    form.reset();
    document.getElementById('guild-user-create-error').hidden = true;
    openDialog('guild-user-create-dialog');
  });

  document.getElementById('guild-user-create-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const err = document.getElementById('guild-user-create-error');
    err.hidden = true;
    const payload = Object.fromEntries(new FormData(form));
    try {
      const res = await apiJson('/api/guild-hub/users', payload);
      closeDialog('guild-user-create-dialog');
      setFeedback(res.generated_password
        ? `已创建外部账号「${res.username}」，随机初始密码：${res.generated_password}`
        : `已创建外部账号「${res.username}」。`);
      await refresh();
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
    }
  });

  document.getElementById('guild-user-action-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const err = document.getElementById('guild-user-action-error');
    err.hidden = true;
    const mode = form.elements.mode.value;
    const target = form.elements.target.value;
    const val = form.elements.value.value;
    const encoded = encodeURIComponent(target);
    try {
      if (mode === 'ban') {
        await apiJson(`/api/guild-hub/users/${encoded}/ban`, { banned: true, reason: val });
        setFeedback(`已封禁外部账号「${target}」。`);
      } else if (mode === 'reset-password') {
        const res = await apiJson(`/api/guild-hub/users/${encoded}/reset-password`, { password: val });
        setFeedback(res.generated_password
          ? `已重置「${target}」密码，新临时密码：${res.generated_password}`
          : `已重置外部账号「${target}」的密码。`);
      } else if (mode === 'email') {
        const res = await apiJson(`/api/guild-hub/users/${encoded}/email`, { email: val });
        setFeedback(res.email ? `已更新「${target}」邮箱为 ${res.email}` : `已清除「${target}」的绑定邮箱。`);
      } else if (mode === 'rename') {
        const res = await apiJson(`/api/guild-hub/users/${encoded}/rename`, { new_name: val });
        setFeedback(`已将「${target}」重命名为「${res.new_name}」。`);
      } else if (mode === 'delete') {
        await apiJson(`/api/guild-hub/users/${encoded}/delete`, { confirm_name: val });
        setFeedback(`已彻底删除外部账号「${target}」及其全部关联数据。`);
      }
      closeDialog('guild-user-action-dialog');
      await refresh();
    } catch (e) {
      err.textContent = e.message;
      err.hidden = false;
    }
  });

  document.getElementById('guild-reward-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const file = form.elements.photo.files[0];
    if (!file) {
      setFeedback('请选择奖赏图片', true);
      return;
    }
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error('读取图片失败'));
        reader.readAsDataURL(file);
      });
      await apiJson('/api/guild-hub/rewards', {
        title: form.elements.title.value,
        price: Number(form.elements.price.value),
        stock: Number(form.elements.stock.value),
        image: dataUrl.split(',')[1],
      });
      form.reset();
      setFeedback('奖赏已上架。');
      await refresh();
    } catch (e) {
      setFeedback(e.message, true);
    }
  });

  document.getElementById('guild-mail-override-toggle')?.addEventListener('change', event => {
    document.getElementById('guild-mail-override-fields').hidden = !event.currentTarget.checked;
  });

  document.getElementById('guild-mail-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const useOverride = document.getElementById('guild-mail-override-toggle').checked;
    const payload = {
      use_override: useOverride,
      recipient: form.elements.recipient.value,
    };
    if (useOverride) {
      payload.sender = form.elements.sender.value;
      payload.host = form.elements.host.value;
      payload.mode = form.elements.mode.value;
      payload.port = Number(form.elements.port.value);
      payload.username = form.elements.username.value;
      payload.password = form.elements.password.value;
    }
    try {
      await apiJson('/api/guild-hub/mail', payload);
      setFeedback(useOverride ? '已保存协会独立 SMTP 覆盖配置。' : '已切换为继承主系统邮件服务。');
      await refresh();
    } catch (e) {
      setFeedback(e.message, true);
    }
  });

  async function refresh() {
    state = await apiJson('/api/guild-hub/overview');
    renderStats();
    renderQuests();
    renderDeliveries();
    renderLogs();
    renderUsers();
    renderRewardsAndMail();
  }

  refresh().catch(err => setFeedback(err.message, true));
})();
