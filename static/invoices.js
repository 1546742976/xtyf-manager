
var App={currentPage:1,totalPages:1,selected:{},stats:null,searchTimer:null,_dupCache:null,sortBy:'date',sortOrder:'desc'};
const invoiceLocation = globalThis.XTYFLocation || globalThis.location;
const INVOICE_ALL_VIEW = IS_FINANCE && new URLSearchParams(invoiceLocation?.search).get('scope') !== 'mine';
const invoiceStatuses = INVOICE_ALL_VIEW
  ? [['已报销','accent-green'], ['正在报销','accent-orange'], ['未报销','accent-red']]
  : [['未个人报销','accent-red'], ['已个人报销','accent-green']];

function invoiceScopeQuery() { return INVOICE_ALL_VIEW ? '' : '?scope=mine'; }

function changeInvoiceView(mine) {
  invoiceLocation.assign(mine ? '/invoices/?scope=mine' : '/invoices/');
}

function invoiceStatisticsCards(stats, top) {
  const cards = [
    {label:'发票总数', value:stats.total_count, color:'accent-blue'},
    {label:'总金额', value:'¥'+Money.format(stats.total_amount), color:'accent-blue'}
  ];
  for (const [label, color] of invoiceStatuses) {
    const {count=0, amount='0.00'} = stats.status_stats?.[label] || {};
    cards.push({label, color, value:count+(top ? ' / ¥' : '张 / ¥')+Money.format(amount)});
  }
  if (top && INVOICE_ALL_VIEW) {
    const submitters = Object.keys(stats.submitter_stats || {}).filter(name => name !== '未指定');
    cards.push({label:'提交人', color:'accent-purple', value:submitters.length+' 人'});
  }
  return cards.map(card => '<div class="stat-card '+card.color+'"><div class="label">'+card.label+
    '</div><div class="value">'+card.value+'</div></div>').join('');
}
function showToast(msg,type){var t=document.getElementById('toast');t.setAttribute('role',type==='error'?'alert':'status');t.textContent=msg;t.className='toast show '+(type||'info');clearTimeout(App._toastTimer);if(type!=='error')App._toastTimer=setTimeout(function(){t.classList.remove('show')},3500)}


const invoiceDialogFocus = new WeakMap();
let invoiceDialogTrigger=null;
let invoiceClickedTrigger=null;
function invoiceOpeningControls(selector) {
  invoiceDialogTrigger=invoiceClickedTrigger||document.activeElement;
  return document.querySelectorAll(selector);
}
function openInvoiceDialog(id) {
  const dialog=document.getElementById(id);
  if(dialog.open)return;
  invoiceDialogFocus.set(dialog,invoiceDialogTrigger||document.activeElement);
  invoiceDialogTrigger=null;
  clearTimeout(App._toastTimer);document.getElementById('toast').classList.remove('show');
  BusinessUI.toast?.hide();
  dialog.showModal();
}
function closeInvoiceDialog(id) {
  const dialog=document.getElementById(id);dialog.close();
  const trigger=invoiceDialogFocus.get(dialog);
  if(trigger?.isConnected)trigger.focus();
}
function invoiceSnapshotStatus(response) {
  const box=document.getElementById('invoice-snapshot-status');if(!box)return;
  const state=response.headers?.get('X-Invoice-Snapshot-State');
  const time=response.headers?.get('X-Invoice-Snapshot-Updated-At');
  box.hidden=!state;
  if (document.documentElement?.dataset?.workspaceLayout === 'clarity') {
    const stamp = time?.replace(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?\+08:00$/, '$1 $2');
    const note = state==='updating' ? '正在处理，显示上次完成的数据' :
      state==='failed' ? '更新失败，显示上次完成的数据，请稍后刷新' : '发票数据已更新';
    box.textContent = stamp ? note + ' · ' + stamp : note;
  } else {
    box.textContent=(state==='updating'?'发票正在处理，显示上次完成的数据。':state==='failed'?'发票数据更新失败，当前显示上次完成的数据，请稍后刷新。':'发票数据已更新。')+(time?' 更新时间：'+time:'');
  }
}
function validateInvoiceAmounts(focus=false) {
  let first=null;
  BUModal._data.forEach((row,index)=>{
    if(!row.success)return;
    const input=document.querySelector('.bu-amount-'+index);if(!input)return;
    let valid=false;try{valid=Money.inputCents(input.value)>0n;}catch(_){}
    input.setAttribute('aria-invalid',String(!valid));
    input.setCustomValidity(valid?'':'请先人工补录金额，按分四舍五入后必须大于 0');
    input.closest('tr').classList.toggle('amount-required',!valid);
    const note=input.parentElement.querySelector('.amount-help');if(note){
      const over=valid && Money.inputCents(input.value)>50000n;
      note.hidden=valid && !over;
      note.textContent=over?'超出个人报销限额，可继续归档':'请先人工补录金额';
    }
    if(!valid&&!first)first=input;
  });
  if(first&&focus){first.focus();first.reportValidity();}
  return !first;
}

let invoiceStatsSerial=0;
async function loadStats(){
const serial=++invoiceStatsSerial;
let s;
try {
  const r=await BusinessUI.fetch('/invoices/api/stats'+invoiceScopeQuery());
  if(!r.ok) throw new Error('HTTP '+r.status);
  s=await r.json();
  if(serial!==invoiceStatsSerial)return;
  invoiceSnapshotStatus(r); App.stats=s;
} catch(e) {
  if(serial!==invoiceStatsSerial)return;
  showToast('发票统计加载失败：'+e.message,'error');
  return;
}
document.getElementById('statsGrid').innerHTML=invoiceStatisticsCards(s,true);
['filterMonth','filterCategory'].forEach(function(id){setOptions(id,Object.keys(s[id.replace('filter','').toLowerCase()+'_stats']||{}).sort().reverse())});
try { await loadInvoiceOwners(); } catch (error) { showToast(error.message, 'error'); }
}
function setOptions(id,arr){
  const select=document.getElementById(id);
  if(!select)return;
  const current=select.value;
  // Deleting the last invoice in a category must not silently change the filter.
  if(current&&!arr.includes(current))arr.push(current);
  select.replaceChildren(select.options[0],...arr.map(value=>new Option(value,value,false,value===current)));
}


var INVOICE_SORT_DEFAULT_DESC={date:true,month:true,amount:true};
function syncInvoiceSortControls(){
var selector=document.getElementById('invoiceSortBy'),direction=document.getElementById('invoiceSortDirection');
if(selector)selector.value=App.sortBy;
if(direction){direction.textContent=App.sortOrder==='desc'?'降序 ↓':'升序 ↑';direction.title=App.sortOrder==='desc'?'当前降序，点击切换升序':'当前升序，点击切换降序'}
document.querySelectorAll('th[data-sort]').forEach(function(th){
var active=th.getAttribute('data-sort')===App.sortBy;
th.setAttribute('aria-sort',active?(App.sortOrder==='desc'?'descending':'ascending'):'none');
var indicator=th.querySelector('.sort-indicator');
if(indicator)indicator.textContent=active?(App.sortOrder==='desc'?' ↓':' ↑'):'';
});
}
function setInvoiceSort(field){
if(App.sortBy===field)App.sortOrder=App.sortOrder==='desc'?'asc':'desc';
else {App.sortBy=field;App.sortOrder=INVOICE_SORT_DEFAULT_DESC[field]?'desc':'asc'}
syncInvoiceSortControls();loadInvoices(1);
}
function selectInvoiceSort(field){
if(!field||field===App.sortBy)return;
App.sortBy=field;App.sortOrder=INVOICE_SORT_DEFAULT_DESC[field]?'desc':'asc';
syncInvoiceSortControls();loadInvoices(1);
}
function toggleInvoiceSortOrder(){
App.sortOrder=App.sortOrder==='desc'?'asc':'desc';
syncInvoiceSortControls();loadInvoices(1);
}

