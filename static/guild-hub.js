(() => {
  const feedbackEl = document.getElementById('guild-feedback');
  const statsEl = document.getElementById('guild-stats');
  const tabsEl = document.getElementById('guild-tabs');
  const panes = [...document.querySelectorAll('.guild-pane')];

  let state = null;
  let activeTab = 'quests';
  let editingReward = null;
  let redemptionPage = 1;
  let redemptionLoad = 0;
  let redemptionOperation = null;

  const MARK_LABELS = { '视': '视觉', '机': '机械', '控': '电控', '宣': '宣传', '硬': '硬件' };
  const ROLE_LABELS = { member: '成员', reader: '只读', admin: '协会管理员' };
  const ACTION_LABELS = { promote: '转为梯队队员', close: '委托结案', publish: '发布', edit: '修改', withdraw: '撤回', restore: '恢复发布', approve: '审核通过', reject: '审核打回', remove: '下架', relist: '重新上架', delete: '删除', cancel: '撤销' };
  const CATEGORY_LABELS = { announcements: '酒馆公告', quests: '委托任务', deliveries: '交付审核', users: '外部用户', rewards: '奖赏柜台', mail: '邮件配置', redemptions: '兑换管理' };
  const REDEMPTION_LABELS = { pending: '待审核', approved: '已通过', cancelled: '已撤销' };
  const REDEMPTION_MAIL_LABELS = { pending: '邮件排队中', sent: '邮件已处理', failed: '邮件发送失败，将重试', skipped: '未通知' };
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
      const error = new Error(data.error || '操作失败');
      error.status = res.status;
      throw error;
    }
    return data;
  }

  function mountNoticeAdmin(panel, request) {
    const form = panel.querySelector('form');
    const submit = form.querySelector('[type="submit"]');
    const cancel = form.querySelector('[data-cancel-edit]');
    const feedback = panel.querySelector('[role="status"]');
    const list = panel.querySelector('[data-notice-list]');
    let editing = null;
    let revision = 0;

    function clearEditor() {
      editing = null;
      form.reset();
      submit.textContent = '发布公告';
      cancel.hidden = true;
    }
    cancel.addEventListener('click', clearEditor);

    async function refresh() {
      const current = ++revision;
      try {
        const {items} = await request();
        if (current !== revision) return;
        list.textContent = items.length ? '' : '暂无酒馆公告';
        for (const item of items) {
          const row = document.createElement('article');
          const heading = document.createElement('h3');
          const date = document.createElement('small');
          const content = document.createElement('p');
          heading.textContent = item.title;
          date.textContent = new Date(item.published * 1000).toLocaleDateString('zh-CN') + (item.withdrawn ? ' · 已撤下' : '');
          content.textContent = item.content;
          row.append(heading, date, content);
          if (!item.withdrawn) {
            const edit = document.createElement('button');
            edit.type = 'button';
            edit.className = 'btn';
            edit.textContent = '修改';
            edit.onclick = () => {
              const hasStaleDraft = editing?.id === item.id && editing.revision !== item.revision;
              editing = item;
              if (!hasStaleDraft) {
                form.elements.title.value = item.title;
                form.elements.content.value = item.content;
              } else {
                feedback.textContent = '已选中最新版本，请核对下方公告与草稿后保存。';
              }
              cancel.hidden = false;
              submit.textContent = '保存修改';
              form.elements.title.focus();
            };
            row.append(edit);
          }
          const action = item.withdrawn ? 'restore' : 'withdraw';
          const toggle = document.createElement('button');
          toggle.type = 'button';
          toggle.className = 'btn';
          toggle.textContent = item.withdrawn ? '恢复发布' : '撤下';
          toggle.onclick = async () => {
            if (action === 'withdraw' && !window.confirm(`撤下公告《${item.title}》？撤下后酒馆成员将看不到这条公告，可在此恢复发布。`)) return;
            toggle.disabled = true;
            try {
              await request({action, id: item.id, revision: item.revision});
              if (editing?.id === item.id) clearEditor();
              feedback.textContent = action === 'restore' ? '公告已恢复发布' : '公告已撤下';
              await refresh();
            } catch (error) {
              feedback.textContent = error.message;
              if (error.status === 409) await refresh();
            }
            finally { toggle.disabled = false; }
          };
          row.append(toggle);
          list.append(row);
        }
      } catch (error) { feedback.textContent = error.message; }
    }
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (form.inert) return;
      form.inert = true;
      try {
        const action = editing === null ? 'publish' : 'edit';
        await request({action, id: editing?.id, revision: editing?.revision, title: form.elements.title.value, content: form.elements.content.value});
        clearEditor();
        feedback.textContent = action === 'publish' ? '公告已发布' : '修改已保存';
        await refresh();
      } catch (error) {
        feedback.textContent = error.message;
        if (error.status === 409) {
          await refresh();
          feedback.textContent += ' 当前草稿已保留；请对照下方最新公告，重新选择修改。';
        }
      }
      finally { form.inert = false; }
    });
    return refresh;
  }

  const noticePanel = document.querySelector('[data-notice-admin]');
  const refreshNotices = noticePanel && mountNoticeAdmin(noticePanel, body => apiJson('/association/api/admin/announcements', body));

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
    if (name === 'announcements') refreshNotices();
    if (name === 'logs') loadLogs();
    if (name === 'redemptions' && state) loadRedemptions();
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
      ['发布中委托', s.active_quests, 'quests', 'active'],
      ['已撤回委托', s.withdrawn_quests, 'quests', 'withdrawn'],
      ['待审核交付', s.pending_reviews || 0, 'deliveries', 'pending'],
      ['累计领取 / 已通过', `${s.total_claims} / ${s.total_deliveries}`, 'quests'],
      ['外部冒险家（封禁）', `${s.external_users}（${s.banned_users}）`, 'users'],
      ['在架奖赏', s.active_rewards, 'rewards'],
    ];
    statsEl.replaceChildren(...cards.map(([label, value, target, status = '']) => {
      const tab = tabsEl.querySelector(`[data-tab="${target}"]`);
      const card = el(tab ? 'button' : 'div', 'guild-stat-card');
      card.append(el('small', '', label), el('strong', '', value));
      if (tab) {
        card.type = 'button';
        card.addEventListener('click', () => {
          switchTab(target);
          const pane = panes.find(item => item.dataset.pane === target);
          if (target === 'quests' || target === 'deliveries' || target === 'users') {
            const prefix = {quests: 'quest', deliveries: 'delivery', users: 'user'}[target];
            document.getElementById(prefix + '-filter-q').value = '';
            document.getElementById(prefix + '-filter-status').value = status;
            if (target === 'quests') document.getElementById('quest-filter-mark').value = '';
            ({quests: renderQuests, deliveries: renderDeliveries, users: renderUsers})[target]();
          }
          tab.focus({preventScroll: true});
          pane.scrollIntoView({block: 'nearest'});
        });
      }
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

  let logPages = [null];
  let nextLogPage = null;
  let logRequest = 0;

  async function loadLogs(pages = [null]) {
    const current = ++logRequest;
    const previous = document.getElementById('log-prev');
    const next = document.getElementById('log-next');
    const label = document.getElementById('log-page');
    const params = new URLSearchParams({
      category: document.getElementById('log-filter-category').value,
      q: document.getElementById('log-filter-q').value.trim(),
    });
    if (pages.at(-1)) params.set('before', pages.at(-1));
    previous.disabled = next.disabled = true;
    label.textContent = '读取中…';
    try {
      const data = await apiJson('/api/guild-hub/logs?' + params);
      if (current !== logRequest) return;
      logPages = pages;
      nextLogPage = data.next_before;
      renderLogs(data.items);
      label.textContent = '第 ' + pages.length + ' 页';
      previous.disabled = pages.length === 1;
      next.disabled = nextLogPage === null;
    } catch (error) {
      if (current !== logRequest) return;
      document.getElementById('guild-logs-body').replaceChildren();
      label.textContent = error.message;
    }
  }

  function renderLogs(filtered) {
    const tbody = document.getElementById('guild-logs-body');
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
        .map(([key, value]) => {
          const labels = {title:'公告标题', previous_title:'原公告标题', content_changed:'正文有修改'};
          const isNotice = item.category === 'announcements';
          const label = isNotice && Object.hasOwn(labels, key) ? labels[key] : key;
          const text = isNotice && typeof value === 'boolean' ? (value ? '是' : '否')
            : typeof value === 'object' ? JSON.stringify(value) : value;
          return label + '：' + text;
        })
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
        cell('动作', item.category === 'announcements' && item.action === 'withdraw' ? '撤下' : (ACTION_LABELS[item.action] || item.action)),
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
      const nickLine = [u.nickname, u.real_name, u.student_id ? '***' + u.student_id.slice(-4) : ''].filter(Boolean).join(' / ') || '—';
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
      if (u.role === 'member' && !u.is_banned) {
        const promote = el('a', 'btn sm primary', '转为梯队队员');
        promote.href = '/guild/promotions/' + u.file_id;
        ops.append(promote);
      }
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

  function readRewardPhoto(file) {
    if (file.size > 5 * 1024 * 1024) throw new Error('奖赏图片最多 5 MB');
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = () => reject(new Error('读取图片失败'));
      reader.readAsDataURL(file);
    });
  }

  function openRewardEditor(item) {
    editingReward = { ...item };
    const form = document.getElementById('guild-reward-edit-form');
    form.reset();
    form.elements.price.value = item.price;
    form.elements.stock.value = item.stock;
    document.getElementById('guild-reward-edit-title').textContent = `编辑奖赏「${item.title}」`;
    document.getElementById('guild-reward-edit-error').hidden = true;
    openDialog('guild-reward-edit-dialog');
  }

  function rewardAction(item, label, operation, message, question) {
    const button = el('button', question ? 'btn sm danger' : 'btn sm primary', label);
    button.type = 'button';
    button.addEventListener('click', async () => {
      if (question && !confirm(question)) return;
      button.disabled = true;
      try {
        await apiJson(`/api/guild-hub/rewards/${item.id}/${operation}`, {});
        setFeedback(message);
        await refresh();
      } catch (err) {
        setFeedback(err.message, true);
      } finally {
        button.disabled = false;
      }
    });
    return button;
  }

  function renderRewardsAndMail() {
    const grid = document.getElementById('guild-rewards-grid');
    if (!grid || !state.rewards) return;
    if (!state.rewards.length) {
      grid.replaceChildren(el('p', 'ux-note', '暂无奖赏。'));
    } else {
      grid.replaceChildren(...state.rewards.map(item => {
        const card = el('article', 'guild-reward-card');
        const photo = el('a');
        photo.href = `/api/guild-hub/rewards/${item.id}/photo?raw=1&photo=${item.photo_revision}`;
        photo.dataset.imagePreview = '';
        photo.dataset.imageRevalidate = '';
        photo.dataset.imageName = item.title;
        photo.setAttribute('aria-label', `查看「${item.title}」大图`);
        const img = new Image();
        img.alt = item.title;
        img.loading = 'lazy';
        img.src = photo.href;
        photo.append(img);

        const actions = el('div', 'guild-inline-actions');
        const edit = el('button', 'btn sm', '编辑');
        edit.type = 'button';
        edit.addEventListener('click', () => openRewardEditor(item));
        actions.append(edit);
        if (item.active) {
          actions.append(rewardAction(item, '下架', 'remove', `奖赏「${item.title}」已下架。`,
            `确认下架「${item.title}」？下架后酒馆不再展示，兑换记录会保留。`));
        } else {
          actions.append(rewardAction(item, '重新上架', 'relist', `奖赏「${item.title}」已重新上架。`));
        }
        if (!item.has_redemptions) actions.append(rewardAction(item, '删除', 'delete', `奖赏「${item.title}」已删除。`,
          `确认永久删除「${item.title}」及其图片？此操作无法撤销。`));

        const status = item.active ? '在架' : '已下架';
        card.append(photo, el('h3', '', item.title),
          el('p', 'ux-note', `${status} · ${item.price} 铜币 · 库存 ${item.stock} 件`), actions);
        return card;
      }));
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

  const redemptionSearch = document.getElementById('guild-redemption-search');
  const redemptionForm = document.getElementById('guild-redemption-form');
  const redemptionPrev = document.getElementById('guild-redemption-prev');
  const redemptionNext = document.getElementById('guild-redemption-next');

  async function loadRedemptions(page = redemptionPage) {
    const load = ++redemptionLoad;
    const query = new URLSearchParams({
      page, q: redemptionSearch.elements.q.value, status: redemptionSearch.elements.status.value,
    });
    const summary = document.getElementById('guild-redemption-page');
    summary.textContent = '正在加载兑换记录…';
    try {
      const data = await apiJson(`/api/guild-hub/redemptions?${query}`);
      if (load !== redemptionLoad) return;
      redemptionPage = data.page;
      redemptionPrev.disabled = data.page <= 1;
      redemptionNext.disabled = data.page >= data.pages;
      summary.textContent = `共 ${data.total} 笔 · 第 ${data.page} / ${data.pages} 页`;
      const rows = document.getElementById('guild-redemption-rows');
      if (!data.items.length) {
        const row = el('tr');
        const empty = el('td', 'ux-note', '没有符合条件的兑换记录。');
        empty.colSpan = 5;
        row.append(empty);
        rows.replaceChildren(row);
        return;
      }
      rows.replaceChildren(...data.items.map(renderRedemption));
    } catch (err) {
      if (load !== redemptionLoad) return;
      summary.textContent = '加载兑换记录失败';
      setFeedback(err.message, true);
    }
  }

  function renderRedemption(order) {
    const row = el('tr');
    const identity = el('td', '', `#${order.id}`);
    identity.append(el('div', 'ux-note', formatTime(order.created)));
    const member = el('td', '', order.display_name);
    if (order.display_name !== order.member) member.append(el('div', 'ux-note', order.member));
    const reward = el('td', '', order.title);
    reward.append(el('div', 'ux-note', `${order.cost} 铜币`));
    const status = el('td', '', REDEMPTION_LABELS[order.status]);
    if (order.cancel_reason) status.append(el('div', 'ux-note', order.cancel_reason));
    status.append(el('div', 'ux-note', REDEMPTION_MAIL_LABELS[order.mail]));

    const actions = el('div', 'guild-inline-actions');
    function addAction(label, style, run) {
      const button = el('button', `btn sm ${style}`, label);
      button.type = 'button';
      button.addEventListener('click', run);
      actions.append(button);
    }
    if (order.status === 'pending') addAction('通过', 'primary', () => openRedemption(order, 'approve'));
    if (order.status !== 'cancelled') {
      addAction('修改', '', () => openRedemption(order, 'edit'));
      addAction('撤销', 'danger', () => openRedemption(order, 'cancel'));
    }
    addAction('日志', '', () => openRedemptionHistory(order));
    const controls = el('td');
    controls.append(actions);
    controls.dataset.cell = 'actions';
    identity.dataset.label = '记录';
    member.dataset.label = '兑换人';
    reward.dataset.label = '奖赏';
    status.dataset.label = '状态';
    controls.dataset.label = '操作';
    row.append(identity, member, reward, status, controls);
    return row;
  }

  function openRedemption(order, action) {
    redemptionOperation = {order, action};
    const form = redemptionForm;
    form.reset();
    const edit = action === 'edit';
    const cancel = action === 'cancel';
    const fields = form.elements;
    const submit = form.querySelector('button[type="submit"]');
    document.getElementById('guild-redemption-title').textContent = `${ACTION_LABELS[action]}兑换 #${order.id}`;
    const explanation = cancel ? `。将退回 ${order.cost} 铜币并归还一件库存。`
      : edit ? '。更换奖赏或成交价会同步调整库存和兑换人余额。' : '。通过后确认兑换。';
    document.getElementById('guild-redemption-summary').textContent = `${order.display_name} · ${order.title} · ${order.cost} 铜币${explanation}`;
    document.getElementById('guild-redemption-error').hidden = true;
    document.getElementById('guild-redemption-reason-label').textContent = cancel ? '撤销原因（兑换人可见）' : '修改原因';
    document.getElementById('guild-redemption-notify-label').textContent = order.can_notify
      ? '邮件通知兑换人' : '邮件通知不可用（缺少邮箱或邮件服务）';
    for (const [field, show] of Object.entries({reward: edit, cost: edit, reason: edit || cancel, notify: cancel})) {
      document.getElementById(`guild-redemption-${field}`).hidden = !show;
      fields[field].disabled = !show || (field === 'notify' && !order.can_notify);
    }
    if (edit) {
      const current = new Option(order.title, order.reward);
      current.dataset.price = order.cost;
      fields.reward.replaceChildren(current, ...state.rewards.filter(item =>
        item.id !== order.reward && item.active && item.stock > 0
      ).map(item => {
        const option = new Option(`${item.title}（库存 ${item.stock}）`, item.id);
        option.dataset.price = item.price;
        return option;
      }));
      fields.cost.value = order.cost;
    }
    submit.textContent = {approve: '确认通过', edit: '保存修改', cancel: '确认撤销'}[action];
    submit.classList.toggle('danger', cancel);
    submit.classList.toggle('primary', !cancel);
    openDialog('guild-redemption-dialog');
  }

  async function openRedemptionHistory(order) {
    const host = document.getElementById('guild-redemption-history-body');
    const loading = el('p', 'ux-note', '正在加载日志…');
    host.replaceChildren(loading);
    document.getElementById('guild-redemption-history-title').textContent = `兑换日志 · #${order.id}`;
    openDialog('guild-redemption-history');
    try {
      const result = await apiJson(`/api/guild-hub/redemptions/${order.id}/history`);
      if (host.firstChild !== loading) return;
      if (!result.history.length) {
        loading.textContent = '暂无后台操作。';
        return;
      }
      const snapshot = record => `${record.title} · ${record.cost} 铜币 · ${REDEMPTION_LABELS[record.status]}`;
      host.replaceChildren(...result.history.map(entry => {
        const card = el('div', 'guild-history-item');
        const {before, after, reason, mail_queued} = entry.details;
        card.append(el('strong', '', ACTION_LABELS[entry.action]),
          el('small', 'ux-note', `${entry.actor_name} · ${formatTime(entry.created_at)}`),
          el('div', 'guild-history-diff', `${snapshot(before)} → ${snapshot(after)}`));
        if (reason) card.append(el('p', 'ux-note', reason));
        if (mail_queued) card.append(el('small', 'ux-note', '已加入邮件通知队列'));
        return card;
      }));
    } catch (err) {
      if (host.firstChild === loading) host.replaceChildren(el('p', 'error', err.message));
    }
  }

  redemptionSearch?.addEventListener('submit', event => {
    event.preventDefault();
    loadRedemptions(1);
  });
  redemptionSearch?.elements.status.addEventListener('change', () => loadRedemptions(1));
  redemptionPrev?.addEventListener('click', () => loadRedemptions(redemptionPage - 1));
  redemptionNext?.addEventListener('click', () => loadRedemptions(redemptionPage + 1));
  redemptionForm?.elements.reward.addEventListener('change', event => {
    redemptionForm.elements.cost.value = event.target.selectedOptions[0].dataset.price;
  });
  redemptionForm?.addEventListener('submit', async event => {
    event.preventDefault();
    const operation = redemptionOperation;
    const {order, action} = operation;
    const fields = redemptionForm.elements;
    const submit = redemptionForm.querySelector('button[type="submit"]');
    const error = document.getElementById('guild-redemption-error');
    const payload = {revision: order.revision, reason: fields.reason.value};
    if (action === 'edit') Object.assign(payload, {reward: Number(fields.reward.value), cost: fields.cost.valueAsNumber});
    if (action === 'cancel') payload.notify = fields.notify.checked && !fields.notify.disabled;
    error.hidden = true;
    submit.disabled = true;
    try {
      const result = await apiJson(`/api/guild-hub/redemptions/${order.id}/${action}`, payload);
      if (redemptionOperation === operation) closeDialog('guild-redemption-dialog');
      setFeedback(`兑换 #${order.id} 已${ACTION_LABELS[action]}。${result.mail_queued ? '通知已加入邮件队列。' : ''}`);
      await refresh();
    } catch (err) {
      if (redemptionOperation === operation && redemptionForm.closest('dialog').open) {
        error.textContent = err.message;
        error.hidden = false;
      } else {
        setFeedback(err.message, true);
      }
      if (err.status === 409) await loadRedemptions();
    } finally {
      submit.disabled = false;
    }
  });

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
  document.getElementById('log-prev').addEventListener('click', () => loadLogs(logPages.slice(0, -1)));
  document.getElementById('log-next').addEventListener('click', () => loadLogs([...logPages, nextLogPage]));
  ['log-filter-category', 'log-filter-q'].forEach(id => {
    document.getElementById(id).addEventListener('input', () => loadLogs());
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
      await apiJson('/api/guild-hub/rewards', {
        title: form.elements.title.value,
        price: Number(form.elements.price.value),
        stock: Number(form.elements.stock.value),
        image: await readRewardPhoto(file),
      });
      form.reset();
      setFeedback('奖赏已上架。');
      await refresh();
    } catch (e) {
      setFeedback(e.message, true);
    }
  });

  document.getElementById('guild-reward-edit-form')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const item = editingReward;
    const error = document.getElementById('guild-reward-edit-error');
    const submit = form.querySelector('button[type="submit"]');
    error.hidden = true;
    submit.disabled = true;
    try {
      const file = form.elements.photo.files[0];
      const payload = {
        revision: item.revision,
        price: form.elements.price.valueAsNumber,
        stock: form.elements.stock.valueAsNumber,
      };
      if (file) payload.image = await readRewardPhoto(file);
      await apiJson(`/api/guild-hub/rewards/${item.id}/edit`, payload);
      if (editingReward === item) closeDialog('guild-reward-edit-dialog');
      setFeedback(`奖赏「${item.title}」已更新。`);
      await refresh();
    } catch (err) {
      if (editingReward === item && form.closest('dialog').open) {
        error.textContent = err.message;
        error.hidden = false;
      } else {
        setFeedback(err.message, true);
      }
      if (err.status === 409) await refresh().catch(() => {});
    } finally {
      submit.disabled = false;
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
    if (activeTab === 'logs') await loadLogs(logPages);
    renderUsers();
    renderRewardsAndMail();
    if (activeTab === 'redemptions') await loadRedemptions();
  }

  refresh().catch(err => setFeedback(err.message, true));
})();
