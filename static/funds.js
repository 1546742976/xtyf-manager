
function escText(value) {
  return BusinessUI.escape(value);
}
function fundsToast(message, kind) {
  var box = document.getElementById('funds-feedback');
  if (!box) { alert(message); return; }
  box.textContent = message;
  box.className = 'ux-toast ' + (kind || '');
  clearTimeout(window.__fundsToastTimeout);
  if(kind!=='error')window.__fundsToastTimeout = setTimeout(function() { box.hidden = true; }, 4200);
  box.setAttribute('role',kind==='error'?'alert':'status');
  box.hidden = false;
}
var API = '/funds/api/records', sort = {by:'record_date',order:'DESC'}, edM, ct=null;
var chartRequest = 0, chartAbort = null, chartPalette = '', chartDirty = false;
var ME_NAME = window.XTYF_USER.name, ME_USERNAME = window.XTYF_USER.username;
var CAN_REVIEW = window.XTYF_USER.canReview;
var CAN_MANAGE = window.XTYF_USER.canManageRecords !== false;
var PERSONAL_REVIEWER = window.XTYF_USER.personalReviewer;
var personalCatalog = null;
var CAN_SERVER_FILTER = window.XTYF_USER.reviewFilters === true;
var recordFilters = {ft:'record_type',freview:'review_status',fkw:'keyword',famin:'amount_min',
  famax:'amount_max',fdf:'date_from',fdt:'date_to'};
var fundsCreate = null, fundsCreateBusy = false, fundsFormRequest = null;
var recordsRequest = 0, recordsAbort = null, recordsInactive = false;
window.addEventListener('pagehide', function(){
  recordsInactive = true; recordsRequest++;
  if(recordsAbort)recordsAbort.abort();
});
window.addEventListener('pageshow', function(event){
  if(event.persisted && recordsInactive){recordsInactive=false;reload();}
});

document.addEventListener('DOMContentLoaded', function(){
  edM = new bootstrap.Modal('#editMd');
  document.getElementById('aDt').value = new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,10);
  document.getElementById('aApplicant').value = ME_NAME;
  toggleF();
  var review = new URLSearchParams(location.search).get('review_status');
  document.getElementById('freview').value = ['pending','reviewed'].includes(review) ? review : '';
  document.getElementById('funds-filters').addEventListener('submit', function(event){
    event.preventDefault();
    applyFundsFilters();
  });
  reload(); loadStats();
  initializeFundsCreate();
  initializeApplicationInvoices();
  document.getElementById('mainTab').addEventListener('shown.bs.tab', function(e){
    if (e.target.dataset.bsTarget === '#t-charts' && (!ct || chartDirty)) {
      loadChart(ct || 'monthly', document.querySelector('#t-charts .btn-group .active'));
      loadStats();
    }
  });
});

function renderFundsCreate(message) {
  var entries = fundsCreate.pending();
  document.getElementById('funds-create-fields').disabled = fundsCreateBusy || entries.length > 0;
  var retry = document.getElementById('funds-create-retry');
  retry.hidden = !entries.length; retry.disabled = fundsCreateBusy;
  document.getElementById('funds-create-status').textContent = message || (entries.length
    ? '结果待确认：' + entries.length + ' 笔原请求已保留，已暂停新增。当前请求：' + entries[0].body.record_type + ' ' + entries[0].body.amount + ' 元，请核对后重试原请求。'
    : '新增就绪。提交结果不明时，可刷新后重试原请求。');
}

async function initializeFundsCreate() {
  try {
    fundsCreate = FundsCreate.create({storage:localStorage, fetch:BusinessUI.fetch,
      server:()=>window.XTYF ? (parent.XTYF || window.XTYF).config.serverUrl : location.origin,
      uuid:()=>Array.from(crypto.getRandomValues(new Uint8Array(16)), x=>x.toString(16).padStart(2,'0')).join('')});
    var entries = await fundsCreate.connect();
    if (entries.length) {
      var body = entries[0].body;
      var fields = {aT:'record_type',aAmt:'amount',aCat:'category',aSD:'source_dest',aDt:'record_date',
        aNotes:'notes',aApplicant:'applicant',aInvCnt:'invoice_count',aHandler:'handler'};
      Object.keys(fields).forEach(id=>{document.getElementById(id).value=body[fields[id]] ?? '';});
      var selfFunded = document.getElementById('aSelfFunded');
      if (selfFunded) selfFunded.checked = !!body.self_funded;
      toggleF(); fundsFormRequest = body.request_id;window.FormControls?.refresh(document.getElementById('addF'));
    }
    renderFundsCreate();
    document.getElementById('funds-create-retry').onclick = ()=>submitFundsCreate(fundsCreate.pending()[0]);
    window.addEventListener('storage',()=>{try{renderFundsCreate();}catch(error){fundsToast(error.message,'error');}});
  } catch(error) {
    document.getElementById('funds-create-fields').disabled = true;
    document.getElementById('funds-create-status').textContent = '已暂停新增：' + error.message;
  }
}