let invoiceRequestSerial=0;
async function loadInvoices(page,highlightDups){
page=page||1;App.currentPage=page;
const serial=++invoiceRequestSerial;
var p=new URLSearchParams(invoiceScopeQuery());
['filterStatus','filterMonth','filterCategory'].forEach(function(id){var el=document.getElementById(id);if(el&&el.value)p.set(id.replace('filter','').toLowerCase(),el.value)});
var ownerFilter=document.getElementById('filterSubmitter').value;if(ownerFilter)p.set('submitter_id',ownerFilter);
if(document.getElementById('filterOwnership')?.checked)p.set('ownership','unresolved');
var df=document.getElementById('filterDateFrom'),dt=document.getElementById('filterDateTo');
if(df.value)p.set('date_from',df.value);
if(dt.value)p.set('date_to',dt.value);
var kw=document.getElementById('searchInput').value.trim();
if(kw)p.set('search',kw);
p.set('sort_by',App.sortBy);p.set('sort_order',App.sortOrder);
p.set('page',page);p.set('per_page','50');
let data;
try {
  var r=await BusinessUI.fetch('/invoices/api/invoices?'+p.toString());
  if (!r.ok) {const error=await r.json();throw new Error(error.error||'请求失败（'+r.status+'）');}
  data=await r.json();
  if (!data || !Array.isArray(data.data)) throw new Error('数据格式错误');
} catch(e) {
  if(serial===invoiceRequestSerial) showToast('发票列表加载失败：'+e.message,'error');
  return;
}
if(serial!==invoiceRequestSerial) return;
invoiceSnapshotStatus(r);
App.totalPages=Math.ceil(data.total/data.per_page)||1;
if(page>App.totalPages)return loadInvoices(App.totalPages,highlightDups);
App.pageRevisions = new Map(data.data.map(inv => [inv.id,inv.revision]));
var tb=document.getElementById('invoiceTableBody'),em=document.getElementById('emptyMsg');

var dupPaths=highlightDups?Object.values(App._dupCache||{}).flat():[];

if(data.data.length===0){tb.innerHTML='';em.style.display='block'}else{em.style.display='none';
tb.innerHTML=data.data.map(function(inv){
var sc=App.selected[inv.id]?' row-selected':'';
if(dupPaths.length&&dupPaths.indexOf(inv.rel_path)>=0)sc+=' row-dup';
var ah=Money.compare(inv.amount,'0.00')>0?'\xA5'+Money.format(inv.amount):'<span class="amount-col missing">\xA50.00</span>';
if(Money.compare(inv.amount,'500.00')>0)ah+='<small class="d-block">超出个人报销限额</small>';
if(inv.source==='人工修正')ah+='<small class="invoice-corrected">人工修正</small>';
var eid = escHtml(inv.id);
var erp = escHtml(inv.rel_path||'');
var subHtml=inv.submitter?'<span class="clickable" data-invoice-detail="'+eid+'">'+escHtml(inv.submitter)+'</span>':'<span style="color:#ccc;cursor:pointer" data-invoice-detail="'+eid+'">-</span>';
if(inv.ownership_unresolved)subHtml+=' <small>待确认</small>';else subHtml+=' <small>#'+Number(inv.submitter_id)+'</small>';
var invNum=inv.invoice_number?('<span class="clickable" title="'+escHtml(inv.invoice_number)+'">'+escHtml(inv.invoice_number.substring(inv.invoice_number.length-8))+'</span>'):'-';
var scol = ['已报销','已个人报销'].includes(inv.status)?'#e6f4ea':inv.status==='正在报销'?'#fef7e0':'#fce8e6';
var unsel = inv.status==='未报销'?' selected':'';
var insel = inv.status==='正在报销'?' selected':'';
var resel = inv.status==='已报销'?' selected':'';
return '<tr class="'+sc+'" data-id="'+escHtml(inv.id)+'">'+
'<td class="col-check"><input aria-label="选择发票 '+eid+'" type="checkbox" '+(App.selected[inv.id]?'checked':'')+' data-invoice-select="'+eid+'"></td>'+
'<td><span class="month-label">'+escHtml(inv.month)+'</span></td>'+
'<td>'+escHtml(inv.date||'-')+'</td>'+
'<td>'+(INVOICE_ALL_VIEW?'<select aria-label="发票状态" class="inline-select" data-invoice-status="'+eid+'" data-saved-status="'+escHtml(inv.status)+'" style="background:'+scol+'"><option value="\u672a\u62a5\u9500"'+unsel+'>\u672a\u62a5\u9500</option><option value="\u6b63\u5728\u62a5\u9500"'+insel+'>\u6b63\u5728\u62a5\u9500</option><option value="\u5df2\u62a5\u9500"'+resel+'>\u5df2\u62a5\u9500</option></select>':'<span class="badge" style="background:'+scol+'">'+escHtml(inv.status)+'</span>')+(inv.personal_progress && inv.personal_progress!==inv.status ? '<small class="d-block">'+escHtml(inv.personal_progress)+'</small>' : '')+(inv.archive_status ? '<small class="d-block">归档：'+escHtml(inv.archive_status)+'</small>' : '')+'</td>'+
'<td>'+subHtml+'</td>'+
'<td>'+escHtml(inv.category||'-')+'</td>'+
'<td><span class="clickable" data-invoice-file="'+erp+'">'+escHtml(inv.vendor)+'</span></td>'+
'<td class="amount-col">'+ah+'</td>'+
'<td style="font-size:10px">'+invNum+'</td>'+
'<td><button class="btn-sm" data-invoice-file="'+erp+'">\u6253\u5f00</button> <button class="btn-sm" data-invoice-detail="'+eid+'">'+(INVOICE_ALL_VIEW?'\u7f16\u8f91':'\u67e5\u770b')+'</button></td></tr>';
}).join('');document.getElementById('selectAll').checked=false}
renderPagination(data.total,page);updateBatchBar()
}
function bindInvoiceTable(){
var table=document.getElementById('invoiceTableBody');
table.addEventListener('click',function(event){
  var file=event.target.closest('[data-invoice-file]');
  var detail=event.target.closest('[data-invoice-detail]');
  if(file)openFile(file.dataset.invoiceFile);
  else if(detail)DetailModal.open(detail.dataset.invoiceDetail);
});
table.addEventListener('change',function(event){
  var select=event.target.closest('[data-invoice-select]');
  var status=event.target.closest('[data-invoice-status]');
  if(select)toggleOne(select.dataset.invoiceSelect,select.checked);
  else if(status)quickSetStatus(status.dataset.invoiceStatus,status.value);
});
}
function applyFilters(){loadInvoices(1);loadStats()}
function debounceSearch(){clearTimeout(App.searchTimer);App.searchTimer=setTimeout(function(){loadInvoices(1)},400)}
function renderPagination(total,page){var pg=document.getElementById('pagination'),tp=App.totalPages;if(tp<=1){pg.innerHTML='';return}var h='<span class="info">共 '+total+' 条 / '+tp+' 页</span>';h+='<button '+(page<=1?'disabled':'')+' onclick="loadInvoices('+(page-1)+')">上一页</button>';for(var i=1;i<=tp;i++){if(i===1||i===tp||(i>=page-2&&i<=page+2))h+='<button class="'+(i===page?'active':'')+'" onclick="loadInvoices('+i+')">'+i+'</button>';else if(i===page-3||i===page+3)h+='<span>...</span>'}h+='<button '+(page>=tp?'disabled':'')+' onclick="loadInvoices('+tp+')">末页</button>';pg.innerHTML=h}

