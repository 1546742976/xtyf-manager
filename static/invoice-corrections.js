"use strict";

// The server repeats the assignment, invoice version and reimbursement checks
// for every write. The packaged client uses the same controls and transport.
window.InvoiceCorrections = (() => {
  const el = id => document.getElementById(id);
  let current, initialFields, operation, page = 1, pages = 1, loadId = 0;
  let writing = false, restoring = false;
  const member = (name, id) => id ? (name || '成员') + ' #' + id : (name || '待确认');
  const yuan = amount => '¥' + Money.format(amount);
  const timestamp = at => String(at || '').replace('T',' ').slice(0,19);
  function message(id, value) {
    const node = el(id);
    node.textContent = value;
    node.hidden = !value;
  }
  function text(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  }

  // Keep a non-matching selection until the user explicitly picks a replacement.
  function filterOwners(prefix) {
    const field = el(prefix + 'OwnerSearch');
    if (!field) return;
    const select = el(prefix + 'Submitter');
    const query = field.value.trim().toLowerCase();
    const selected = select.value;
    let matches = 0;
    // Native mobile pickers do not consistently honor hidden <option> elements.
    const owners = (App.owners || []).filter(owner => {
      const id = String(owner.id);
      const ok = query.startsWith('#') ? id === query.slice(1)
        : [owner.name,owner.username,id].some(value=>String(value || '').toLowerCase().includes(query));
      if (ok) matches++;
      return ok || id === selected;
    });
    select.innerHTML = invoiceOwnerOptions(selected, select.options[0].textContent, prefix === 'det', owners);
    select.value = selected;
    message(prefix + 'OwnerHint', query && !matches ? '未找到匹配成员，原选择已保留' : '');
  }
  function resetBatch() {
    el('batchStatus').value = '';
    el('batchSubmitter').value = '';
    el('batchOwnerSearch').value = '';
    filterOwners('batch');
  }
  function changed() {
    App._dupCache = null;
    App.stats = null;
    App.selected = {};
    resetBatch();
    updateBatchBar();
    loadStats();
    loadInvoices(App.currentPage);
  }

  function description(event) {
    switch (event.action) {
      case 'amount': return '修正金额　' + yuan(event.before) + ' → ' + yuan(event.after);
      case 'submitter': return '变更提交人　' + member(event.before_name, event.before)
        + ' → ' + member(event.after_name, event.after);
      case 'trash': return '移入回收站　' + event.reason;
      case 'restore': return '从回收站恢复';
      default: return '更新发票';
    }
  }
  function fields() {
    return [...el('detailModal').querySelectorAll('input:not([type=search]), select, textarea')]
      .map(node => node.value);
  }
  function detail(invoice) {
    message('detError', '');
    if (!INVOICE_ALL_VIEW) return;
    current = invoice;
    el('detOwnerSearch').value = '';
    filterOwners('det');
    const events = Array.isArray(invoice.history) ? invoice.history : [];
    const log = el('detHistory');
    log.open = false;
    log.hidden = !events.length;
    log.querySelector('summary').textContent = '变更记录（' + events.length + '）';
    log.querySelector('ol').replaceChildren(...events.slice().reverse().map(event => {
      const item = text('li', description(event));
      item.append(text('small', member(event.actor, event.actor_id) + ' · ' + timestamp(event.at)));
      return item;
    }));
    const locked = invoice.allocated === true || invoice.allocated === null;
    message('detAllocation', invoice.allocated === true
      ? '已关联个人报销，金额、提交人和删除已锁定。请先解除关联，已付款的申请须先由财务纠错或撤销付款。'
      : locked ? '暂时无法核对报销关联，修改金额、提交人或删除前请刷新。' : '');
    for (const id of ['detOwnerSearch','detSubmitter','detClearMeta']) el(id).disabled = locked;
    for (const id of ['detCorrectAmount','detTrash']) {
      if (el(id)) el(id).disabled = locked || !invoice.revision;
    }
    initialFields = fields();
  }
  function summary(invoice) {
    const box = document.createElement('div');
    box.append(
      text('strong', yuan(invoice.amount)),
      text('span', invoice.vendor || invoice.filename),
      text('small', [invoice.invoice_number || '无发票号码', member(invoice.submitter,invoice.submitter_id),
        invoice.status].join(' · '))
    );
    return box;
  }
  function amount() {
    const cents = Money.inputCents(el('correctedAmount').value);
    if (cents < 1n) throw Error('实际金额按分取整后必须大于零');
    if (cents === Money.cents(current.amount)) throw Error('与原金额相同，无需修正');
    return String(cents / 100n) + '.' + String(cents % 100n).padStart(2,'0');
  }
  function amountHint() {
    message('correctionError', '');
    const note = '保留原 PDF、文件名和报销状态，不改动资金台账。';
    try {
      const value = amount();
      el('correctionHint').textContent = '将保存为 ' + yuan(value) +
        (Money.compare(value,'500.00') > 0 ? '，超出个人报销限额' : '') + '。' + note;
    } catch { el('correctionHint').textContent = note; }
  }
  function open(action) {
    if (!current || !INVOICE_ALL_VIEW || writing || DetailModal._saving) return;
    if (fields().some((value,index) => value !== initialFields[index])) {
      message('detError', '请先保存发票详情中的修改，或取消后重新打开。');
      el('detError').scrollIntoView({block:'nearest'});
      return;
    }
    operation = action;
    const remove = action === 'trash';
    message('detError', '');
    message('correctionError', '');
    el('invoiceCorrectionTitle').textContent = remove ? '删除发票' : '修正金额';
    el('correctionSummary').replaceChildren(summary(current));
    el('correctionConfirm').textContent = remove ? '确认移入回收站' : '确认修正';
    el('correctionConfirm').className = remove ? 'invoice-remove' : 'btn-save';
    el('correctionAmountField').hidden = remove;
    el('correctionReasonField').hidden = !remove;
    const input = el('correctedAmount'), reason = el('trashReason');
    input.required = !remove;
    reason.required = remove;
    input.value = remove ? '' : current.amount;
    reason.value = '';
    if (remove) {
      el('correctionHint').textContent = '移入回收站后，这张发票将从清单、统计和导出中移除。可在回收站恢复。';
    } else amountHint();
    openInvoiceDialog('invoiceCorrectionModal');
    window.FormControls?.refresh(reason);
    el('invoiceCorrectionForm').scrollTop = 0;
    (remove ? reason : input).focus();
    if (!remove) input.select();
  }

  async function request(path, body) {
    const response = await BusinessUI.fetch('/invoices/api/' + path, body ? {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    } : {});
    const result = await response.json();
    if (!response.ok || result.success !== true) throw Error(result.error || '请刷新核对发票状态');
    return result;
  }
  function submit(event) {
    event.preventDefault();
    if (writing) return;
    const remove = operation === 'trash';
    const data = {id:current.id, revision:current.revision};
    try {
      if (remove) {
        data.reason = el('trashReason').value.trim();
        if (!data.reason) throw Error('请填写删除原因');
      } else data.amount = amount();
    } catch (error) {
      message('correctionError', error.message);
      return;
    }
    writing = true;
    message('correctionError','');
    BusinessUI.action('invoice-correction', '#invoiceCorrectionForm button, #invoiceCorrectionForm input, #invoiceCorrectionForm textarea', async () => {
      const result = await request('invoice/' + operation, data);
      if (remove ? !result.trash_id : result.id !== data.id || result.amount !== data.amount) {
        throw Error('回执不完整，请刷新核对发票状态');
      }
      closeInvoiceDialog('invoiceCorrectionModal');
      DetailModal.close();
      changed();
      showToast(remove ? '发票已移入回收站' : '金额已修正为 ' + yuan(result.amount),'success');
    }, error => message('correctionError',error)).finally(() => { writing = false; });
  }

  function trashItem(item) {
    const article = document.createElement('article');
    article.className = 'invoice-trash-item';
    const details = summary(item);
    const metadata = text('small', member(item.actor,item.actor_id) + ' · ' + timestamp(item.at) + ' 删除');
    const reason = text('p', item.reason);
    const actions = document.createElement('div');
    const error = text('p','');
    actions.className = 'invoice-restore-actions';
    error.className = 'invoice-alert';
    error.setAttribute('role','alert');
    error.hidden = true;
    const restore = text('button','恢复');
    restore.type = 'button';
    restore.className = 'invoice-secondary';
    const cancel = text('button','取消');
    cancel.type = 'button';
    cancel.className = 'btn-cancel';
    cancel.hidden = true;
    cancel.onclick = () => {
      cancel.hidden = true;
      error.hidden = true;
      restore.textContent = '恢复';
      restore.focus();
    };
    restore.onclick = () => {
      if (restoring) return;
      if (cancel.hidden) {
        cancel.hidden = false;
        restore.textContent = '确认恢复';
        return;
      }
      restoring = true;
      error.hidden = true;
      BusinessUI.action('invoice-restore','#invoiceTrashModal button', async () => {
        const result = await request('invoice/restore',{trash_id:item.trash_id});
        if (!result.id) throw Error('回执不完整，请刷新核对恢复结果');
        changed();
        await loadTrash(page, '已恢复 ' + (item.invoice_number || item.filename));
      }, value => {
        error.textContent = value;
        error.hidden = false;
        error.scrollIntoView({block:'nearest'});
      }).finally(() => {
        restoring = false;
        syncPager();
        if (!article.isConnected) el('invoiceTrashClose').focus();
      });
    };
    actions.append(cancel,restore);
    article.append(details,reason,metadata,actions,error);
    return article;
  }

  function syncPager() {
    el('invoiceTrashPrev').disabled = restoring || page <= 1;
    el('invoiceTrashNext').disabled = restoring || page >= pages;
  }
  async function loadTrash(target, success = '') {
    const seq = ++loadId;
    const list = el('invoiceTrashList'), status = el('invoiceTrashStatus');
    list.replaceChildren();
    el('invoiceTrashPages').hidden = true;
    status.textContent = '正在读取回收站…';
    try {
      const data = await request('trash?page=' + target);
      if (seq !== loadId) return;
      if (!Array.isArray(data.data)) throw Error('回收站数据格式异常');
      pages = Math.max(1, Math.ceil(data.total / data.per_page));
      if (target > pages) return loadTrash(pages, success);
      page = target;
      status.textContent = success || (data.total ? '共 ' + data.total + ' 张发票' : '');
      if (!data.total) list.append(text('p','回收站为空'));
      else list.replaceChildren(...data.data.map(trashItem));
      el('invoiceTrashPage').textContent = page + ' / ' + pages;
      syncPager();
      el('invoiceTrashPages').hidden = pages <= 1;
      el('invoiceTrashModal').querySelector('.modal-content').scrollTop = 0;
    } catch (error) {
      if (seq !== loadId) return;
      status.textContent = (success ? success + '。' : '') + error.message;
      const retry = text('button','重新加载');
      retry.type = 'button';
      retry.className = 'invoice-secondary';
      retry.onclick = () => loadTrash(target);
      list.replaceChildren(retry);
    }
  }
  function closeCorrection() {
    if (!writing) closeInvoiceDialog('invoiceCorrectionModal');
  }
  function closeTrash() {
    if (restoring) return;
    loadId++;
    closeInvoiceDialog('invoiceTrashModal');
  }
  function init() {
    if (!INVOICE_ALL_VIEW) return;
    el('detHistory').addEventListener('toggle', event => {
      const log = event.currentTarget;
      if (log.open && el('detailModal').open) log.scrollIntoView({block:'nearest'});
    });
    for (const prefix of ['det','batch']) {
      el(prefix + 'OwnerSearch').addEventListener('input', () => filterOwners(prefix));
    }
    if (el('invoiceCorrectionForm')) {
      el('detCorrectAmount').onclick = () => open('correct-amount');
      el('detTrash').onclick = () => open('trash');
      el('correctedAmount').oninput = amountHint;
      el('trashReason').oninput = () => message('correctionError','');
      el('invoiceCorrectionForm').onsubmit = submit;
      document.querySelectorAll('[data-close-correction]').forEach(button => button.onclick = closeCorrection);
    }
    if (el('invoiceTrashOpen')) {
      el('invoiceTrashOpen').onclick = () => {
        openInvoiceDialog('invoiceTrashModal');
        loadTrash(1);
      };
      el('invoiceTrashClose').onclick = closeTrash;
      el('invoiceTrashPrev').onclick = () => loadTrash(page - 1);
      el('invoiceTrashNext').onclick = () => loadTrash(page + 1);
    }
  }
  return {init, detail, filterOwners, resetBatch, changed, closeCorrection, closeTrash};
})();