async function submitFundsCreate(entry) {
  if (fundsCreateBusy || !entry) return;
  fundsCreateBusy = true;
  try {
    renderFundsCreate('正在核对原请求并提交…');
    var result = await fundsCreate.send(entry);
    if (result.state === 'confirmed') {
      var j = result.receipt;
      var message = j.ledger_sync === 'failed' ? j.msg : '该创建请求已处理（记录 ' + j.id + '）。最新状态已重新读取。';
      if (fundsFormRequest === entry.body.request_id) { clearF(); fundsFormRequest = null; }
      reload(); loadStats(); window.refreshFundsBadge?.();
      fundsToast(message, j.ledger_sync === 'failed' ? 'error' : 'success');
      renderFundsCreate(message);
    } else if (result.state === 'rejected') {
      renderFundsCreate(result.receipt.msg); fundsToast(result.receipt.msg,'error');
    } else { renderFundsCreate(result.message); fundsToast(result.message,'error'); }
  } catch(error) {
    document.getElementById('funds-create-status').textContent = '请求已保留，请刷新核对：' + error.message;
  } finally {
    fundsCreateBusy = false;
    try { renderFundsCreate(document.getElementById('funds-create-status').textContent); }
    catch(error) { document.getElementById('funds-create-fields').disabled = true; }
  }
}

document.addEventListener('workspace-theme-change', function(){
  if (!ct || chartPalette === document.documentElement.dataset.palette) return;
  chartDirty = true;
  if (document.getElementById('t-charts')?.classList.contains('active')) {
    loadChart(ct, document.querySelector('#t-charts .btn-group .active'));
  } else {
    // An old hidden request must not paint an outdated palette when it completes.
    chartRequest += 1;
    chartAbort?.abort();
  }
});

function toggleF(){
  var t = document.getElementById('aT').value, isExp = (t==='出');
  var personal = isExp && (!CAN_MANAGE || document.getElementById('aSelfFunded')?.checked);
  document.getElementById('expF').style.display = isExp?'block':'none';
  document.getElementById('lSD').textContent = isExp?'去向':(t==='进'?'来源':'来源 / 去向');
  document.getElementById('aSD').placeholder = isExp?'例如：淘宝采购电机':(t==='进'?'例如：学校拨款':'');
  document.getElementById('lSD').className = isExp?'form-label required':'form-label';
  document.getElementById('aSD').required = isExp;
  var applicant = document.getElementById('aApplicant');
  applicant.required = isExp;
  applicant.readOnly = !!personal;
  if (personal) applicant.value = ME_NAME;
  for (var [id, label] of [['aInvCnt', 'lInv'], ['aHandler', 'lHdl']]) {
    var required = isExp && !personal;
    document.getElementById(id).required = required;
    document.getElementById(label).classList.toggle('required', required);
  }
  var invoiceCount = document.getElementById('aInvCnt');
  document.getElementById('new-application-invoices').hidden = !personal;
  invoiceCount.readOnly = !!personal;
  if (personal) updateApplicationSummary();
  invoiceCount.min = personal ? '0' : '1';
  if (isExp && !personal && !Number(invoiceCount.value)) invoiceCount.value = '1';
}
function clearF(){
  document.getElementById('addF').reset();
  newApplicationInvoices = [];
  document.getElementById('aDt').value = new Date().toISOString().slice(0,10);
  document.getElementById('aApplicant').value = ME_NAME;
  toggleF();
}
function collectFundsFilters(){
  var params = new URLSearchParams();
  for (var [id, key] of Object.entries(recordFilters)) {
    var value = document.getElementById(id).value.trim();
    if (value) params.set(key, value);
  }
  return params;
}
function applyFundsFilters(){
  var query = new URLSearchParams(location.search), review = document.getElementById('freview').value;
  if (review) query.set('review_status', review);
  else query.delete('review_status');
  var encoded = query.toString(), search = encoded ? '?' + encoded : '';
  if (search !== location.search) history.replaceState(null, '', location.pathname + search + location.hash);
  return reload();
}
function resetF(){
  for (var id of Object.keys(recordFilters)) document.getElementById(id).value = '';
  return applyFundsFilters();
}
function setSort(f){ sort.order=(sort.by===f?(sort.order==='ASC'?'DESC':'ASC'):'DESC'); sort.by=f; reload(); }

function fundsListState(state, message){
  document.getElementById('funds-list-loading').hidden = state !== 'loading';
  document.getElementById('funds-list-error').hidden = state !== 'error';
  document.getElementById('funds-list-error-message').textContent = message || '';
  document.getElementById('funds-records').setAttribute('aria-busy', state === 'loading' ? 'true' : 'false');
  if(state !== 'ready'){
    document.getElementById('tbody').innerHTML = '';
    document.getElementById('rcnt').textContent = '';
    document.getElementById('empty').style.display = 'none';
  }
}