function toggleOne(id,checked){
  if(checked) App.selected[id]=App.pageRevisions?.get(id)||true;
  else delete App.selected[id];
  updateBatchBar();
}
function toggleSelectAll(){
  const checked=document.getElementById('selectAll').checked;
  for(const cb of document.querySelectorAll('#invoiceTableBody [data-invoice-select]')){
    cb.checked=checked;
    toggleOne(cb.dataset.invoiceSelect,checked);
  }
}
function updateBatchBar(){var b=document.getElementById('batchBar'),n=Object.keys(App.selected).length;if(n>0){b.classList.add('show');document.getElementById('batchCount').textContent='已选 '+n+' 张'}else{b.classList.remove('show')}}
function clearSelection(){App.selected={};window.InvoiceCorrections?.resetBatch();updateBatchBar();loadInvoices(App.currentPage)}
function escHtml(s){return BusinessUI.escape(s)}

async function doBatchUpdate(){
var ids=Object.keys(App.selected);if(!ids.length)return;
var u={},st=document.getElementById('batchStatus'),su=document.getElementById('batchSubmitter');
if(st.value)u.status=st.value;
if(su.value)u.submitter_id=Number(su.value);
if(!Object.keys(u).length){showToast('请选择要修改的字段','error');return}
const revisions = ids.every(id=>typeof App.selected[id]==='string') ? App.selected : undefined;
var r=await BusinessUI.fetch('/invoices/api/invoice/batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids,updates:u,revisions})});
var d=await r.json();
if(d.success){
  showToast('已更新 '+d.count+' 张'+(d.moved?'，已移动 '+d.moved+' 个文件':''),'success');
  InvoiceCorrections.changed();
}else{showToast(d.error||'批量更新失败','error')}
}

async function quickSetStatus(id,status){
var control=[...document.querySelectorAll('[data-invoice-status]')].find(el=>el.dataset.invoiceStatus===String(id));
try{
var r=await BusinessUI.fetch('/invoices/api/invoice/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,status,revision:App.pageRevisions?.get(id)})});
var d=await r.json();
if(!d.success)throw new Error(d.error||'状态更新失败');
if(control)control.dataset.savedStatus=status;
if(App.selected[id])toggleOne(id,false);
App.stats=null;loadStats();loadInvoices(App.currentPage);showToast(d.moved?'状态已更新，文件已移动':'状态已更新','success');
}catch(error){if(control)control.value=control.dataset.savedStatus;throw error}}

// ====== 进度条 ======
var Progress={show:function(msg){document.getElementById('progressText').textContent=msg||'处理中...';document.getElementById('progressFill').style.width='0%';document.getElementById('progressPercent').textContent='0%';document.getElementById('progressBar').style.display='block'},update:function(pct,msg){document.getElementById('progressFill').style.width=(pct||0)+'%';document.getElementById('progressPercent').textContent=Math.round(pct||0)+'%';if(msg)document.getElementById('progressText').textContent=msg},hide:function(){document.getElementById('progressBar').style.display='none'}};

// ====== XMLHttpRequest 工具 ======
function xhrUpload(url,formData,onProgress){
return new Promise(function(resolve,reject){
var xhr=new XMLHttpRequest();
xhr.open('POST',url);
xhr.setRequestHeader('X-CSRF-Token',document.querySelector('meta[name="csrf-token"]').content);
xhr.upload.onprogress=function(e){if(e.lengthComputable&&onProgress)onProgress(Math.round(e.loaded/e.total*100))};
xhr.onload=function(){try{var data=JSON.parse(xhr.responseText);if(xhr.status<200||xhr.status>=300){reject(new Error(data.error||'上传失败（'+xhr.status+'）'));return}resolve(data)}catch(e){reject(new Error('上传响应异常，请核对后重试'))}};
xhr.onerror=function(){reject(new Error('网络错误'))};
xhr.ontimeout=function(){reject(new Error('请求超时'))};
xhr.onabort=function(){reject(new Error('上传已中断，请重新选择文件'))};
xhr.timeout=180000;
xhr.send(formData);
});}

// ====== 拖入 ======
var dropZone=document.getElementById('dropZone');
dropZone.addEventListener('dragover',function(e){e.preventDefault();dropZone.classList.add('drag-over')});
dropZone.addEventListener('dragleave',function(){dropZone.classList.remove('drag-over')});
dropZone.addEventListener('drop',function(e){e.preventDefault();dropZone.classList.remove('drag-over');handleFiles(e.dataTransfer.files)});
// Replace the template's legacy onchange handler instead of uploading twice.
document.getElementById('fileInput').onchange=function(){handleFiles(this.files);this.value=''};

async function handleFiles(files){
if(!files||!files.length)return;
var pdfs=[];for(var i=0;i<files.length;i++){if(files[i].name.toLowerCase().endsWith('.pdf'))pdfs.push(files[i])}
if(!pdfs.length){showToast('请选择PDF文件','error');return}

if(pdfs.length===1){
var fd=new FormData();fd.append('file',pdfs[0]);
Progress.show('上传并解析: '+pdfs[0].name);
try{
var d=await xhrUpload('/invoices/api/upload',fd,function(pct){Progress.update(pct,'上传中 '+pct+'%')});
Progress.update(90,'AI解析中...');
Progress.hide();
if(d.success){await quickConfirm(d)}else{showToast(d.error,'error')}
}catch(e){Progress.hide();showToast('上传失败: '+e.message,'error')}
}else{
Progress.show('准备上传 '+pdfs.length+' 个PDF');
var fd2=new FormData();
for(var j=0;j<pdfs.length;j++)fd2.append('files',pdfs[j]);
try{
var d2=await xhrUpload('/invoices/api/upload/batch',fd2,function(pct){
Progress.update(Math.min(pct*0.6,60),'上传中 '+pct+'% ('+pdfs.length+'个文件)');
});
Progress.update(80,'AI解析发票信息...');
setTimeout(function(){Progress.update(90,'完成解析')},200);
Progress.hide();
if(d2.success){await BUModal.open(d2.results)}else{showToast('上传失败: '+(d2.error||'未知错误'),'error')}
}catch(e){Progress.hide();showToast('上传失败: '+e.message,'error')}
}
}

function cleanupTmp(paths){if(!paths||!paths.length)return;BusinessUI.fetch('/invoices/api/upload/cleanup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tmp_paths:paths})}).then(async r=>{if(!r.ok)throw new Error((await r.json()).error)}).catch(e=>showToast('临时文件清理未完成：'+e.message,'error'))}

function duplicateOverride(result,label){
if(!result||!result.has_duplicate)return false;
if(!INVOICE_ALL_VIEW){showToast(label+' 疑似重复发票，只有财务可以确认入库','error');return false}
return confirm('检测到可能的重复发票，仍要入库吗？');
}
async function quickConfirm(d){
if(INVOICE_ALL_VIEW){await BUModal.open([d]);return}
var body={tmp_path:d.tmp_path,original_name:d.original_name,month:d.info.month||'未归类',status:'未报销',submitter_id:Number(ME_ID),category:d.info.category||'',notes:'',amount:d.info.amount||'0.00',vendor:d.info.vendor||'',date:d.info.date||'',invoice_number:d.info.invoice_number||'',allow_duplicate:duplicateOverride(d,'该发票')};
Progress.show('正在入库...');
try{var r=await BusinessUI.fetch('/invoices/api/upload/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});var dd=await r.json();Progress.hide();if(dd.success){showInvoiceUploadActions([{...dd,path:dd.rel_path,status:'ok'}]);showToast(dd.message,'success');App.stats=null;loadStats();loadInvoices(1)}else if(dd.code==='DUPLICATE'){showToast('存在重复发票，已拦截','error');cleanupTmp([d.tmp_path])}else{throw new Error(dd.error||'入库失败')}}
catch(e){Progress.hide();await BUModal.open([d]);showToast('入库结果未确认，请先核对列表；确认信息已保留：'+e.message,'error')}
}

// ====== 批量上传弹窗 ======
var BUModal={
_data:[],
open:async function(results){
BUModal._data=results;
try{await loadInvoiceOwners()}catch(error){
openInvoiceDialog('batchUploadModal');
document.getElementById('buTotal').textContent=results.length;
document.getElementById('buTbody').innerHTML='<tr><td colspan="10">提交人加载失败，上传文件已保留。<button type="button" data-retry-upload-owners>重新加载</button></td></tr>';
BUModal._ownersFailed=true;
showToast(error.message,'error');return
}
BUModal._ownersFailed=false;
document.getElementById('buTotal').textContent=results.length;
document.getElementById('buSubmitter').value='';
var tbody=document.getElementById('buTbody');
tbody.innerHTML=results.map(function(r,idx){
if(!r.success)return '<tr><td>'+(idx+1)+'</td><td colspan="9" style="color:#d93025">'+escHtml(r.original_name)+': '+escHtml(r.error)+'</td></tr>';
var d=r.info||{};
var dupClass=r.has_duplicate?' dup-row':'';
var dupInfo=r.has_duplicate?'<span class="badge tag-dup" title="'+r.duplicates.map(function(dd){return escHtml(dd.path)}).join('\n')+'">重复!</span>':'-';
return '<tr class="'+dupClass+'">'+
'<td>'+(idx+1)+'</td>'+
'<td title="'+escHtml(r.original_name)+'">'+escHtml(r.original_name.substring(0,25))+'</td>'+
'<td><input type="number" step="any" min="0" title="金额按分四舍五入" value="'+escHtml(d.amount||'')+'" style="width:70px" aria-label="第 '+(idx+1)+' 张发票金额" class="bu-amount-'+idx+'"><small class="amount-help">请先人工补录金额</small></td>'+
'<td><input type="text" value="'+escHtml(d.date||'')+'" style="width:90px" aria-label="第 '+(idx+1)+' 张发票日期" class="bu-date-'+idx+'"></td>'+
'<td><input type="text" value="'+escHtml(d.month||'')+'" style="width:55px" aria-label="第 '+(idx+1)+' 张发票月份" class="bu-month-'+idx+'"></td>'+
'<td><input type="text" value="'+escHtml(d.vendor||'')+'" style="width:120px" aria-label="第 '+(idx+1)+' 张发票供应商" class="bu-vendor-'+idx+'"></td>'+
'<td><input type="text" value="'+escHtml(d.invoice_number||'')+'" style="width:100px" aria-label="第 '+(idx+1)+' 张发票发票号码" class="bu-inum-'+idx+'"></td>'+
'<td><input type="text" value="'+escHtml(d.category||'')+'" style="width:60px" aria-label="第 '+(idx+1)+' 张发票类别" class="bu-cat-'+idx+'"></td>'+
'<td><select aria-label="提交人" style="min-width:100px" class="bu-sub-'+idx+'"'+(INVOICE_ALL_VIEW?'':' disabled')+'>'+invoiceOwnerOptions(INVOICE_ALL_VIEW?(r.submitter_id||''):ME_ID,'使用统一提交人')+'</select></td>'+
'<td>'+dupInfo+'</td></tr>';
}).join('');
validateInvoiceAmounts();
openInvoiceDialog('batchUploadModal');
},
close:function(){
if(BUModal._saving)return;
closeInvoiceDialog('batchUploadModal');
var paths=BUModal._data.filter(function(r){return r.success}).map(function(r){return r.tmp_path});
BUModal._data=[];
cleanupTmp(paths);
},
confirm:async function(){
if(BUModal._ownersFailed){showToast('请先重新加载提交人，再确认入库','error');return}
if(!validateInvoiceAmounts(true)){showToast('请先补录所有发票金额，按分四舍五入后必须大于 0','error');return}
var dupN=BUModal._data.filter(function(r){return r.success&&r.has_duplicate}).length;
if(dupN>0&&!confirm('有 '+dupN+' 张疑似重复发票，仍要入库吗？'+(INVOICE_ALL_VIEW?'':'（非财务账号的重复发票会被拦截）')))return;
var globalSub=INVOICE_ALL_VIEW?document.getElementById('buSubmitter').value:String(ME_ID);
var globalStatus=INVOICE_ALL_VIEW?document.getElementById('buStatus').value:'未报销';
var items=[];
for(var i=0;i<BUModal._data.length;i++){
var r=BUModal._data[i];
if(!r.success)continue;
var sub=document.querySelector('.bu-sub-'+i);
items.push({tmp_path:r.tmp_path,original_name:r.original_name,status:globalStatus,submitter_id:Number((sub&&sub.value)||globalSub),category:document.querySelector('.bu-cat-'+i).value,notes:'',amount:document.querySelector('.bu-amount-'+i).value||'0.00',vendor:document.querySelector('.bu-vendor-'+i).value,date:document.querySelector('.bu-date-'+i).value,month:document.querySelector('.bu-month-'+i).value||'未归类',invoice_number:document.querySelector('.bu-inum-'+i).value,allow_duplicate:INVOICE_ALL_VIEW&&Boolean(r.has_duplicate)});
}
if(!items.every(function(it){return it.submitter_id>0})){showToast('请选择每张发票的提交人或统一提交人','error');return}
Progress.show('正在入库 '+items.length+' 张发票...');
try{
var r2=await BusinessUI.fetch('/invoices/api/upload/confirm/batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({items:items})});
var d2=await r2.json();
Progress.hide();
if(d2.success){
showInvoiceUploadActions(d2.results||[]);
var failed=new Map((d2.results||[]).filter(item=>item.status==='error').map(item=>[item.tmp_path,item]));
if(failed.size){
  var remaining=BUModal._data.filter(item=>failed.has(item.tmp_path)).map(item=>{
    var edited=items.find(x=>x.tmp_path===item.tmp_path);
    var failure=failed.get(item.tmp_path);
    var retry={...item,submitter_id:edited.submitter_id,info:{...item.info,...edited}};
    if(failure.code==='DUPLICATE'){
      retry.has_duplicate=true;
      retry.duplicates=failure.duplicates||[];
    }
    return retry;
  });
  await BUModal.open(remaining);
  showToast(d2.message+'；失败条目及已填内容已保留，请修改后重试','error')
}else{BUModal._saving=false;BUModal.close();showToast(d2.message,'success')}
App.stats=null;loadStats();loadInvoices(1)}
else{showToast(d2.error||'入库失败','error')}
}catch(e){Progress.hide();showToast('入库失败: '+e.message,'error')}
}
};
document.getElementById('batchUploadModal').addEventListener('click',function(e){if(e.target===this)BUModal.close()});
document.getElementById('batchUploadModal').addEventListener('click',function(e){if(e.target.closest('[data-retry-upload-owners]'))BusinessUI.action('invoice-upload-owners',[e.target],()=>BUModal.open(BUModal._data),text=>showToast(text,'error'))});

// ====== 持久化任务列表；网站和客户端使用同一个可暂停轮询器 ======
var InvoiceJobs={
  names:{scan_dups:'查重',organize:'整理文件',refresh:'刷新 PDF 金额',delete_dups:'删除重复'},
  states:{queued:'排队中',running:'执行中',done:'已完成',error:'失败',interrupted:'执行中断'},
  monitor:null,
  jobs:[],
  previewCount:3,
  expanded:false,
  render:function(jobs,emptyText='暂无后台任务'){
    this.jobs=jobs;
    const list=document.getElementById('invoiceJobsList');
    const toggle=document.getElementById('invoiceJobsToggle');
    const extra=Math.max(0,jobs.length-this.previewCount);
    toggle.hidden=!extra;
    toggle.setAttribute('aria-expanded',String(this.expanded));
    toggle.textContent=this.expanded?'收起记录':'展开其余 '+extra+' 条';
    if(!jobs.length){
      list.textContent=emptyText;
      return;
    }
    const visible=this.expanded?jobs:jobs.slice(0,this.previewCount);
    const html=visible.map(job=>{
      const active=job.status==='queued'||job.status==='running';
      const date=new Date(job.created_at*1000).toLocaleString();
      const message=job.message && job.message!=='完成' ? '<small>'+escHtml(job.message)+'</small>' : '';
      return '<div class="invoice-job-row" data-status="'+escHtml(job.status)+'">'+
        '<div class="invoice-job-info"><strong>'+escHtml(this.names[job.type]||job.type)+'</strong>'+
        '<span class="invoice-job-state">'+escHtml(this.states[job.status]||job.status)+' · '+Number(job.progress)+'%</span>'+
        '<small>'+escHtml(job.actor_name)+' · '+escHtml(date)+'</small>'+message+'</div>'+
        '<button type="button" class="btn-sm" data-job-id="'+escHtml(job.id)+'">查看'+(active?'进度':'结果')+'</button></div>';
    }).join('');
    if(list.innerHTML!==html)list.innerHTML=html;
  },
  resetButtons:function(){
    var organize=document.getElementById('organizeBtn'),refresh=document.getElementById('refreshBtn');
    if(organize){organize.disabled=false;organize.textContent='整理文件'}
    if(refresh){refresh.disabled=false;refresh.textContent='刷新PDF金额'}
  },
  load:function(){
    if(!INVOICE_ALL_VIEW)return;
    if(!InvoiceJobs.monitor)InvoiceJobs.monitor=InvoiceJobPolling.create({
      fetch:(url,options)=>BusinessUI.fetch(url,options),
      enabled:()=>!document.hidden&&navigator.onLine!==false,
      onList:jobs=>InvoiceJobs.render(jobs),
      onResult:(id,data,callback)=>InvoiceJobs.finish(id,data,callback),
      onError:error=>InvoiceJobs.render([],error.message+'，稍后自动重试'),
      onAuth:()=>{InvoiceJobs.render([],'请重新登录并确认财务权限后刷新页面');InvoiceJobs.resetButtons();}
    });
    return InvoiceJobs.monitor.refresh();
  },
  watch:function(id,onResult){
    InvoiceJobs.load();
    return InvoiceJobs.monitor.watch(id,onResult);
  },
  finish:function(id,data,onResult){
    InvoiceJobs.resetButtons();
    if(data.status==='done'){
      var result=data.result||{};
      if(result.failed||result.errors){
        App.stats=null;loadStats();loadInvoices(App.currentPage);
        InvoiceJobs.showResult(data);showToast('任务完成，部分项目失败，请查看结果','error');
      }else if(onResult)onResult(data);
      else{App.stats=null;loadStats();loadInvoices(App.currentPage);InvoiceJobs.showResult(data)}
    }else{showToast(data.message||'任务执行失败','error');InvoiceJobs.showResult(data)}
  },
  view:async function(id){
    try{
      var response=await BusinessUI.fetch('/invoices/api/job/'+encodeURIComponent(id));
      var job=await response.json();if(!response.ok)throw new Error(job.error||'任务读取失败');
      if(job.status==='queued'||job.status==='running'){
        InvoiceJobs.watch(id);showToast(job.message+' · '+job.progress+'%','info');
      }else if(job.type==='scan_dups'&&job.status==='done')showDuplicateResult(job);
      else InvoiceJobs.showResult(job);
    }catch(error){showToast(error.message,'error')}
  },
  showResult:function(job){
    var result=job.result||{},lines=[];
    var labels={moved:'移动文件',skipped:'跳过文件',errors:'失败项目',empty_dirs_removed:'清理空目录',total:'发票总数',pdf_extracted:'识别金额',deleted:'删除文件',failed:'失败文件',groups:'重复组',dup_count:'重复项目'};
    Object.keys(labels).forEach(function(key){if(result[key]!==undefined)lines.push(labels[key]+'：'+result[key])});
    (result.details||[]).forEach(function(item){lines.push(String(item))});
    (result.failed_details||[]).forEach(function(item){lines.push(item.path+'：'+item.error)});
    if(result.deleted_paths&&result.deleted_paths.length)lines.push('已删除文件（最多显示 50 项）：',...result.deleted_paths);
    document.getElementById('invoiceJobModalTitle').textContent=(InvoiceJobs.names[job.type]||'后台任务')+' · '+(InvoiceJobs.states[job.status]||'结果');
    document.getElementById('invoiceJobResultMessage').textContent=job.message||result.error||'';
    document.getElementById('invoiceJobResultDetails').textContent=lines.join('\n');
    openInvoiceDialog('invoiceJobModal');
  }
};
async function startJob(type,onResult,scanId){
  try{
    var response=await BusinessUI.fetch('/invoices/api/job/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({type:type,scan_id:scanId})});
    var data=await response.json();if(!response.ok||!data.job_id)throw new Error(data.error||'启动失败');
    InvoiceJobs.watch(data.job_id,onResult);
    showToast(data.created?'任务已提交，可在后台任务中查看':'已有同类任务，已连接到当前任务','info');
    return true;
  }catch(error){showToast('启动失败：'+error.message,'error')}
  finally{InvoiceJobs.resetButtons()}
}

// ====== 查重 ======
function scanDuplicates(){return startJob('scan_dups',showDuplicateResult)}
function showDuplicateResult(data){
var res=data.result||{};
var dups=res.duplicates||{};
var dupCount=res.dup_count||0;
var allPaths=res.all_dup_paths||[];
App._dupCache=allPaths.length?{_all:allPaths}:null;
if(dupCount===0){
showToast('未发现重复发票','success');
loadInvoices(App.currentPage,false);
}else{
var msg='发现 '+dupCount+' 个重复项（'+Object.keys(dups).length+' 组）';
if(allPaths.length>0)msg+='，'+allPaths.length+' 个文件已高亮';
showToast(msg,'error');
loadInvoices(App.currentPage,true);
// 显示删除确认弹窗
if(!Array.isArray(res.delete_paths)){showToast('旧查重记录缺少删除清单，请重新查重','error');return}
DelDupModal.show(dups, res.delete_paths, data.id);
}
}

var DelDupModal={
_data:null,
show:function(dups, deletePaths, scanId){
var targets=new Set(deletePaths);
DelDupModal._data=targets.size?{scanId:scanId,count:targets.size}:null;
document.getElementById('delDupCount').textContent=Object.keys(dups).length+' 组重复发票，待删除 '+targets.size+' 个文件';
document.getElementById('delDupConfirm').hidden=!targets.size;
var list=[];
Object.entries(dups).forEach(function(e){
var num=e[0];
var paths=e[1];
list.push('<div style="margin-bottom:6px;padding:4px 8px;background:#fff8e1;border-radius:4px"><b>发票号:</b> '+escHtml(num)+' ('+paths.length+'个文件)</div>');
paths.forEach(function(p){
if(!targets.has(p))list.push('<div style="margin-left:16px;color:#0d904f">  \u2714 保留: '+escHtml(p)+'</div>');
else list.push('<div style="margin-left:16px;color:#d93025">  \u2716 删除: '+escHtml(p)+'</div>');
});
});
document.getElementById('delDupList').innerHTML=list.join('');
openInvoiceDialog('delDupModal');
},
close:function(){
closeInvoiceDialog('delDupModal');
DelDupModal._data=null;
},
confirm:async function(){
var preview=DelDupModal._data;
if(!preview||!confirm('确定删除清单中的 '+preview.count+' 个重复文件吗？此操作不可恢复！'))return;
var started=await startJob('delete_dups', function(data){
showToast('已删除 '+data.result.deleted+' 个重复文件','success');
App._dupCache=null;
App.stats=null;
loadStats();
loadInvoices(1,false);
},preview.scanId);
if(started)DelDupModal.close();
}
};
document.getElementById('delDupModal').addEventListener('click',function(e){if(e.target===this)DelDupModal.close()});

// ====== 详情弹窗 ======
var DetailModal={
_id:'',
open:async function(id){var r=await BusinessUI.fetch('/invoices/api/invoices?'+new URLSearchParams({id,...(INVOICE_ALL_VIEW?{}:{scope:'mine'})})),d=await r.json();if(!r.ok)throw new Error(d.error||'发票详情加载失败');if(!Array.isArray(d.data))throw new Error('发票详情响应格式异常，请重试');var inv=d.data.length?d.data[0]:null;if(!inv){showToast('未找到发票','error');return}DetailModal._id=id;
document.getElementById('detMonth').value=inv.month;
document.getElementById('detDate').value=inv.date||'';
document.getElementById('detStatus').value=inv.status||'未报销';
document.getElementById('detReimbursedDate').value=inv.reimbursed_date||'';
try{await loadInvoiceOwners()}catch(error){showToast(error.message,'error');return}
document.getElementById('detSubmitter').innerHTML=invoiceOwnerOptions(inv.submitter_id||0,!inv.submitter_id&&inv.submitter?'待确认：'+inv.submitter:'待确认 / 未指定',true);
const ownerSelect=document.getElementById('detSubmitter');
ownerSelect.value=String(inv.submitter_id||0);
document.getElementById('detCategory').value=inv.category||'';
document.getElementById('detVendor').value=inv.vendor;
document.getElementById('detAmount').value='\xA5'+Money.format(inv.amount);
document.getElementById('detNotes').value=inv.notes||'';window.FormControls?.refresh(document.getElementById('detNotes'));
document.getElementById('detInvNum').value=inv.invoice_number||'';
document.getElementById('detTags').value=(inv.tags||[]).join(', ');
document.getElementById('detFilename').value=inv.filename;
document.getElementById('detSource').value=inv.source||'未知';
document.getElementById('detPath').value=inv.rel_path||'';
DetailModal._revision=inv.revision;
window.InvoiceCorrections?.detail(inv);
DetailModal._initialFields=DetailModal.fields();
openInvoiceDialog('detailModal');
document.querySelectorAll('#detailModal .modal-content,#detailModal .detail-grid').forEach(el=>{el.scrollTop=0});},
close:function(){if(DetailModal._saving)return;closeInvoiceDialog('detailModal');DetailModal._id=''},
fields:function(){
  const owner=document.getElementById('detSubmitter');
  return {
    month:document.getElementById('detMonth').value.trim(),
    date:document.getElementById('detDate').value,
    status:document.getElementById('detStatus').value,
    submitter_id:owner.disabled||!owner.value ? undefined : Number(owner.value),
    notes:document.getElementById('detNotes').value.trim(),
    category_override:document.getElementById('detCategory').value.trim(),
    reimbursed_date:document.getElementById('detReimbursedDate').value,
    invoice_number:document.getElementById('detInvNum').value.trim(),
    tags:document.getElementById('detTags').value.split(',').map(s=>s.trim()).filter(Boolean)
  };
},
save:async function(){
  // Only a deliberate month/status edit may refile a legacy invoice.
  const changes={};
  for(const [key,value] of Object.entries(DetailModal.fields())){
    if(value!==undefined && JSON.stringify(value)!==JSON.stringify(DetailModal._initialFields[key])){
      changes[key]=value;
    }
  }
  if(!Object.keys(changes).length){
    DetailModal._saving=false;
    DetailModal.close();
    return;
  }
  await DetailModal.update(changes,'保存成功');
},
clearMeta:async function(){
  if(!confirm('确定要清除提交人、备注、类别、报销日期、标签和发票号码？金额和变更记录会保留。'))return;
  await DetailModal.update({submitter_id:0,notes:'',category_override:'',reimbursed_date:'',tags:[],invoice_number:''},'已清除');
},
update:async function(fields,notice){
  const response=await BusinessUI.fetch('/invoices/api/invoice/update',{
    method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({id:DetailModal._id,revision:DetailModal._revision,...fields})
  });
  const data=await response.json();
  if(!data.success)throw Error(data.error||'发票保存失败');
  DetailModal._saving=false;
  DetailModal.close();
  InvoiceCorrections.changed();
  showToast(notice+(data.moved?'，文件已移动':''),'success');
}
};
document.getElementById('detailModal').addEventListener('click',function(e){if(e.target===this)DetailModal.close()});

// ====== 统计弹窗 (精简) ======
var StatsModal={show:async function(){
if(!App.stats){var r=await BusinessUI.fetch('/invoices/api/stats'+invoiceScopeQuery()),data=await r.json();if(!r.ok)throw new Error(data.error||'统计加载失败');if(!Number.isFinite(data.total_count))throw new Error('统计响应格式异常，请重试');App.stats=data}var s=App.stats,ss=s.status_stats||{};
document.getElementById('modalStatsGrid').innerHTML=invoiceStatisticsCards(s,false);
var months=Object.entries(s.month_stats||{}).sort(),maxM=Money.max(months.map(function(e){return e[1].amount}));document.getElementById('monthChart').innerHTML=months.map(function(e){return '<div class="chart-bar"><div class="name">'+escHtml(e[0])+'</div><div class="bar-wrap"><div class="bar-fill" style="width:'+Money.percent(e[1].amount,maxM)+'%"></div></div><div class="bar-value">\xA5'+Money.format(e[1].amount)+' ('+e[1].count+'张)</div></div>'}).join('');
document.getElementById('statusChart').innerHTML=invoiceStatuses.map(function([st,cls]){var d=ss[st]||{count:0,amount:'0.00'},pct=s.total_count?(d.count/s.total_count*100).toFixed(1):0;return '<div class="chart-bar '+cls+'"><div class="name">'+st+'</div><div class="bar-wrap"><div class="bar-fill" style="width:'+Math.max(pct,2)+'%"></div></div><div class="bar-value">\xA5'+Money.format(d.amount)+' ('+d.count+'张)</div></div>'}).join('');
var cats=Object.entries(s.category_stats||{}).sort(function(a,b){return Money.compare(b[1].amount,a[1].amount)}),maxC=Money.max(cats.map(function(e){return e[1].amount}));document.getElementById('categoryChart').innerHTML=cats.map(function(e){return '<div class="chart-bar"><div class="name">'+escHtml(e[0])+'</div><div class="bar-wrap"><div class="bar-fill" style="width:'+Money.percent(e[1].amount,maxC)+'%"></div></div><div class="bar-value">\xA5'+Money.format(e[1].amount)+' ('+e[1].count+'张)</div></div>'}).join('');
var subs=Object.entries(s.submitter_stats||{}).sort(function(a,b){return Money.compare(b[1].amount,a[1].amount)}),maxS=Money.max(subs.map(function(e){return e[1].amount}));document.getElementById('submitterChart').innerHTML=subs.length===0?'<div style="color:#aaa;text-align:center;padding:20px">暂无提交人数据</div>':subs.map(function(e){return '<div class="chart-bar"><div class="name">'+escHtml(e[0])+'</div><div class="bar-wrap"><div class="bar-fill" style="width:'+Money.percent(e[1].amount,maxS)+'%"></div></div><div class="bar-value">\xA5'+Money.format(e[1].amount)+' ('+e[1].count+'张)</div></div>'}).join('');
openInvoiceDialog('statsModal')},close:function(){closeInvoiceDialog('statsModal')}};
document.getElementById('statsModal').addEventListener('click',function(e){if(e.target===this)StatsModal.close()});

// ====== 文件操作 ======
async function openFile(relPath){var r=await BusinessUI.fetch('/invoices/api/open_file?rel_path='+encodeURIComponent(relPath)),d=await r.json();if(d.success&&d.url){var a=document.createElement('a');a.href=d.url;a.target='_blank';document.body.appendChild(a);a.click();a.remove()}else{showToast((d&&d.error)||'打开失败','error')}}
function openFolder(folder){showToast('服务端不提供文件夹浏览，请使用发票预览','info')}
function exportCSV(){
  return BusinessUI.download('/invoices/api/export/download','invoices.csv');
}
function exportZip(){showToast('正在打包全部发票，请稍候...','info');return BusinessUI.download('/invoices/api/export_zip','invoices.zip')}

async function organizeFiles(){
var btn=document.getElementById('organizeBtn');
try{
var pv=await BusinessUI.fetch('/invoices/api/organize/preview'),pd=await pv.json();
if(!pv.ok)throw new Error(pd.error||'整理预览失败');
if(pd.count===0){showToast('没有需要整理的文件','info');return}
if(!confirm('整理预览: 共 '+pd.count+' 个文件将被归档到对应的 月份/状态 文件夹并标准化命名, 是否继续?'))return;
}catch(e){showToast('整理预览失败，未启动整理：'+e.message,'error');return}
btn.disabled=true;btn.textContent='整理中...';
return startJob('organize', function(){
btn.disabled=false;btn.textContent='整理文件';
App.stats=null;loadStats();loadInvoices(1);
showToast('整理完成','success');
});
}

async function refreshPDF(){
var b1=document.getElementById('refreshBtn');b1.disabled=true;b1.textContent='识别中...';
return startJob('refresh', function(){
b1.disabled=false;b1.textContent='刷新PDF金额';
App.stats=null;loadStats();loadInvoices(App.currentPage);
showToast('PDF金额刷新完成','success');
});
}

window.IS_FINANCE=window.IS_FINANCE||false;window.ME_NAME=window.ME_NAME||'';
const invoiceError = text => {
  if(document.getElementById('detailModal').open){
    const notice=document.getElementById('detError');
    notice.textContent=text;
    notice.hidden=false;
    notice.scrollIntoView({block:'nearest'});
  }
  showToast(text,'error');
};
window.InvoiceCorrections?.init();
doBatchUpdate = BusinessUI.guard(doBatchUpdate, 'invoice-batch', '#batchBar button', invoiceError);
quickSetStatus = BusinessUI.guard(quickSetStatus, id=>'invoice-status:'+id, id=>[...document.querySelectorAll('[data-invoice-status]')].filter(el=>el.dataset.invoiceStatus===String(id)), invoiceError);
handleFiles = BusinessUI.guard(handleFiles, 'invoice-upload', '#fileInput', invoiceError);
openFile = BusinessUI.guard(openFile, path=>'invoice-file:'+path, path=>[...document.querySelectorAll('[data-invoice-file]')].filter(el=>el.dataset.invoiceFile===path), invoiceError);
DetailModal.open = BusinessUI.guard(DetailModal.open, 'invoice-detail-open', ()=>invoiceOpeningControls('[data-invoice-detail]'), invoiceError);
['save','clearMeta'].forEach(function(name){
  const operation=DetailModal[name];
  DetailModal[name]=BusinessUI.guard(async function(){
    DetailModal._saving=true;
    try { await operation(); } finally { DetailModal._saving=false; }
  },'invoice-detail-write','#detailModal button',invoiceError);
});
StatsModal.show = BusinessUI.guard(StatsModal.show, 'invoice-stats', ()=>invoiceOpeningControls('[onclick="StatsModal.show()"]'), invoiceError);
const confirmUpload = BUModal.confirm;
BUModal.confirm = BusinessUI.guard(async function(){
  BUModal._saving=true;
  try { await confirmUpload(); } finally { BUModal._saving=false; }
}, 'invoice-confirm', '#batchUploadModal button', invoiceError);
DelDupModal.confirm = BusinessUI.guard(DelDupModal.confirm, 'invoice-delete-dups', '#delDupModal button', invoiceError);
organizeFiles = BusinessUI.guard(organizeFiles, 'invoice-organize', '[onclick="organizeFiles()"]', invoiceError);
refreshPDF = BusinessUI.guard(refreshPDF, 'invoice-refresh-pdf', '#refreshBtn', invoiceError);
scanDuplicates = BusinessUI.guard(scanDuplicates, 'invoice-scan-dups', '[onclick="scanDuplicates()"]', invoiceError);
if (!INVOICE_ALL_VIEW) {
  document.body.classList.add('member');
  const options = invoiceStatuses.map(([status]) => '<option value="'+status+'">'+status+'</option>').join('');
  document.getElementById('filterStatus').innerHTML = '<option value="">全部状态</option>'+options;
  document.getElementById('detStatus').innerHTML = options;
  document.querySelectorAll('#detailModal input,#detailModal select,#detailModal textarea').forEach(el => { el.disabled=true; });
}
const activeInvoiceView = document.getElementById(INVOICE_ALL_VIEW ? 'showAllInvoices' : 'showMyInvoices');
if (activeInvoiceView) {
  activeInvoiceView.classList.add('btn-accent');
  activeInvoiceView.setAttribute('aria-pressed', 'true');
  document.getElementById(INVOICE_ALL_VIEW ? 'showMyInvoices' : 'showAllInvoices').setAttribute('aria-pressed', 'false');
}
syncInvoiceSortControls();
bindInvoiceTable();
loadStats().then(function(){loadInvoices()});
if(INVOICE_ALL_VIEW){
  document.getElementById('invoiceJobsToggle').addEventListener('click',()=>{
    InvoiceJobs.expanded=!InvoiceJobs.expanded;
    InvoiceJobs.render(InvoiceJobs.jobs);
    document.getElementById('invoiceJobsList').scrollTop=0;
  });
  document.getElementById('invoiceJobsList').addEventListener('click',event=>{
    const button=event.target.closest('[data-job-id]');
    if(button)InvoiceJobs.view(button.dataset.jobId);
  });
  InvoiceJobs.load();
}
document.addEventListener('visibilitychange',()=>InvoiceJobs.monitor?.sync());
window.addEventListener('offline',()=>InvoiceJobs.monitor?.sync());
window.addEventListener('online',()=>InvoiceJobs.monitor?.sync());
window.addEventListener('pagehide',()=>InvoiceJobs.monitor?.pause());
window.addEventListener('pageshow',()=>InvoiceJobs.monitor?.sync());

function invoiceOwnerOptions(selected, placeholder, allowUnassigned, owners=App.owners||[]){
  var zero=allowUnassigned?'0':'';
  return '<option value="'+zero+'">'+escHtml(placeholder)+'</option>'+owners.map(function(member){
    return '<option value="'+Number(member.id)+'"'+(String(member.id)===String(selected)?' selected':'')+'>'+escHtml(member.name)+' · '+escHtml(member.username||'')+' (#'+Number(member.id)+')'+(!member.is_active||member.deleted_at?'（停用）':'')+'</option>';
  }).join('');
}
async function loadInvoiceOwners(){
  if(!App.owners){
    if(INVOICE_ALL_VIEW){
      var response=await BusinessUI.fetch('/invoices/api/owners');
      var data=await response.json();
      if(!response.ok||!Array.isArray(data.members))throw new Error(data.error||'提交人加载失败');
      App.owners=data.members;
    }else App.owners=[{id:ME_ID,name:ME_NAME,username:'',is_active:1}];
  }
  [['filterSubmitter','全部提交人'],['batchSubmitter','-- 批量设提交人 --'],['buSubmitter','选择统一提交人']].forEach(function(pair){
    var select=document.getElementById(pair[0]),value=select.value;
    select.innerHTML=invoiceOwnerOptions(value,pair[1]);select.value=value;
  });
  if(INVOICE_ALL_VIEW)window.InvoiceCorrections?.filterOwners('batch');
}

document.getElementById('buTbody').addEventListener('input',event=>{if(event.target.matches('[class^="bu-amount-"]'))validateInvoiceAmounts();});
const invoiceDialogClosers={
  statsModal:()=>StatsModal.close(),detailModal:()=>DetailModal.close(),
  batchUploadModal:()=>BUModal.close(),delDupModal:()=>DelDupModal.close(),
  invoiceJobModal:()=>closeInvoiceDialog('invoiceJobModal'),
  invoiceCorrectionModal:()=>InvoiceCorrections.closeCorrection(),
  invoiceTrashModal:()=>InvoiceCorrections.closeTrash()
};
Object.entries(invoiceDialogClosers).forEach(([id,close])=>{
  const dialog=document.getElementById(id);if(!dialog)return;
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  dialog.addEventListener('keydown',event=>{
    if(event.key!=='Tab')return;
    const controls=[...dialog.querySelectorAll('button:not(:disabled),a[href],input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,[tabindex="0"]')].filter(el=>el.getClientRects().length);
    const first=controls[0],last=controls.at(-1);
    if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}
    else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}
  });
  dialog.addEventListener('close',()=>{if(!dialog.open){const trigger=invoiceDialogFocus.get(dialog);if(trigger?.isConnected)trigger.focus();}});
});
document.querySelector('[data-close-invoice-job]')?.addEventListener('click',()=>closeInvoiceDialog('invoiceJobModal'));
document.addEventListener('click',event=>{invoiceClickedTrigger=event.target.closest('button,[data-invoice-detail],#dropZone');},true);

let invoiceUploadSelection = [];
function showInvoiceUploadActions(results) {
  invoiceUploadSelection = results.filter(item => item.status === 'ok' && item.selection_id &&
    Number(item.submitter_id) === Number(ME_ID) && BigInt(item.amount_cents) > 0n &&
    BigInt(item.amount_cents) <= 50000n).map(item => item.selection_id);
  const panel = document.getElementById('invoice-upload-next');
  panel.hidden = !invoiceUploadSelection.length;
  document.getElementById('invoice-upload-next-status').textContent =
    '本次有 '+invoiceUploadSelection.length+' 张本人发票可用于个人报销。';
}
document.getElementById('invoice-upload-next').addEventListener('click', event => {
  const link = event.target.closest('[data-invoice-transfer]');
  if (!link) return;
  try {
    const server = window.XTYF ? (parent.XTYF || window.XTYF).config.serverUrl : location.origin;
    const key = JSON.stringify(['xtyf:invoice-transfer', server, Number(ME_ID)]);
    sessionStorage.setItem(key, JSON.stringify({mode:link.dataset.invoiceTransfer, ids:invoiceUploadSelection}));
  } catch {
    showToast('无法带入发票，请在资金台账手动选择','error');
    return;
  }
  location.assign('/funds/');
});
let billingFeedbackTimer;
document.getElementById('invoice-copy-billing').addEventListener('click', async () => {
  const fields = [...document.querySelectorAll('#invoice-billing-info dt')];
  const text = fields.map(field => field.textContent+'：'+field.nextElementSibling.textContent).join('\n')+
    '\n请将发票备注留空。';
  const feedback = document.getElementById('invoice-copy-feedback');
  clearTimeout(billingFeedbackTimer);
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const copyBuffer = document.createElement('textarea');
    copyBuffer.value = text;
    document.body.append(copyBuffer);
    copyBuffer.select();
    let copied = false;
    try { copied = document.execCommand('copy'); } catch {}
    copyBuffer.remove();
    if (!copied) {
      const info = document.getElementById('invoice-billing-info');
      info.closest('details').open = true;
      const range = document.createRange();
      range.selectNodeContents(info);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      // The instruction about blank remarks lives outside the visible list.
      // Only override a manual copy of this exact selection.
      info.oncopy = event => {
        if (!event.clipboardData || !selection.rangeCount || selection.getRangeAt(0) !== range) return;
        event.clipboardData.setData('text/plain', text);
        event.preventDefault();
      };
      feedback.textContent = '已选中开票信息，请手动复制';
      return;
    }
  }
  feedback.textContent = '已复制开票信息';
  billingFeedbackTimer = setTimeout(() => { feedback.textContent = ''; }, 3000);
});