function reload(){
  if(recordsInactive)return Promise.resolve();
  var own = ++recordsRequest;
  if(recordsAbort)recordsAbort.abort();
  var controller = new AbortController(); recordsAbort = controller;
  fundsListState('loading');
  loadLedgerStatus();
  var p = collectFundsFilters(), review = p.get('review_status'), filtering = p.toString() !== '';
  if (!CAN_SERVER_FILTER) p.delete('review_status');
  p.append('sort_by',sort.by); p.append('sort_order',sort.order);
  return BusinessUI.fetch(API+'?'+p,{signal:controller.signal}).then(function(r){return r.json()}).then(function(j){
    if(recordsInactive || own !== recordsRequest)return;
    if (!j || j.code !== 0 || !Array.isArray(j.data)) throw new Error((j && j.msg) || '服务端响应异常');
    fundsListState('ready');
    var rows = j.data;
    if (review && !CAN_SERVER_FILTER) {
      rows = rows.filter(row => review === 'pending'
        ? row.review_status === '待审核' && (!CAN_REVIEW || !row.self_funded || PERSONAL_REVIEWER)
        : row.review_status !== '待审核');
    }
    document.getElementById('rcnt').textContent = rows.length + ' 条记录';
    document.getElementById('empty').style.display = rows.length?'none':'block';
    document.getElementById('funds-empty-message').textContent = review === 'pending'
      ? '当前筛选下没有待审核记录。'
      : filtering ? '没有符合筛选条件的资金记录。' : '暂无记录，请添加数据';
    document.getElementById('tbody').innerHTML = rows.length ? rows.map(function(r){
      return '<tr>'+
        '<td>'+r.id+'</td>'+
        '<td><span class="'+(r.record_type==='进'?'badge-in':'badge-out')+'">'+(r.record_type==='进'?'进账':'支出')+'</span></td>'+
        '<td>¥'+Money.format(r.amount)+'</td>'+
        '<td>'+escText(r.category||'-')+'</td>'+
        '<td title="'+escText(r.source_dest||'')+'">'+escText(r.source_dest||'-')+'</td>'+
        '<td>'+escText(r.applicant||'-')+'</td>'+
        '<td>'+(r.invoice_count||0)+'</td>'+
        '<td>'+escText(r.handler||'-')+'</td>'+
        '<td>'+r.record_date+'</td>'+
        '<td>'+((r.review_status==='待审核')?'<span class="badge-pending">'+(r.personal_status==='待补票'?'待补票':'未审核')+'</span> '+(r.personal_status!=='待补票' && CAN_REVIEW && (!r.self_funded || PERSONAL_REVIEWER)?'<button class="btn btn-outline-primary btn-sm" onclick="reviewRecord('+r.id+','+r.version+')">审核</button>':''):'<span class="badge-ok">已审核</span>'+(r.reviewed_by?'<small class="d-block text-muted">审核人：'+escText(r.reviewed_by)+'</small>':''))+'</td>'+
        '<td>'+renderPersonalReimbursement(r)+'</td>'+
        '<td style="max-width:100px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="'+(r.notes||'').replace(/"/g,'&quot;')+'">'+escText(r.notes||'-')+'</td>'+
        (CAN_MANAGE ? '<td>'+(r.personal_paid_at ? '—' : '<button class="btn btn-outline-secondary btn-sm" aria-label="编辑第 '+r.id+' 条记录" title="编辑记录" onclick="edR('+r.id+')"><i class="bi bi-pencil"></i></button> <button class="btn btn-outline-danger btn-sm" aria-label="删除第 '+r.id+' 条记录" title="删除记录" onclick="delR('+r.id+','+r.version+')"><i class="bi bi-trash"></i></button>')+'</td>' : '')+
        '</tr>';
    }).join('') : '';
  }).catch(function(e){
    if(recordsInactive || own !== recordsRequest || controller.signal.aborted)return;
    fundsListState('error','记录加载失败：'+e.message);
  }).finally(function(){if(own === recordsRequest)recordsAbort=null;});
}

function renderPersonalReimbursement(record) {
  var badge = record.personal_status
    ? '<span class="'+(record.personal_paid_at ? 'badge-ok' : 'badge-pending')+'">'+escText(record.personal_status)+'</span>'
    : '—';
  var actions = window.FundsReimbursement?.actions(record) || '';
  if (record.invoice_selection) {
    const owner = record.applicant_id === window.XTYF_USER.memberId;
    const editable = owner && !record.personal_paid_at;
    const button = owner || window.XTYF_USER.canMatchPersonalInvoices
      ? '<button type="button" class="btn btn-outline-secondary btn-sm" data-application-invoices="'+record.id+'"'+
        (editable ? ' data-application-editable>补票或换票' : '>查看申请发票')+'</button>' : '';
    const difference = BigInt(record.invoice_difference_cents || 0);
    return badge + (difference ? '<small class="d-block">'+applicationDifference(difference)+'</small>' : '') + button + actions;
  }
  if (!personalCatalog || !record.self_funded || record.personal_paid_at) return badge + actions;
  var candidates = personalCatalog.matches[record.amount_cents] || [];
  if (!candidates.length) return badge + '<small class="d-block">暂无同金额发票</small>' + actions;
  return badge + actions + '<details class="mt-1"><summary>同金额发票（'+candidates.length+' 张）</summary><ul class="ps-3 mb-0">'+candidates.map(function(invoice){
    var url = '/invoices/file/'+invoice.id.split('/').map(encodeURIComponent).join('/');
    var owner = invoice.submitter_id ? invoice.submitter+' #'+invoice.submitter_id : '归属待确认';
    var description = [owner,
      invoice.date, invoice.vendor, invoice.invoice_number || invoice.filename].filter(Boolean).join(' · ');
    var action = '';
    if (invoice.paid) action = '<small class="d-block">已用于个人报销</small>';
    else if (invoice.submitter_id !== record.applicant_id) action = '<small class="d-block">提交人与申请人不一致</small>';
    return '<li class="mb-1"><a href="'+escText(url)+'" target="_blank" rel="noopener">'+escText(description)+'</a>'+action+'</li>';
  }).join('')+'</ul></details>';
}

async function refreshPersonalInvoices(button) {
  button.disabled = true;
  var status = document.getElementById('personalInvoiceFeedback');
  status.textContent = '正在查找同金额发票…';
  try {
    var response = await BusinessUI.fetch('/funds/api/personal-invoices');
    var result = await response.json();
    if (!response.ok || result.code !== 0) throw new Error(result.msg || '发票查找失败');
    personalCatalog = result;
    status.textContent = '已刷新，可在自费记录下核对候选发票。';
  } catch (error) {
    personalCatalog = null;
    status.textContent = error.message;
  } finally {
    button.disabled = false;
    await reload();
  }
}

async function loadLedgerStatus() {
  var status = document.getElementById('funds-ledger-state');
  if (!status) return;
  try {
    var response = await fetch('/funds/api/ledger-sync'), result = await response.json();
    if (!response.ok || result.code !== 0) throw new Error(result.msg || '无法读取台账同步状态');
    status.textContent = result.state === 'ok' ? 'TXT 台账已同步' : '数据库已保存，TXT 台账未同步；请使用“重新同步台账”或联系资金管理人员。';
    status.dataset.state = result.state;
    var button = document.getElementById('funds-ledger-repair');
    if (button) button.hidden = !result.can_sync;
  } catch (error) { status.textContent = '台账同步状态暂不可用：' + error.message; }
}

async function repairFundsLedger(button) {
  button.disabled = true;
  try {
    var response = await fetch('/funds/api/ledger-sync', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    var result = await response.json();
    if (!response.ok || result.code !== 0) throw new Error(result.msg || '台账同步失败');
    fundsToast(result.state === 'ok' ? 'TXT 台账已重新同步，资金记录未改变' : '同步期间又有新记录，请再次同步核对', result.state === 'ok' ? 'success' : 'error');
  } catch (error) { fundsToast(error.message, 'error'); }
  finally { button.disabled = false; await loadLedgerStatus(); }
}

async function handleAdd(e){
  e.preventDefault();
  var d = {
    record_type: document.getElementById('aT').value,
    amount: document.getElementById('aAmt').value,
    category: document.getElementById('aCat').value,
    source_dest: document.getElementById('aSD').value.trim(),
    record_date: document.getElementById('aDt').value,
    notes: document.getElementById('aNotes').value.trim()
  };
  d.applicant = document.getElementById('aApplicant').value.trim() || ME_NAME;
  if(d.record_type==='出'){
    if (!CAN_MANAGE || document.getElementById('aSelfFunded')?.checked) {
      d.self_funded = true;
      d.invoice_ids = newApplicationInvoices.map(invoice => invoice.selection_id || invoice.id);
    }
    d.invoice_count = parseInt(document.getElementById('aInvCnt').value)||0;
    d.handler = document.getElementById('aHandler').value.trim();
  }
  try {
    if (fundsCreateBusy) return;
    var entry = fundsCreate.prepare(d);
    fundsFormRequest = entry.body.request_id;
    await submitFundsCreate(entry);
  } catch(e){ fundsToast('未发送新增请求：'+e.message,'error'); }
}

async function edR(id){
  try {
    var r = await BusinessUI.fetch(API+'/'+id), j = await r.json();
    var d = j.code===0 ? j.data : null;
    if(!d) return fundsToast(j.msg||'记录不存在','error');
    document.getElementById('eId').value=d.id; document.getElementById('eId').dataset.version=d.version; document.getElementById('eT').value=d.record_type;
    document.getElementById('eAmt').value=d.amount; document.getElementById('eCat').value=d.category||'';
    document.getElementById('eSD').value=d.source_dest||''; document.getElementById('eDt').value=d.record_date;
    document.getElementById('eInv').value=d.invoice_count||0; document.getElementById('eApl').value=d.applicant||'';
    document.getElementById('eT').disabled = !!d.self_funded;
    document.getElementById('eApl').readOnly = !!d.self_funded;
    document.getElementById('eHdl').value=d.handler||''; document.getElementById('eNts').value=d.notes||'';window.FormControls?.refresh(document.getElementById('eNts'));
    edM.show();
  } catch(e){ fundsToast('记录加载失败：'+e.message,'error'); }
}

async function saveE(){
  var d = {
    version: Number(document.getElementById('eId').dataset.version||0),
    record_type: document.getElementById('eT').value,
    amount: document.getElementById('eAmt').value,
    category: document.getElementById('eCat').value,
    source_dest: document.getElementById('eSD').value.trim(),
    record_date: document.getElementById('eDt').value,
    invoice_count: parseInt(document.getElementById('eInv').value)||0,
    applicant: document.getElementById('eApl').value.trim(),
    handler: document.getElementById('eHdl').value.trim(),
    notes: document.getElementById('eNts').value.trim()
  };
  try {
    var r = await BusinessUI.fetch(API+'/'+document.getElementById('eId').value,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});
    var j = await r.json();
    if(r.status===409){ fundsToast(j.msg||'记录已变更，请刷新后重试','error'); reload(); return; }
    if(j.code===0){ edM.hide(); fundsToast(j.ledger_sync==='failed'?j.msg:'记录已更新，审核状态可能需要重新确认',j.ledger_sync==='failed'?'error':'success'); reload(); loadStats(); window.refreshFundsBadge?.(); }
    else fundsToast(j.msg || '操作失败','error');
  } catch(e){ fundsToast('保存失败：'+e.message,'error'); }
}

async function delR(id,version){
  if(!confirm('确定永久删除此资金记录？此操作不可撤销。')) return;
  try {
    var response = await BusinessUI.fetch(API+'/'+id+'?version='+encodeURIComponent(version),{method:'DELETE'});
    var result = await response.json();
    if (response.status===409){ fundsToast(result.msg||'记录已变更，请刷新后重试','error'); reload(); return; }
    if (!response.ok || result.code !== 0) throw new Error(result.msg || '服务端拒绝删除');
    fundsToast(result.ledger_sync==='failed'?result.msg:'记录已删除',result.ledger_sync==='failed'?'error':'success');
    reload(); loadStats(); window.refreshFundsBadge?.();
  } catch(e){ fundsToast('删除失败：'+e.message,'error'); }
}

async function reviewRecord(id,version){
  if(!CAN_REVIEW || !confirm('确认审核通过该记录？')) return;
  try{
    var r = await BusinessUI.fetch(API+'/'+id+'/review',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:version})});
    var j = await r.json();
    if(r.status===409){fundsToast(j.msg,'error');reload();window.refreshFundsBadge?.();return}
    if(j.code===0){ fundsToast(j.ledger_sync==='failed'?j.msg:'已审核通过',j.ledger_sync==='failed'?'error':'success'); reload(); loadStats(); window.refreshFundsBadge?.(); }
    else fundsToast(j.msg||'操作失败','error');
  }catch(e){ fundsToast('操作失败：'+e.message,'error'); }
}

function loadStats(){
  BusinessUI.fetch('/funds/api/stats').then(function(response){return response.json()}).then(function(result){
    if(result.code!==0)throw new Error(result.msg||'统计加载失败');
    var d = result.data, cnt = d.record_count;
    document.getElementById('sIn').textContent = '¥'+Money.format(d.total_in);
    document.getElementById('sOut').textContent = '¥'+Money.format(d.approved_out);
    document.getElementById('sPendingOut').textContent = '¥'+Money.format(d.unapproved_out);
    var bal = d.balance;
    document.getElementById('sBal').textContent = '¥'+Money.format(bal);
    document.getElementById('sBal').style.color = Money.compare(bal,'0.00')>=0?'var(--funds-balance-positive, #1890ff)':'#ff4d4f';
    document.getElementById('sCnt').textContent = cnt;

    var h = '<table class="table table-sm small mb-0">';
    h += '<tr class="table-success"><td colspan="2"><b>进账来源 Top 5</b></td></tr>';
    d.source_stats.slice(0,5).forEach(function(s){ h += '<tr><td>'+escText(s.source||'未指定')+'</td><td style="text-align:right">¥'+Money.format(s.total)+' ('+s.cnt+')</td></tr>'; });
    if(!d.source_stats.length) h += '<tr><td colspan="2" class="text-muted">暂无数据</td></tr>';
    h += '<tr class="table-danger"><td colspan="2"><b>成员支出 Top 5</b></td></tr>';
    d.applicant_stats.slice(0,5).forEach(function(s){ h += '<tr><td>'+escText(s.applicant||'未指定')+'</td><td style="text-align:right">¥'+Money.format(s.total)+' ('+s.cnt+')</td></tr>'; });
    if(!d.applicant_stats.length) h += '<tr><td colspan="2" class="text-muted">暂无数据</td></tr>';
    h += '<tr><td colspan="2"><b>支出类别 Top 5</b></td></tr>';
    d.category_stats.slice(0,5).forEach(function(s){ h += '<tr><td>'+escText(s.category||'其他')+'</td><td style="text-align:right">¥'+Money.format(s.total)+'</td></tr>'; });
    if(!d.category_stats.length) h += '<tr><td colspan="2" class="text-muted">暂无数据</td></tr>';
    h += '</table>';
    document.getElementById('sumC').innerHTML = h;
  }).catch(function(e){ fundsToast('统计加载失败：'+e.message,'error'); });
}

function loadChart(type, btn){
  ct = type;
  chartDirty = false;
  chartPalette = document.documentElement.dataset.palette || '';
  var generation = ++chartRequest;
  chartAbort?.abort();
  chartAbort = new AbortController();
  document.querySelectorAll('#t-charts .btn-group .btn').forEach(function(b){ b.classList.remove('active'); });
  if(btn) btn.classList.add('active');
  document.getElementById('chartImg').hidden = true;
  document.getElementById('chartImg').style.display = 'none';
  document.getElementById('chartEmp').textContent = '正在生成图表…';
  document.getElementById('chartEmp').style.display = 'block';
  return BusinessUI.fetch('/funds/api/chart?'+new URLSearchParams({type:type,palette:chartPalette}), {signal:chartAbort.signal}).then(function(r){return r.json()}).then(function(j){
    if (generation !== chartRequest) return;
    if(j.code===0){
      document.getElementById('chartImg').src = j.data;
      document.getElementById('chartImg').hidden = false;
      document.getElementById('chartImg').style.display = 'inline';
      document.getElementById('chartEmp').style.display = 'none';
    } else {
      document.getElementById('chartEmp').textContent = j.msg || '图表加载失败，请重新点击图表类型重试';
      document.getElementById('chartEmp').style.display = 'block';
      document.getElementById('chartImg').hidden = true;
  document.getElementById('chartImg').style.display = 'none';
    }
  }).catch(function(e){
    if (generation !== chartRequest) return;
    document.getElementById('chartEmp').textContent='图表加载失败：'+e.message;
    document.getElementById('chartEmp').style.display='block';
    document.getElementById('chartImg').hidden=true;document.getElementById('chartImg').style.display='none';
  });
}

function doExport(){
  var params = collectFundsFilters();
  if (!CAN_SERVER_FILTER) {
    if (params.has('review_status')) return fundsToast('当前服务器暂不支持按审核状态导出，请选全部状态后重试。','error');
    for (var key of ['amount_min','amount_max','date_from','date_to']) params.delete(key);
  }
  return BusinessUI.download('/funds/api/export?'+params, 'funds.csv');
}

// One in-flight operation per record; restore controls even when transport fails.
handleAdd = BusinessUI.guard(handleAdd, 'funds-add', '#addF button', text=>fundsToast(text,'error'));
saveE = BusinessUI.guard(saveE, 'funds-save', '#editMd button', text=>fundsToast(text,'error'));
delR = BusinessUI.guard(delR, id=>'funds-delete:'+id, id=>document.querySelectorAll(`#tbody button[onclick^="delR(${id},"]`), text=>fundsToast(text,'error'));
reviewRecord = BusinessUI.guard(reviewRecord, id=>'funds-review:'+id, id=>document.querySelectorAll(`#tbody button[onclick^="reviewRecord(${id},"]`), text=>fundsToast(text,'error'));
edR = BusinessUI.guard(edR, id=>'funds-edit:'+id, id=>document.querySelectorAll(`#tbody button[onclick="edR(${id})"]`), text=>fundsToast(text,'error'));

let newApplicationInvoices = [];
let invoiceTransfer = null;
function invoiceSessionKey(recordId) {
  const server = window.XTYF ? (parent.XTYF || window.XTYF).config.serverUrl : location.origin;
  const member = window.XTYF_USER.memberId;
  return JSON.stringify(recordId ? ['xtyf:invoice-draft', server, member, String(recordId)]
                                 : ['xtyf:invoice-transfer', server, member]);
}
function clearInvoiceTransfer() {
  sessionStorage.removeItem(invoiceSessionKey());
  invoiceTransfer = null;
  document.getElementById('application-transfer-notice').hidden = true;
}

const expiredInvoiceNotice = '旧版发票预选已失效，请重新核对。';
function validInvoiceReference(value) {
  return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
}
function readInvoiceDraft(key) {
  const raw = sessionStorage.getItem(key);
  if (raw === null) return {added:[], removed:[]};
  let draft;
  try { draft = JSON.parse(raw); } catch {}
  if ([draft?.added, draft?.removed].every(ids => Array.isArray(ids) && ids.every(validInvoiceReference))) return draft;
  // A legacy path may now belong to another invoice. Never match it by name.
  const clean = ids => Array.isArray(ids) ? ids.filter(validInvoiceReference) : [];
  const safe = {added:clean(draft?.added), removed:clean(draft?.removed), expired:true};
  sessionStorage.setItem(key, JSON.stringify(safe));
  return safe;
}
function bindInvoiceTransfer(recordId) {
  const key = invoiceSessionKey(recordId);
  const draft = readInvoiceDraft(key);
  const added = new Set([...draft.added, ...invoiceTransfer.ids]);
  draft.added = [...added];
  draft.removed = draft.removed.filter(id => !added.has(id));
  sessionStorage.setItem(key, JSON.stringify(draft));
  clearInvoiceTransfer();
}

function setInvoiceTransferTarget(transfer, recordId) {
  const updated = {...transfer, recordId};
  sessionStorage.setItem(invoiceSessionKey(), JSON.stringify(updated));
  invoiceTransfer = updated;
}

function releaseInvoiceTransfer(transfer) {
  setInvoiceTransferTarget(transfer, null);
  document.getElementById('application-transfer-notice').textContent =
    '这笔申请已不可补票，请选择另一笔本人申请。';
}

let applicationDialog;
let applicationRequest = 0;

function applicationMoney(cents) {
  return Money.format((cents / 100n)+'.'+String(cents % 100n).padStart(2,'0'));
}

function applicationDifference(cents) {
  return cents >= 0n ? '还差 ¥'+applicationMoney(cents) : '超出 ¥'+applicationMoney(-cents);
}

function applicationTotal(invoices) {
  return invoices.reduce((sum, invoice) => sum + BigInt(invoice.amount_cents), 0n);
}

function applicationFormAmount() {
  try {
    const cents = Money.inputCents(document.getElementById('aAmt').value);
    return cents > 0n ? cents : null;
  } catch { return null; }
}

function applicationSummary(invoices, target) {
  const total = applicationTotal(invoices);
  return '已选 '+invoices.length+' 张 · 票面合计 ¥'+applicationMoney(total)+
    (target === null ? ' · 请填写实际垫付金额' : total === target ? ' · 与垫付金额一致' :
      ' · '+applicationDifference(target-total));
}

function updateApplicationSummary() {
  document.getElementById('aInvCnt').value = newApplicationInvoices.length;
  document.getElementById('new-application-summary').textContent =
    applicationSummary(newApplicationInvoices, applicationFormAmount());
}

async function applicationApi(path, options) {
  const response = await BusinessUI.fetch(path, options);
  const data = await response.json();
  if (!response.ok || data.code !== 0) {
    const error = new Error(data.msg || '无法读取申请发票');
    error.status = response.status;
    throw error;
  }
  return data;
}

async function openApplicationInvoices(recordId, preselected = []) {
  if (applicationDialog?.saving) return;
  const dialog = document.getElementById('application-invoice-dialog');
  const list = document.getElementById('application-invoice-choices');
  const summary = document.getElementById('application-invoice-summary');
  const error = document.getElementById('application-invoice-error');
  const save = document.getElementById('application-invoice-save');
  const close = document.getElementById('application-invoice-close');
  const request = ++applicationRequest;
  const path = recordId ? API+'/'+recordId+'/application-invoices' : '/funds/api/application-invoices';
  const transfer = recordId && invoiceTransfer?.mode === 'existing' && invoiceTransfer.recordId === recordId
    ? invoiceTransfer : null;
  list.textContent = '正在加载发票…';
  summary.textContent = error.textContent = '';
  save.disabled = true;
  save.hidden = false;
  applicationDialog = null;
  const discard = document.getElementById('application-invoice-discard');
  discard.hidden = true;
  if (!dialog.open) dialog.showModal();
  try {
    const result = await applicationApi(path);
    // Resolve the recorded target even if the user closed the dialog while the
    // read was in flight. A temporarily unavailable read retains its target.
    if (transfer && transfer === invoiceTransfer) {
      if (result.editable) bindInvoiceTransfer(recordId);
      else releaseInvoiceTransfer(transfer);
    }
    if (request !== applicationRequest || !dialog.open) return;
    if (!recordId && preselected.length && preselected.length <= 100) {
      newApplicationInvoices = result.data.filter(item => preselected.includes(item.selection_id));
      updateApplicationSummary();
      if (newApplicationInvoices.length === preselected.length) {
        clearInvoiceTransfer();
        dialog.close();
        return;
      }
    }
    const editable = !recordId || result.editable;
    const target = recordId ? BigInt(result.amount_cents) : applicationFormAmount();
    const chosen = new Set(editable ? preselected : []);
    if (!recordId) for (const item of newApplicationInvoices) chosen.add(item.selection_id || item.id);
    const visible = editable ? result.data : result.data.filter(item => item.selected);
    const draftKey = recordId && editable ? invoiceSessionKey(recordId) : null;
    const excluded = new Set();
    if (draftKey) {
      const draft = readInvoiceDraft(draftKey);
      if (draft.expired) error.textContent = expiredInvoiceNotice;
      for (const id of draft.added) chosen.add(id);
      for (const id of draft.removed) excluded.add(id);
      discard.hidden = false;
    }
    const inputs = [];
    list.replaceChildren();
    if (!visible.length) list.textContent = '暂无可用发票。可先登记垫付，上传后再补票。';
    for (const invoice of visible) {
      const line = document.createElement('div');
      line.className = 'd-flex align-items-center gap-2 py-1';
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.className = 'form-check-input me-2';
      input.checked = chosen.has(invoice.selection_id || invoice.id) || invoice.selected && !excluded.has(invoice.selection_id);
      input.disabled = !editable;
      label.append(input, ['¥'+applicationMoney(BigInt(invoice.amount_cents)), invoice.date, invoice.vendor,
        invoice.invoice_number || invoice.filename].filter(Boolean).join(' · '));
      const preview = document.createElement('a');
      preview.href = '/invoices/file/'+invoice.id.split('/').map(encodeURIComponent).join('/');
      preview.target = '_blank';
      preview.rel = 'noopener';
      preview.textContent = '查看原件';
      line.append(label, preview);
      list.append(line);
      inputs.push({input, invoice});
    }
    const selected = () => inputs.filter(item => item.input.checked).map(item => item.invoice);
    const update = (saving = false) => {
      const invoices = selected();
      summary.textContent = applicationSummary(invoices, target);
      save.disabled = saving || !editable || invoices.length > 100 || (target !== null && applicationTotal(invoices) > target);
      close.disabled = discard.disabled = saving;
      for (const {input} of inputs) input.disabled = saving || !editable;
    };
    const remember = () => {
      if (!draftKey) return;
      // Paths contain invoice data. Never fall back to them for browser drafts.
      const added = inputs.filter(i => i.input.checked && !i.invoice.selected).map(i => i.invoice.selection_id).filter(Boolean);
      const removed = inputs.filter(i => !i.input.checked && i.invoice.selected).map(i => i.invoice.selection_id).filter(Boolean);
      if (added.length || removed.length) sessionStorage.setItem(draftKey, JSON.stringify({added, removed}));
      else sessionStorage.removeItem(draftKey);
    };
    list.onchange = () => { if (!applicationDialog?.saving) { remember(); update(); } };
    remember();
    if (preselected.length && !recordId) clearInvoiceTransfer();
    save.hidden = !editable;
    update();
    const available = new Set(visible.map(item => item.selection_id || item.id));
    if ([...chosen, ...excluded].some(id => !available.has(id))) error.textContent = '部分发票已移走、被占用或超限，请核对。';
    applicationDialog = {path, recordId, draftKey, version:result.version, selected, update};
  } catch (failure) {
    if (transfer && transfer === invoiceTransfer && [403, 404].includes(failure.status)) {
      releaseInvoiceTransfer(transfer);
    }
    if (request !== applicationRequest || !dialog.open) return;
    list.replaceChildren();
    error.textContent = failure.message+'。请关闭后重试。';
  }
}

async function saveApplicationInvoices() {
  const active = applicationDialog;
  const dialog = document.getElementById('application-invoice-dialog');
  if (!active || active.saving || !dialog.open || document.getElementById('application-invoice-save').disabled) return;
  const invoices = active.selected();
  if (!active.recordId) {
    newApplicationInvoices = invoices;
    updateApplicationSummary();
    dialog.close();
    return;
  }
  let result;
  const error = document.getElementById('application-invoice-error');
  error.textContent = '';
  active.saving = true;
  active.update(true);
  try {
    result = await applicationApi(active.path, {method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({version:active.version, invoice_ids:invoices.map(invoice => invoice.selection_id || invoice.id)})});
  } catch (failure) {
    error.textContent = failure.message;
    return;
  } finally {
    active.saving = false;
    active.update();
  }
  // The PUT is committed. A refresh failure must not invite another save.
  dialog.close();
  applicationDialog = null;
  fundsToast(result.msg, result.ledger_sync === 'failed' ? 'error' : 'success');
  try { sessionStorage.removeItem(active.draftKey); } catch {}
  try {
    await Promise.all([reload(), window.refreshFundsBadge?.()]);
  } catch {
    fundsToast('已保存申请发票，请刷新页面核对最新状态。', 'error');
  }
}

function initializeApplicationInvoices() {
  const dialog = document.getElementById('application-invoice-dialog');
  document.getElementById('aAmt').addEventListener('input', () => {
    if (!document.getElementById('new-application-invoices').hidden) updateApplicationSummary();
  });
  document.getElementById('new-application-pick').addEventListener('click', () => openApplicationInvoices(null));
  document.getElementById('application-invoice-save').addEventListener('click', saveApplicationInvoices);
  document.getElementById('application-invoice-close').addEventListener('click', () => dialog.close());
  document.getElementById('application-invoice-discard').addEventListener('click', () => {
    if (!applicationDialog?.draftKey || applicationDialog.saving) return;
    sessionStorage.removeItem(applicationDialog.draftKey);
    dialog.close();
  });
  dialog.addEventListener('cancel', event => {if(applicationDialog?.saving) event.preventDefault();});
  document.getElementById('tbody').addEventListener('click', event => {
    const button = event.target.closest('[data-application-invoices]');
    if (!button || applicationDialog?.saving) return;
    const recordId = button.dataset.applicationInvoices;
    if (button.hasAttribute('data-application-editable') && invoiceTransfer?.mode === 'existing' && !invoiceTransfer.recordId) {
      try { setInvoiceTransferTarget(invoiceTransfer, recordId); }
      catch {
        clearInvoiceTransfer();
        fundsToast('无法带入发票，请在资金台账手动选择','error');
      }
    }
    openApplicationInvoices(recordId);
  });
  const notice = document.getElementById('application-transfer-notice');
  try {
    // Scrub paths even for drafts not reopened in this tab. A flag lets only
    // the matching account and record show the warning on their next read.
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith('["xtyf:invoice-draft",')) readInvoiceDraft(key);
    }
    const previous = sessionStorage.getItem('xtyf:invoice-transfer');
    sessionStorage.removeItem('xtyf:invoice-transfer');
    let legacy;
    try { legacy = JSON.parse(previous); } catch {}
    if (legacy && JSON.stringify(['xtyf:invoice-transfer', legacy.server, legacy.member]) === invoiceSessionKey()) {
      notice.textContent = expiredInvoiceNotice;
      notice.hidden = false;
    }
    const key = invoiceSessionKey();
    const raw = sessionStorage.getItem(key);
    if (raw) {
      let transfer;
      try { transfer = JSON.parse(raw); } catch {}
      if (Array.isArray(transfer?.ids) && transfer.ids.length && transfer.ids.every(validInvoiceReference)) {
        invoiceTransfer = transfer;
      } else {
        sessionStorage.removeItem(key);
        notice.textContent = expiredInvoiceNotice;
        notice.hidden = false;
      }
    }
  } catch { return; }
  if (invoiceTransfer?.mode === 'new') {
    document.getElementById('aT').value = '出';
    const selfFunded = document.getElementById('aSelfFunded');
    if (selfFunded) selfFunded.checked = true;
    toggleF();
    document.querySelector('[data-bs-target="#t-add"]').click();
    openApplicationInvoices(null, invoiceTransfer.ids);
  } else if (invoiceTransfer?.mode === 'existing') {
    notice.textContent = '请选择本人申请旁的「补票或换票」。';
    notice.hidden = false;
  }
}
