/* Scans identify first. Stock changes always use the ledger's explicit, idempotent confirmation. */
(() => {
  'use strict';
  const core=window.AssetLedger,$=id=>document.getElementById(id),dialog=$('asset-scan-dialog');
  const {esc,input,reason,options}=core;
  const taskNames={general:'扫一扫',search:'查找物料',receive:'扫码入库',borrow:'扫码借用',return:'扫码归还',count:'扫码盘点',move:'扫码调拨'};
  const hints={general:'扫描原包装或系统标签，识别后再选择要办的事。',search:'扫描标签，查看物料和库存记录。',receive:'连续扫包装，扫完后查看清单并核对入库。',borrow:'按件管理的设备可连续扫描；按数量管理的物料识别后填写借用数量。',return:'扫描设备或物料标签，核对实物或未还借单后归还。',count:'按件管理先选择盘点任务；按数量管理识别后核对库存。',move:'扫描设备或物料，核对目标校区和实际位置后登记。'};
  const aliases={query:'general',receipts:'receive',units:'borrow'};
  const stateName=value=>({active:'在册',lost:'遗失',retired:'报废',destroyed:'已销毁',normal:'正常',inspection:'待检查',fault:'故障',repair:'维修中'})[value]||value;
  const packages=new Map(),unitQueues=new Map(),drafts=new Map();
  const countDrafts=new Map(),scanCollection='asset-scans';
  const clearedDuringLoad=new Set(),unsavedScans=new Set();
  const offline=()=>navigator.onLine===false;
  const labelText=raw=>typeof raw==='string'?raw.trim():'';
  const validLabel=raw=>!!labelText(raw)&&raw.length<=4096;
  const positiveId=value=>Number.isSafeInteger(value)&&value>0;
  const scanKey=()=>`scan-${globalThis.crypto?.randomUUID?.()||Date.now().toString(36)+'-'+(++nextEntry)}`;
  const intake=()=>!!core.catalog?.intake_enabled;
  let nextEntry=0,localEdit=null,scanConfirmation=null;
  let loadingDrafts=null,draftsLoaded=false,storageError=false,accountRetired=false,countReview=null;
  const effectiveItem=v=>v.item||v.draft&&({...v.draft,active:true,tracking:v.draft.kind==='returnable'?(v.draft.returnable_mode||'unit'):'quantity'});
  let task='general',context={},resolved=null,resolvedCount=null,sequence=0,refreshAfterSave=false;
  let batchReason='',view='scan',inputMode='gun',scanEpoch=0,unitPending=0,unitTail=Promise.resolve();
  const rawField=$('asset-scan-raw'),preview=$('asset-scan-preview'),queueHost=$('asset-scan-queue');
  const footer=$('asset-scan-footer'),confirm=$('asset-scan-confirm');
  const camera=$('asset-scan-camera'),scroll=dialog.querySelector('.asset-dialog-scroll');
  const batchTasks=['borrow','return','count','move'];
  const canQueueUnits=()=>batchTasks.includes(task)&&task!=='count';
  const hasQueue=()=>task==='receive'||batchTasks.includes(task);
  const activeCount=()=>task==='count'&&positiveId(context.takeId);
  const focusRaw=()=>{if(dialog.open&&inputMode==='gun'&&view==='scan'&&!matchMedia('(pointer:coarse)').matches)rawField.focus();};

  function entriesForCount(takeId){
    if(!countDrafts.has(takeId))countDrafts.set(takeId,new Map());
    return countDrafts.get(takeId);
  }
  function storageNotice(){
    const notice=$('asset-scan-storage');
    const available=!!window.XTYFPwaLocal;
    notice.hidden=!available||!(task==='receive'||activeCount())||(!storageError&&!offline());
    notice.textContent=storageError?'本机存储暂不可用，请保持页面打开，联网后核对这份清单。':'离线时仍可连续扫码。网络恢复后可查询并核对清单。';
  }
  function saveScan(entry){
    const storage=window.XTYFPwaLocal;
    if(!storage)return;
    const position=entry.position??=Date.now();
    const value=entry.takeId?{takeId:entry.takeId,raw:entry.raw,observedUnitId:entry.observedUnitId||null,position}:
      {raw:entry.parsed.raw,itemId:entry.scopeItemId||null,campusId:Number(entry.campusId)||null,quantity:entry.quantity??null,position};
    storage.put(scanCollection,entry.key,value).then(
      ()=>unsavedScans.delete(entry.key),
      ()=>{
        const entries=entry.takeId?countDrafts.get(entry.takeId):packages;
        if(entries?.get(entry.key)!==entry)return;
        unsavedScans.add(entry.key);storageError=true;storageNotice();
      }
    );
  }
  function forgetScan(key){
    unsavedScans.delete(key);
    if(loadingDrafts&&!draftsLoaded)clearedDuringLoad.add(key);
    window.XTYFPwaLocal?.remove(scanCollection,key).catch(()=>{storageError=true;storageNotice();});
  }
  function loadStoredScans(){
    const storage=window.XTYFPwaLocal;
    if(!storage)return null;
    loadingDrafts??=storage.list(scanCollection).then(rows=>{
      if(accountRetired)return;
      rows.sort((a,b)=>(Number(a.value?.position)||0)-(Number(b.value?.position)||0));
      for(const {key,value} of rows){
        if(typeof key!=='string'||!/^scan-[a-z\d-]{1,80}$/i.test(key)||clearedDuringLoad.has(key)||!validLabel(value?.raw))continue;
        const position=positiveId(value.position)?value.position:Date.now();
        if(positiveId(value.takeId)){
          const list=entriesForCount(value.takeId);
          if(!list.has(key))list.set(key,{key,takeId:value.takeId,raw:value.raw,position,state:'deferred',observedUnitId:positiveId(value.observedUnitId)?value.observedUnitId:null});
        }else if(!packages.has(key)){
          const quantity=(typeof value.quantity==='string'&&/^\d{0,10}$/.test(value.quantity))||positiveId(value.quantity)?value.quantity:null;
          packages.set(key,{key,parsed:{raw:value.raw},position,item:null,state:'deferred',scopeItemId:positiveId(value.itemId)?value.itemId:null,campusId:positiveId(value.campusId)?value.campusId:'',quantity});
        }
      }
    }).catch(()=>{storageError=true;}).finally(()=>{draftsLoaded=true;clearedDuringLoad.clear();storageNotice();});
    return loadingDrafts;
  }
  function showView(next){
    view=next;
    $('asset-scan-form').hidden=next!=='scan'||inputMode!=='gun';
    camera.hidden=next!=='scan'||inputMode!=='camera';
    queueHost.hidden=next!=='list';
    preview.hidden=next==='list'&&task!=='receive';
    $('asset-scan-list').hidden=next==='list'||!hasQueue();
    $('asset-scan-return').hidden=next==='scan';
    footer.hidden=!hasQueue()&&next==='scan';
    dialog.dataset.scanView=next;
  }
  function selectInput(mode){
    inputMode=mode;showView('scan');scroll.scrollTop=0;
    focusRaw();
  }
  function openList(){
    $('asset-camera-stop')?.click();clearResult(false);queue();showView('list');
    scroll.scrollTop=0;queueHost.focus({preventScroll:true});
  }
  function showDetails(){
    $('asset-camera-stop')?.click();showView('result');
    scroll.scrollTop=0;preview.focus({preventScroll:true});
  }
  function continueScan(){
    preview.replaceChildren();showView('scan');scroll.scrollTop=0;
    if(inputMode==='camera')$('asset-camera-start')?.click();
    else rawField.focus();
  }
  function focusScanInput(){if(dialog.open)focusRaw();}
  function resetUnitScans(){scanEpoch++;unitPending=0;unitTail=Promise.resolve();}

  let receiptEpoch=0;
  const lookupJobs=new Map();let activeLookups=0,flushingLookups=false;
  function drainLookups(){
    if(flushingLookups)return;
    for(const job of lookupJobs.values()){
      if(activeLookups>=4)break;
      if(job.started)continue;
      job.started=true;activeLookups++;
      Promise.resolve().then(()=>job.done?undefined:core.api('scan/resolve',{raw:job.raw},{signal:job.controller.signal}))
        .then(value=>job.finish(null,value),error=>job.finish(error));
    }
  }
  function lookup(raw,key){
    lookupJobs.get(key)?.cancel();
    return new Promise((resolve,reject)=>{
      const job={raw,controller:new AbortController(),started:false,done:false};
      job.finish=(error,value)=>{
        if(job.done)return;job.done=true;clearTimeout(job.timer);
        if(lookupJobs.get(key)===job)lookupJobs.delete(key);
        if(job.started)activeLookups--;
        if(error){job.controller.abort();reject(error);}else resolve(value);
        drainLookups();
      };
      job.cancel=()=>job.finish(new Error('识别已中断，请重试'));
      // Includes queue wait; even a native bridge ignoring AbortSignal cannot
      // retain the scheduler slot or apply its eventual stale response.
      job.timer=setTimeout(()=>job.finish(new Error('查询超时，标签已保留，请重试')),15000);
      lookupJobs.set(key,job);drainLookups();
    });
  }
  const status=message=>$('asset-scan-status').textContent=message;
  const button=(action,label,primary=false,extra='')=>`<button type="button" class="btn${primary?' primary':''}" data-scan-action="${action}" ${extra}>${label}</button>`;
  const officialUrl=code=>/^C[1-9][0-9]{0,17}$/.test(code||'')?'https://www.lcsc.com/product-detail/'+code+'.html':'';
  const currentPackages=()=>[...packages.values()].filter(value=>!context.itemId||value.scopeItemId===Number(context.itemId)||value.item?.id===Number(context.itemId));
  function feedback(kind,title,message='',audible=false){
    document.dispatchEvent(new CustomEvent('asset-scan-feedback',{detail:{kind,title,message,audible,task,count:task==='receive'?currentPackages().length:currentUnits().size}}));
  }
  function receiptIssue(value){
    if(value.state==='deferred')return offline()?'联网后识别':'请重新查询';
    if(value.state==='loading')return '正在查询资料';
    if(value.error)return value.error;
    const firstMatch=currentPackages().find(entry=>entry.parsed.raw===value.parsed.raw);
    if(firstMatch&&firstMatch!==value&&
        (!['new_item','new_unit'].includes(value.intent)||!value.conflict_reason))return '重复标签，请移除或明确另建实物';
    if(intake()){
      if(!value.match_version)return '请重试识别后核对匹配关系';
      if(value.matches?.length>1&&!value.target_type&&!['new_item','new_unit','bind'].includes(value.intent))return '重码：请选择目标或另建档案';
      if(value.unit&&!['new_item','new_unit'].includes(value.intent))return '此实物已登记，可查看或明确新增另一件';
      if(!value.item&&!value.draft)return '请补充资料或选择已有型号';
      if(value.draft&&!value.draft.name?.trim())return '请填写物料名称';
      if((value.draft||['new_item','new_unit','bind'].includes(value.intent))&&
          (value.can_manage===false||!core.catalog.can_manage))return '补充档案和关联编号需管理权限';
    }else if(!value.item)return '待关联本地物料';
    const item=effectiveItem(value);if(!item)return '请补充资料';
    if(value.scopeItemId&&item.id!==value.scopeItemId)return '与当前入库物料不一致';
    if(!item.active)return '物料已停用';
    if(['status','migrating','legacy'].includes(item.tracking))return '当前管理方式不支持扫码入库';
    return '';
  }
  function refreshReceipt(entry){
    if(offline()||!core.catalog){
      entry.state='deferred';entry.error='';
      if(task==='receive')queue();
      return Promise.resolve({status:'queued',continuous:true});
    }
    const epoch=receiptEpoch;
    const token=(entry.lookup||0)+1;entry.lookup=token;entry.state='loading';entry.error='';
    const result=(async()=>{
      if(epoch!==receiptEpoch||packages.get(entry.key)!==entry||entry.lookup!==token)return {status:'stale'};
      try{
        const value=await lookup(entry.parsed.raw,entry.key);
        if(epoch!==receiptEpoch||packages.get(entry.key)!==entry||entry.lookup!==token)return {status:'stale'};
        const edited=entry.edited?Object.fromEntries(['item','draft','draft_id','intent','code_role','force_new','conflict_reason','target_type','target_id'].map(k=>[k,entry[k]])):null;
        Object.assign(entry,value,{state:'ready'});if(edited)Object.assign(entry,edited);
        if(intake()){
          if(!entry.edited&&value.draft&&!value.item&&!(value.matches?.length>1)){
            const id=value.draft_id||'draft:'+entry.key;
            if(!drafts.has(id))drafts.set(id,value.draft);
            entry.draft_id=id;entry.draft=drafts.get(id);
          }
          if(!entry.edited)entry.code_role=value.unit||value.item?.tracking==='unit'&&value.parsed.type==='external'?'serial':'item';
        }else if(value.parsed.type!=='package')entry.error='请使用采购包装二维码；物料编号或单件标签不能作为包装批次入库';
        if(task==='receive'&&dialog.open&&currentPackages().includes(entry)){
          const issue=receiptIssue(entry);
          feedback(issue?'attention':'success',entry.item?.name||entry.supplier_lookup?.product?.name||entry.parsed.code||'待处理标签',issue||`标签数量 ${entry.code_role==='serial'?1:entry.parsed.label_quantity??'待填写'} · 已加入清单`,true);
        }
      }catch(error){
        if(epoch!==receiptEpoch||packages.get(entry.key)!==entry||entry.lookup!==token)return {status:'stale'};
        entry.state=offline()?'deferred':'error';entry.error=offline()?'':error.message;
        if(task==='receive'&&dialog.open)feedback('error','此条查询失败','标签已保留，可以在清单中重试');
      }
      if(task==='receive'){queue();if(resolved===entry&&!entry.error)renderResult(entry);}
      return entry.state==='deferred'?{status:'queued',continuous:true}:entry.error?{status:'failure',message:entry.error}:{status:'success'};
    })();
    if(task==='receive')queue();
    return result;
  }
  function collectReceipt(raw){
    raw=labelText(raw);
    if(!validLabel(raw)){status('标签内容为空或过长');feedback('error','未加入清单','请重新扫描有效包装标签',true);return {status:'failure',message:'标签内容为空或过长'};}
    if([...packages.values()].some(v=>v.parsed.raw===raw)){status('同一标签已在清单中，不重复累计数量；确为另一物品可从清单选择“新增重码条目”。');feedback('duplicate','已扫描过','此标签已在清单中，未重复增加',true);return {status:'duplicate'};}
    if(currentPackages().length>=20){status('每批最多 20 个包装，请先核对入库。');feedback('attention','本批已满 20 个','请先核对整批入库',true);return {status:'failure',message:'每批最多 20 个包装'};}
    const key=scanKey(),entry={key,parsed:{raw},item:null,state:'deferred',scopeItemId:Number(context.itemId)||null,campusId:context.campusId||''};
    packages.set(key,entry);saveScan(entry);rawField.value='';window.FormControls?.refresh(rawField);
    if(offline()){
      status(`已收集 ${currentPackages().length} 个标签，联网后可查询并核对。`);
      feedback('accepted','标签已加入清单','联网后识别，可继续扫描',true);
    }else{
      status(`已收集 ${currentPackages().length} 个标签，可继续扫描；查询结果会更新到清单。`);
      feedback('loading','正在识别标签','已保留标签，等待查询结果');
    }
    return refreshReceipt(entry);
  }
  const currentUnits=()=>{
    const key=task+':'+(task==='count'?context.takeId||'':context.itemId||'');
    if(!unitQueues.has(key))unitQueues.set(key,new Map());
    return unitQueues.get(key);
  };
  const unitsOutsideTake=units=>task==='count'&&Array.isArray(context.unitIds)?units.filter(u=>!context.unitIds.includes(u.id)):[];
  function clearResult(invalidate=true){if(invalidate){sequence++;resetUnitScans();}resolved=resolvedCount=null;refreshAfterSave=false;preview.replaceChildren();}
  function setTask(value){
    task=taskNames[value]?value:'general';$('asset-scan-mode').value=task;
    if(task!=='count')for(const key of ['takeId','unitIds','itemIds','items','onSelected'])delete context[key];
    $('asset-scan-title').textContent=taskNames[task];showView('scan');queue();
    feedback('idle',taskNames[task],hints[task]);
    storageNotice();
  }
  function open(value='general',nextContext={}){
    if(accountRetired)return;
    cancel();
    clearResult();context={...nextContext};setTask(aliases[value]||value);
    core.showDialog(dialog);status(hints[task]+(context.takeId?' 当前盘点 #'+context.takeId+'。':''));
    rawField.value='';window.FormControls?.refresh(rawField);
    scroll.scrollTop=0;focusScanInput();
    resumeDraftQueries();
  }
  function close(){dialog.close();}
  function queue(){
    const host=queueHost;
    const focus=document.activeElement;
    const restoreAction=focus&&host.contains(focus)&&focus.matches('[data-scan-action]')
      ?[focus.dataset.scanAction,focus.dataset.index,focus.dataset.unitId]:null;
    host.replaceChildren();
    confirm.hidden=true;
    $('asset-scan-progress').textContent='';
    if(task==='general'||task==='search')return;
    if(task==='receive'){
      const values=currentPackages(),waiting=values.filter(v=>v.state==='loading').length;
      const issues=values.filter(v=>v.state!=='loading'&&receiptIssue(v)).length;
      const manage=intake()&&core.catalog.can_manage;
      host.innerHTML=`<section class="asset-scan-list"><h3>待入库清单</h3>`+
        (values.length?`<ol class="asset-scan-queue-list">${values.map((v,i)=>{
          const issue=receiptIssue(v),index=`data-index="${i}"`;
          const name=effectiveItem(v)?.name||v.supplier_lookup?.product?.name||v.parsed.model||v.parsed.code||v.parsed.raw;
          const code=v.parsed.code||(!effectiveItem(v)?'':v.parsed.type==='external'?'厂家原码':'');
          const qty=v.quantity??(v.code_role==='serial'?1:v.parsed.label_quantity);
          const decoration=v.state==='loading'?'查询中':v.state==='deferred'?'待查询':v.error?'查询失败':issue?'待处理':v.draft?'将自动建档':'已匹配';
          return `<li><div><span class="asset-tag">${decoration}</span><strong>${esc(name)}</strong><span class="asset-muted">${esc([code,qty==null?'待填数量':'实收 '+qty+' '+(effectiveItem(v)?.unit||'个'),issue,v.history?.length?'有历史入库':''].filter(Boolean).join(' · '))}</span></div><div class="asset-actions">`+
            (v.error||v.state==='deferred'&&!offline()?button('retry-package','重试识别',false,index):v.state==='ready'?button('review-package',issue?'处理':'查看',!!issue,index):'')+
            (manage&&v.can_manage!==false&&v.state!=='loading'&&v.state!=='deferred'?button('edit-package',issue?'补充资料':'改物料',false,index):'')+
            button('remove-package','移除',false,index)+
            (manage?`<label class="asset-scan-select"><input type="checkbox" data-scan-select="${esc(v.key)}" ${v.checked?'checked':''} aria-label="选择第 ${i+1} 条"> 勾选</label>`:'')+
            '</div></li>';
        }).join('')}</ol>`:'<p class="asset-muted">扫码后，标签会自动加入这里。</p>')+
        (values.length?`<details class="asset-form-section"><summary>清单管理</summary><div class="asset-actions">${manage?button('edit-selected','统一编辑已勾选')+button('uncheck-packages','取消勾选'):''}${button('clear-packages','清空清单')}</div></details>`:'')+
        '</section>';
      const canSubmit=!!values.length&&!waiting&&!issues&&!offline();
      confirm.hidden=false;confirm.disabled=!canSubmit;confirm.dataset.scanAction='batch-receive';
      confirm.textContent='核对入库';
      $('asset-scan-progress').textContent=`已扫 ${values.length} / 20${waiting?' · 查询中 '+waiting:''}${issues?' · 待处理 '+issues:''}`;
      $('asset-scan-list').textContent=`清单 ${values.length}`;
      document.dispatchEvent(new CustomEvent('asset-scan-queue-updated',{detail:{task,count:values.length,waiting,issues,canSubmit}}));
      if(restoreAction){
        const [action,index,unitId]=restoreAction;
        [...host.querySelectorAll('[data-scan-action]')].find(el=>el.dataset.scanAction===action&&el.dataset.index===index&&el.dataset.unitId===unitId)?.focus({preventScroll:true});
      }
      return;
    }
    $('asset-scan-list').textContent='查看清单';
    if(task==='count'&&!context.takeId){
      host.innerHTML='<div class="asset-form-context"><strong>逐件盘点需先确定范围</strong><p>选择或创建盘点任务后再连续扫码，已选清单只属于该次盘点。</p><div class="asset-actions">'+button('choose-count','选择 / 开始盘点')+'</div></div>';
      return;
    }
    const values=[...currentUnits().values()],outside=unitsOutsideTake(values),label=task==='count'?'核对并登记盘点':'核对并'+({borrow:'借用',return:'归还',move:'调拨'})[task];
    const unverified=activeCount()?[...entriesForCount(context.takeId).values()].filter(entry=>entry.state!=='ready'):[];
    const total=values.length+unverified.length;
    const canSubmit=!!values.length&&!unitPending&&!unverified.length&&(!activeCount()||!offline()&&!countReview);
    confirm.hidden=false;confirm.disabled=!canSubmit;confirm.dataset.scanAction='submit-units';confirm.textContent=label;
    $('asset-scan-progress').textContent=`已扫 ${total} 件${outside.length?' · 范围外 '+outside.length+' 件':''}${unverified.length?' · 待核对 '+unverified.length:''}${unitPending?' · 识别中 '+unitPending:''}`;
    $('asset-scan-list').textContent=`清单 ${total}`;
    document.dispatchEvent(new CustomEvent('asset-scan-queue-updated',{detail:{task,count:total,waiting:unitPending,issues:unverified.length,canSubmit}}));
    host.innerHTML=`<section class="asset-scan-list"><h3>${context.takeId?'盘点 #'+context.takeId+' · ':''}本次实物清单 · ${values.length} 件</h3><p class="asset-muted">连续扫描会加入当前任务清单，确认前不改变记录。${outside.length?'其中 '+outside.length+' 件不在盘点范围，将记录为范围外差异。':''}</p>`+
      (values.length?`<ul class="asset-scan-queue-list">${values.map(u=>`<li><div><strong>${esc(u.item_name||'实物')} · U:${u.id}</strong><span class="asset-muted">${esc(u.serial||'未填写厂家 SN')}${outside.some(v=>v.id===u.id)?' · 范围外实物':''}</span></div>${button('remove-unit','移除',false,`data-unit-id="${u.id}"`)}</li>`).join('')}</ul>`:'')+
      (unverified.length?`<h4>待核对标签</h4><ul class="asset-scan-queue-list">${unverified.map(entry=>{
        const attr=`data-count-key="${esc(entry.key)}"`;
        const message=entry.error||(entry.state==='loading'?'正在识别':offline()?'联网后识别':'待查询');
        const retry=offline()||entry.state==='loading'?'':entry.value?button('review-count','选择实物',true,attr):button('retry-count','重试识别',false,attr);
        return `<li><div><strong>${esc(entry.raw)}</strong><span class="asset-muted">${esc(message)}</span></div><div class="asset-actions">${retry}${button('remove-count','移除',false,attr)}</div></li>`;
      }).join('')}</ul>`:'')+
      (total?`<div class="asset-actions">${button('clear-units','清空本次清单')}</div>`:'')+'</section>';
  }
  function eligibleUnit(action,unit){
    if(unit.lifecycle!=='active')return false;
    if(action==='borrow')return !unit.keeper_id&&!unit.object_id&&unit.health==='normal';
    if(action==='return')return !!unit.keeper_id&&(core.catalog.can_manage||unit.keeper_id===core.catalog.member_id);
    if(action==='move')return !unit.object_id&&(core.catalog.can_manage||unit.keeper_id===core.catalog.member_id);
    return action==='count'&&core.catalog.can_manage;
  }
  function addUnit(value,render=true){
    if(task==='count'&&!context.takeId)throw Error('请先选择本次盘点任务，再扫描设备。');
    if(!eligibleUnit(task,value.unit))throw Error('该实物当前状态或权限不适合'+taskNames[task].replace('扫码','')+'，请查看实物记录。');
    const units=currentUnits();
    if(units.has(value.unit.id))throw Error('此实物已经在本次清单中，不会重复加入。');
    if(units.size>=100)throw Error('每批最多 100 件，请先核对当前清单。');
    units.set(value.unit.id,value.unit);if(render)queue();
    return '已加入本次实物清单，确认前不改变记录。';
  }
  function forgetCount(entry){
    entriesForCount(entry.takeId).delete(entry.key);
    if(entry.unitId)unitQueues.get('count:'+entry.takeId)?.delete(entry.unitId);
    lookupJobs.get(entry.key)?.cancel();
    forgetScan(entry.key);
    if(resolvedCount===entry)clearResult(false);
  }
  function applyCountMatch(entry,value){
    const unit=value.unit;
    if(!unit||!value.item?.active||value.can_manage===false||!eligibleUnit('count',unit))throw Error('请核对该实物状态及当前盘点权限。');
    if(currentUnits().has(unit.id)){
      forgetCount(entry);
      return false;
    }
    addUnit(value,false);
    entry.unitId=unit.id;entry.state='ready';entry.error='';entry.value=null;
    if(entry.observedUnitId!==unit.id){entry.observedUnitId=unit.id;saveScan(entry);}
    return true;
  }
  async function checkCount(entry,interactive=false){
    if(offline())return {status:'queued',continuous:true};
    if(entry.state==='loading')return {status:'queued',continuous:true};
    const epoch=scanEpoch;
    const current=()=>dialog.open&&activeCount()&&context.takeId===entry.takeId&&epoch===scanEpoch&&entriesForCount(entry.takeId).get(entry.key)===entry;
    if(!current())return {status:'stale'};
    entry.state='loading';entry.error='';entry.value=null;queue();
    if(interactive){clearResult(false);status('正在识别…');}
    try{
      const value=await lookup(entry.raw,entry.key);
      if(!current())return {status:'stale'};
      if(!value.unit&&value.matches?.some(match=>match.unit)&&value.can_manage!==false){
        entry.state='error';entry.error='有多个匹配，请选择实际设备';entry.value=value;
        if(interactive){resolved=value;resolvedCount=entry;renderResult(value);status(entry.error);feedback('attention','请选择实物',entry.error,true);}
        return {status:'success',continuous:false};
      }
      const added=applyCountMatch(entry,value);
      if(interactive){
        if(added){resolved=value;resolvedCount=entry;renderResult(value);}
        const message=added?'已加入本次实物清单。':'此实物已在本次清单中。';
        status(message);feedback(added?'success':'duplicate',value.unit.item_name||value.item.name,message,true);
      }
      return {status:added?'success':'duplicate',continuous:true};
    }catch(error){
      if(!current())return {status:'stale'};
      entry.state=offline()?'deferred':'error';entry.error=offline()?'':error.message;
      if(interactive){status(entry.error||'标签已保留，联网后识别。');feedback('attention','标签已保留',entry.error||'联网后识别',true);}
      return entry.state==='deferred'?{status:'queued',continuous:true}:{status:'failure',message:entry.error};
    }finally{
      if(dialog.open&&activeCount()&&context.takeId===entry.takeId&&epoch===scanEpoch)queue();
    }
  }
  function collectCount(raw){
    raw=labelText(raw);
    if(!validLabel(raw))return {status:'failure',message:'标签内容为空或过长'};
    const entries=entriesForCount(context.takeId);
    if([...entries.values()].some(entry=>entry.raw===raw)){
      status('此标签已在本次盘点清单中。');feedback('duplicate','已扫描过','未重复加入盘点',true);
      return {status:'duplicate',continuous:true};
    }
    if(entries.size>=100)return {status:'failure',message:'每批最多 100 件，请先核对当前清单。'};
    const entry={key:scanKey(),takeId:context.takeId,raw,state:'deferred'};
    entries.set(entry.key,entry);saveScan(entry);
    rawField.value='';window.FormControls?.refresh(rawField);
    if(offline()){
      queue();status('标签已加入本次盘点清单，联网后可查询并核对。');
      feedback('accepted','标签已加入本次盘点','联网后识别，可继续扫描',true);
      return {status:'queued',continuous:true};
    }
    return checkCount(entry,true);
  }
  function resumeDraftQueries(){
    if(!dialog.open||accountRetired)return;
    const saved=loadStoredScans();
    if(saved&&!draftsLoaded){void saved.then(resumeDraftQueries);return;}
    if(offline()){queue();return;}
    if(task==='receive'){
      const entries=currentPackages().filter(entry=>entry.state==='deferred');
      if(entries.length)status(`清单中有 ${entries.length} 个标签待查询，确认前请核对结果。`);
      for(const entry of entries)void refreshReceipt(entry);
    }else if(activeCount()){
      const takeId=context.takeId,epoch=scanEpoch;
      const entries=[...entriesForCount(takeId).values()].filter(entry=>entry.state==='deferred');
      const resume=async()=>{
        while(entries.length&&dialog.open&&activeCount()&&context.takeId===takeId&&epoch===scanEpoch&&!offline()){
          const entry=entries.shift();
          if(entry.state==='deferred')await checkCount(entry);
        }
      };
      const slots=Math.min(entries.length,4);
      for(let index=0;index<slots;index++)void resume();
    }
    queue();
  }
  function productCard(value){
    const p=value.parsed,lookup=value.supplier_lookup,url=officialUrl(p.code);
    if(!url)return '';
    const product=lookup?.product;
    return `<section class="asset-scan-result-card"><div class="asset-heading"><div><span class="asset-tag">嘉立创商品资料</span><h3>${esc(product?.name||p.model||p.code)}</h3></div><a class="btn" href="${url}" target="_blank" rel="noopener noreferrer">商城商品页 ↗</a></div>`+
      `<dl class="asset-scan-facts"><div><dt>商品编号</dt><dd>${esc(p.code)}</dd></div><div><dt>厂家型号</dt><dd>${esc(product?.model||p.model||'未提供')}</dd></div>${product?.manufacturer?`<div><dt>制造商</dt><dd>${esc(product.manufacturer)}</dd></div>`:''}${product?.package?`<div><dt>封装</dt><dd>${esc(product.package)}</dd></div>`:''}${p.type==='package'?`<div><dt>包装数量</dt><dd>${p.label_quantity??'无效，请手填'}（仅供入库核对）</dd></div><div><dt>订单</dt><dd>${esc(p.order||'未提供')}</dd></div>`:''}</dl>`+
      `<p class="asset-muted">${esc(lookup?.status==='found'?'来源：'+(product.source||'LCSC 官方商品页')+(lookup.cached?' · 已缓存资料':''):lookup?.message||'暂未取得商城资料，仍可使用标签内容查找本地物料。')}</p></section>`;
  }
  function allowedActions(value){
    const item=value.item,unit=value.unit;
    if(!item?.active)return [];
    if(unit)return ['borrow','return','count','move'].filter(a=>eligibleUnit(a,unit));
    if(['status','migrating'].includes(item.tracking))return [];
    const result=['receive'];
    if(item.kind==='returnable')result.push('borrow','return');
    if(item.tracking!=='unit'||core.catalog.can_manage)result.push('count');
    if(core.catalog.can_manage)result.push('move');
    return result;
  }
  function renderResult(value){
    const p=value.parsed,item=value.item,matching=!context.itemId||!item||Number(context.itemId)===item.id;
    const primary=['general','search','receive'].includes(task)?null:task;
    const allowed=matching?allowedActions(value):[];
    let content='';
    if(intake()&&value.matches?.length>1&&!value.target_type){
      content+=`<section class="asset-scan-result-card"><h3>此码对应多个对象，请选择</h3><div class="asset-actions">${value.matches.map((m,i)=>button('select-match',esc(`${m.item.name} · ${m.item.specification||'未填写规格'} · ${m.unit?'U:'+m.unit.id:'M:'+m.item.id}${m.unit?' · '+(core.catalog.campuses.find(c=>c.id===m.unit.campus_id)?.name||'未知校区')+' · '+stateName(m.unit.lifecycle)+' / '+stateName(m.unit.health):''}`),false,`data-match="${i}"`)).join('')}${['general','search'].includes(task)&&value.can_manage?button('send-to-intake','转入采购入库'):''}</div></section>`;
    }
    if(item){
      content+=`<section class="asset-scan-result-card"><span class="asset-tag">${value.unit?'已识别单件实物':'已匹配本地物料'}</span><h3>${esc(item.name)}${value.unit?' · U:'+value.unit.id:''}</h3><p class="asset-muted">${esc(item.specification||'未填写型号 / 规格')} · ${esc(item.unit||'个')} · ${item.tracking==='unit'?'逐件追踪':item.tracking==='status'?'自由取用':item.kind==='returnable'?'按数量借还':'按数量管理'}</p>`+
        (!item.active?'<p role="alert">此物料已停用，仅可查看资料与历史记录。</p>':'')+
        (!matching?'<p role="alert">扫描结果不属于当前操作的物料，请核对标签后重扫。</p>':'')+
        `<div class="asset-actions">${button('details','查看本地物料',task==='search')}${value.unit?button('unit-details','查看实物记录'):''}${window.AssetLabels&&['general','search'].includes(task)?button('print-result',value.unit?'补打单件标签':'打印物料标签'):''}`+
        (task==='general'?allowed.map(a=>button(a,taskNames[a].replace('扫码',''))).join(''):primary&&allowed.includes(primary)?button(primary,value.unit?'核对本次清单':item.tracking==='unit'&&['borrow','return','move'].includes(primary)?'选择具体实物':taskNames[primary].replace('扫码','')+'并核对',true):'')+
        '</div>'+
        (primary&&!allowed.includes(primary)&&item.active&&matching?`<p class="asset-muted">当前结果不能直接办理${taskNames[primary].replace('扫码','')}。${value.unit?'请核对实物状态和操作权限。':item.tracking==='migrating'?'请先完成该物料的实物核对。':item.tracking==='status'?'自由取用物料只需维护充足 / 不足状态。':'请核对管理类型及权限。'}</p>`:'')+'</section>';
    }else if(!(intake()&&value.matches?.length>1)){
      const candidates=(value.candidates||[]).filter(i=>i.active);
      content+=`<section class="asset-scan-result-card"><h3>尚未关联本地物料</h3><p class="asset-muted">${candidates.length?'找到 '+candidates.length+' 个相同型号的候选，请核对后关联。':'识别成功后可建立物料档案，或搜索已有物料进行关联。'}</p>`+
        (candidates.length?`<ul>${candidates.slice(0,5).map(i=>`<li>${esc(i.name)} · ${esc(i.specification||'')}</li>`).join('')}</ul>`:'')+
        (value.can_manage?`<div class="asset-actions">${button('create','建立物料档案',true)}${button('bind','关联已有物料')}</div>`:'<p>请联系管理人员关联编号或建档。</p>')+'</section>';
    }
    content+=productCard(value);
    if(value.history?.length)content+=`<details class="asset-form-section"><summary>此包装已有 ${value.history.length} 条近期入库登记</summary><p>再次入库必须填写重复收货原因，请先核对是否为同一包装。</p><ul>${value.history.map(h=>`<li>#${h.id} · ${esc(h.created_at)} · ${esc(h.actor_name)} · 实收 ${h.actual_quantity}</li>`).join('')}</ul></details>`;
    if(intake()&&value.can_manage&&task==='receive')content+=`<details class="asset-form-section" open><summary>${value.draft?'待建档资料：'+esc(value.draft.name):'更正匹配或登记重码'}</summary><p class="asset-muted">${esc(value.parsed.parse_error||'核对后暂存，确认入库时一起保存。')}</p><div class="asset-actions">${button('edit-draft','编辑资料 / 选择已有型号')}${button('new-draft','另建物料档案')}${item?.tracking==='unit'?button('new-unit','在此型号下新增实物'):''}${button('duplicate-entry','新增重码条目')}</div></details>`;
    $('asset-scan-preview').innerHTML=content;
  }
  async function resolveOne(raw){
    const own=++sequence;resolved=resolvedCount=null;preview.replaceChildren();status('正在识别…');
    try{
      const value=await lookup(raw,'general');if(own!==sequence)return {status:'stale'};
      resolved=value;renderResult(value);queue();
      let message=value.parsed.quantity_error||'已识别，等待选择操作。';
      let continuous=false;
      if(context.itemId&&value.item&&Number(context.itemId)!==value.item.id)message='扫描结果不是当前物料，请核对标签后重扫。';
      else if(value.unit&&value.item?.active&&batchTasks.includes(task)){
        if(task==='count'&&!context.takeId)message='已找到实物。请选择盘点任务后再扫。';
        else if(currentUnits().has(value.unit.id)){
          message='此实物已在本次清单中。';
          status(message);feedback('duplicate',value.item.name,message,true);
          return {status:'duplicate',continuous:true};
        }else{
          message=addUnit(value);continuous=true;
        }
      }
      status(message);
      const item=value.item,unit=value.unit;
      const title=item?.name||value.supplier_lookup?.product?.name||value.parsed.code||'已读取标签';
      const summary=[unit&&'U:'+unit.id,item?.specification,unit&&(unit.campus_name||unit.location)].filter(Boolean).join(' · ');
      feedback('success',title,summary?summary+' · '+message:message,true);
      return {status:'success',continuous};
    }catch(error){
      if(own!==sequence)return {status:'stale'};
      status(error.message);feedback('error','识别未完成',error.message,true);
      if(!rawField.value){rawField.value=raw;window.FormControls?.refresh(rawField);}
      return {status:'failure',message:error.message};
    }
  }
  function resolve(raw){
    if(accountRetired)return {status:'stale'};
    if(/^S:[0-9a-f]{20}$/i.test(raw)){
      if(!['general','search'].includes(task)){
        const message='规格标签仅用于库存查询，请扫描具体型号或单件标签。';
        status(message);feedback('error','不能用于登记',message,true);
        return {status:'failure',message};
      }
      clearResult();
      const path='/assets?type=specs&q='+encodeURIComponent(raw.toUpperCase());
      preview.innerHTML='<section class="asset-scan-result-card"><h3>已识别规格标签</h3><p>规格包含的全部型号及库存可在汇总列表中查看。</p><a class="btn primary" href="'+esc(path)+'">查看规格库存</a></section>';
      status('已识别规格标签，点击查看库存。');feedback('success','规格标签','点击查看库存',true);
      return {status:'success',continuous:false};
    }
    if(task==='receive'||activeCount()){
      const saved=loadStoredScans();
      if(saved&&!draftsLoaded){
        const epoch=scanEpoch;
        return saved.then(()=>epoch===scanEpoch?resolve(raw):{status:'stale'});
      }
      return task==='receive'?collectReceipt(raw):collectCount(raw);
    }
    if(!canQueueUnits())return resolveOne(raw);
    if(unitPending>=20){
      status('识别中，请稍等再扫。');
      if(!rawField.value){rawField.value=raw;window.FormControls?.refresh(rawField);}
      return {status:'failure',message:'待识别标签已满'};
    }
    const own=scanEpoch;
    unitPending++;queue();
    const result=unitTail.then(()=>own===scanEpoch?resolveOne(raw):{status:'stale'}).finally(()=>{
      if(own===scanEpoch){unitPending--;queue();}
    });
    unitTail=result.catch(()=>{});
    return result;
  }
  function receive(value){
    if(value.item.tracking==='unit'){
      core.open('新增实物 · '+value.item.name,`<div class="asset-operation-summary"><strong>${esc(value.item.name)}</strong><p>本次将新增独立的实物编号，请填写实际收到的件数。</p></div>`+
        `<label>实际校区<select name="campus_id" required>${options(core.catalog.campuses.filter(c=>c.active),context.campusId||'','请选择')}</select></label>`+input('quantity','实收件数',1,'type="number" inputmode="numeric" min="1" max="100" step="1" required')+
        '<label>厂家 SN（选填，一件一行）<textarea name="serials" rows="3"></textarea></label>'+reason(true),'units/receive',{item_id:value.item.id},['quantity','campus_id']);
      return;
    }
    return core.scanQuantity('receive',value.item.id,context);
  }
  function create(value){
    if(intake()){const v=ensureEntry(value);resolved=v;setTask('receive');editDraft([v]).catch(e=>status(e.message));return;}
    const p=value.parsed,product=value.supplier_lookup?.product;
    const fields='<p class="asset-form-context">保存只建立档案并关联商品编号，不增加库存。'+(packages.has(p.raw)?'包装仍保留在待入库清单中，稍后统一核对入库。':'')+'</p>'+
      input('name','物料名称',(product?.name||p.model||'').slice(0,120),'required maxlength="120"')+
      input('specification','厂家型号',(product?.model||p.model||'').slice(0,120),'maxlength="120"')+
      `<p class="asset-muted">商品编号：${esc(p.code||'')}</p>`+input('unit','计量单位','个','required maxlength="12"')+
      '<label>物料用途<select name="kind"><option value="consumable">耗材（使用后无需归还）</option><option value="returnable">设备 / 工具（借用后归还）</option></select></label>'+
      '<label id="scan-create-tracking" hidden>设备如何管理<select name="returnable_mode" disabled><option value="unit">逐件追踪，选择具体实物借还</option><option value="quantity">按数量借还，无需逐件贴码</option></select></label>';
    core.open('确认物料档案',fields,'catalog/items',{supplier_code:p.code});
    const kind=$('asset-form').elements.kind,tracking=$('scan-create-tracking');
    if(kind&&tracking)kind.addEventListener('change',()=>{tracking.hidden=kind.value!=='returnable';tracking.querySelector('select').disabled=tracking.hidden;});
  }
  function bind(value){
    if(intake()){const v=ensureEntry(value);resolved=v;setTask('receive');editDraft([v],'existing').catch(e=>status(e.message));return;}
    const p=value.parsed,seed=value.supplier_lookup?.product?.model||p.model||p.code;
    const candidates=(value.candidates||[]).filter(i=>i.active&&i.tracking!=='status');
    core.open('关联已有物料',`<p class="asset-form-context">把 ${esc(p.code)} 关联到确认无误的本地物料。保存关联不增加库存。</p><label>搜索名称或型号<input id="scan-bind-query" value="${esc(seed)}" maxlength="120"></label><div class="asset-actions"><button type="button" class="btn" id="scan-bind-search">搜索物料</button></div><p id="scan-bind-status" role="status">${candidates.length?'已找到 '+candidates.length+' 个同型号候选。':'输入名称或型号，搜索已有物料。'}</p><label>本地物料<select name="item_id" required>${options(candidates.map(i=>({...i,name:i.name+(i.specification?' · '+i.specification:'')})),'','请选择')}</select></label>`+reason(true),'identifiers',{code:p.code},['item_id']);
    const search=$('scan-bind-search');if(!search)return;
    let searchSequence=0;
    const run=async()=>{
      const own=++searchSequence,field=$('scan-bind-query'),message=$('scan-bind-status'),select=$('asset-form').elements.item_id;
      try{
        message.textContent='正在搜索…';
        const found=await core.api('items?q='+encodeURIComponent(field.value.trim()));
        if(own!==searchSequence||!search.isConnected)return;
        const values=found.items.filter(i=>i.active&&!['status','migrating'].includes(i.tracking));
        select.innerHTML=options(values.map(i=>({...i,name:i.name+(i.specification?' · '+i.specification:'')})),'','请选择');
        message.textContent=values.length?'找到 '+values.length+' 个候选，请核对型号后选择。':'没有找到可关联物料，可修改关键词或返回建档。';
      }catch(error){if(own===searchSequence&&message.isConnected)message.textContent=error.message;}
    };
    search.onclick=run;$('scan-bind-query').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();run();}};
    if(!candidates.length)run();
  }
  function ensureEntry(value){
    if(value.key&&packages.get(value.key)===value)return value;
    if(currentPackages().length>=20)throw Error('每批最多 20 条，请先入库当前清单。');
    const existing=[...packages.values()].find(v=>v.parsed.raw===value.parsed.raw);
    if(existing)return existing;
    value.key=scanKey();value.state='ready';value.campusId=context.campusId||'';value.scopeItemId=Number(context.itemId)||null;
    packages.set(value.key,value);saveScan(value);return value;
  }
  async function editDraft(values,mode='auto'){
    if(core.blocked)return;
    if(!core.catalog.can_manage||values.some(value=>value.can_manage===false))throw Error('补充档案和关联编号需要管理权限。');
    if(!values.length)throw Error('请先勾选需要统一填写的条目。');
    const first=values[0],p=first.parsed,newIdentity=mode==='new',seed=first.draft||first.item||{};
    const data={name:seed.name||'',specification:seed.specification||'',unit:seed.unit||'个',kind:seed.kind||(p.type==='package'||p.type==='supplier'?'consumable':'returnable'),category:seed.category||'',returnable_mode:seed.returnable_mode||(seed.tracking==='quantity'?'quantity':'unit')};
    let items=(first.candidates||[]).filter(i=>i.active&&!['status','migrating','legacy'].includes(i.tracking));
    if(first.item&&!items.some(i=>i.id===first.item.id))items.unshift(first.item);
    const existing=mode==='existing'||(!newIdentity&&!first.draft&&!!first.item);
    const conflict=values.some(v=>v.matches?.length||v.unit)||newIdentity;
    const fields=`<p class="asset-form-context">本次编辑 ${values.length} 条。资料暂存，确认整批入库前不写入库存。原码：${esc(p.raw)}</p>`+
      `<label>档案来源<select name="draft_mode"><option value="new" ${!existing?'selected':''}>建立型号档案</option><option value="existing" ${existing?'selected':''}>选择已有型号</option></select></label>`+
      `<div id="scan-draft-existing"><label>搜索名称或型号<input id="scan-draft-query" maxlength="120"></label><button type="button" class="btn" id="scan-draft-search">搜索物料</button><p id="scan-draft-search-status" role="status"></p><label>已有型号<select name="draft_item">${options(items.map(i=>({...i,name:`${i.name} · ${i.specification||'未填写规格'} · M:${i.id}`})),first.item?.id||'','请选择')}</select></label></div>`+
      '<div id="scan-draft-new">'+input('name','物料名称',data.name,'required maxlength="120"')+input('specification','厂家型号 / 规格',data.specification,'maxlength="120"')+input('unit','计量单位',data.unit,'required maxlength="12"')+
      `<label>类别<select name="category">${options(core.catalog.categories.filter(c=>c.active).map(c=>({id:c.name,name:c.name})),data.category,'未分类')}</select></label>`+
      `<label>物料用途<select name="kind">${options([{id:'consumable',name:'数量耗材'},{id:'returnable',name:'设备 / 工具'}],data.kind)}</select></label>`+
      `<label id="scan-draft-tracking">设备如何管理<select name="returnable_mode">${options([{id:'unit',name:'逐件：每个厂家码对应一台实物'},{id:'quantity',name:'按数量借还'}],data.returnable_mode)}</select></label>`+
      `<label><input type="checkbox" name="force_new" ${newIdentity||first.force_new?'checked':''}> 确认为独立档案，允许同名同规格</label></div>`+
      `<label>冲突或另建说明<textarea name="conflict_reason" maxlength="500" ${conflict?'required':''}>${esc(first.conflict_reason||'')}</textarea></label>`;
    core.open('编辑待入库资料',fields,'scan/draft',{});
    const form=$('asset-form');localEdit={values,items,newIdentity};
    const update=()=>{
      const isNew=form.elements.draft_mode.value==='new';
      for(const [id,disabled] of [['scan-draft-new',!isNew],['scan-draft-existing',isNew]]){
        $(id).hidden=disabled;for(const el of $(id).querySelectorAll('input,select,textarea,button'))el.disabled=disabled;
      }
      const show=isNew&&form.elements.kind.value==='returnable';
      $('scan-draft-tracking').hidden=!show;form.elements.returnable_mode.disabled=!show;
      form.elements.draft_item.required=!isNew;
      form.elements.conflict_reason.required=conflict||(isNew&&form.elements.force_new.checked);
    };
    form.elements.draft_mode.onchange=update;form.elements.kind.onchange=update;form.elements.force_new.onchange=update;update();
    $('asset-save').textContent='暂存资料并返回';
    const search=$('scan-draft-search');
    search.onclick=async()=>{
      const message=$('scan-draft-search-status'),field=$('scan-draft-query'),select=form.elements.draft_item;
      try{
        const found=await core.api('items?'+new URLSearchParams({q:field.value,per_page:100}));
        if(!search.isConnected)return;
        localEdit.items=found.items.filter(i=>i.active&&!['status','migrating','legacy'].includes(i.tracking));
        select.innerHTML=options(localEdit.items.map(i=>({...i,name:`${i.name} · ${i.specification||'未填写规格'} · M:${i.id}`})),'','请选择');
        message.textContent=`找到 ${found.total} 项，显示前 ${localEdit.items.length} 项，可细化关键词。`;
      }catch(error){if(message.isConnected)message.textContent=error.message;}
    };
    $('scan-draft-query').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();search.click();}};
    if(existing&&!items.length)search.click();
  }
  $('asset-form').addEventListener('submit',e=>{
    if(scanConfirmation&&(offline()||scanConfirmation.needsReview)){
      e.preventDefault();e.stopImmediatePropagation();
      $('asset-form-status').textContent=offline()?'当前离线。清单已保留，联网后返回清单重新核对。':'网络已恢复，请返回清单重新核对，再提交登记。';
      return;
    }
    if(!localEdit)return;
    e.preventDefault();e.stopImmediatePropagation();
    const form=$('asset-form'),data=new FormData(form),{values,items,newIdentity}=localEdit;
    const isNew=data.get('draft_mode')==='new',item=isNew?null:items.find(i=>i.id===Number(data.get('draft_item')));
    if(!isNew&&!item){$('asset-form-status').textContent='请搜索并选择已有型号。';return;}
    const draft=isNew?{name:data.get('name').trim(),specification:data.get('specification').trim(),unit:data.get('unit').trim(),category:data.get('category'),kind:data.get('kind'),...(data.get('kind')==='returnable'?{returnable_mode:data.get('returnable_mode')||'unit'}:{})}:null;
    const id=isNew?(!newIdentity&&values.length===1&&values[0].draft_id||'draft:'+crypto.randomUUID()):null;
    if(isNew){drafts.set(id,draft);for(const v of packages.values())if(v.draft_id===id){v.draft=draft;v.force_new=!!data.get('force_new');v.conflict_reason=data.get('conflict_reason').trim();}}
    for(const v of values){
      v.item=item;v.draft=draft;v.draft_id=id;v.unit=null;v.error='';v.state='ready';v.edited=true;
      v.code_role=(draft?.kind==='returnable'&&draft.returnable_mode==='unit'||item?.tracking==='unit')&&v.parsed.type!=='package'?'serial':'item';
      v.intent=isNew?'new_item':v.code_role==='serial'?'new_unit':'bind';
      v.force_new=!!data.get('force_new');v.conflict_reason=data.get('conflict_reason').trim();
      v.target_type=item?'item':undefined;v.target_id=item?.id;
      if(v.code_role==='serial')v.quantity=1;
    }
    localEdit=null;$('asset-dialog').close();queue();
    if(resolved)renderResult(resolved);
    status('资料已暂存，请继续扫码或核对整批入库。');
  },true);
  $('asset-dialog').addEventListener('close',()=>{localEdit=scanConfirmation=null;});
  function batchReceive(){
    const values=currentPackages();if(!values.length)throw Error('待入库包装清单为空。');
    if(offline())throw Error('联网后可核对入库。');
    if(values.length>20)throw Error('每批最多登记 20 个包装，请移除多余包装，或从具体物料的扫码入库入口分批核对。');
    if(values.some(receiptIssue))throw Error('请等待查询完成，并处理清单中未关联或异常的条目。');
    const campuses=core.catalog.campuses.filter(c=>c.active),defaultCampus=context.campusId||(campuses.length===1?campuses[0].id:'');
    const fields=values.map((v,i)=>`<fieldset class="asset-form-section"><legend>${esc(effectiveItem(v).name)} · ${esc(v.parsed.code||v.parsed.raw)}</legend><p class="asset-muted">${v.draft?'将创建档案 · ':''}标签数量：${v.code_role==='serial'?'一件实物':v.parsed.label_quantity??'未提供，请填写'}</p>`+
      input('q'+i,'实收数量',v.quantity??(v.code_role==='serial'?1:v.parsed.label_quantity)??'',`type="number" inputmode="numeric" min="1" max="${v.code_role==='serial'?1:effectiveItem(v).tracking==='unit'?100:1000000000}" step="1" required`)+
      `<label>校区<select name="c${i}" required>${options(campuses,v.campusId||defaultCampus,'请选择')}</select></label>`+
      (v.history?.length?`<label>重复登记核对原因<textarea name="d${i}" required maxlength="500">${esc(v.duplicateReason||'')}</textarea></label>`:'')+'</fieldset>').join('');
    core.open('核对整批入库',`<div class="asset-operation-summary"><strong>本次登记 ${values.length} 条</strong><p>核对实收数量与实际校区，确认后统一建档并入库。</p></div><label>统一设置入库校区<select id="scan-batch-campus">${options(campuses,'','可统一选择，也可逐条设置')}</select></label>`+fields+reason(false),'scan/batch',{},[],form=>({receipts:values.map((v,i)=>({raw:v.parsed.raw,...(v.item?{item_id:v.item.id}:{}),quantity:Number(form.get('q'+i)),campus_id:Number(form.get('c'+i)),receipt_version:v.receipt_version??0,duplicate_reason:form.get('d'+i)||'',reason:form.get('reason'),...(intake()?{entry_id:v.key,match_version:v.match_version,draft_id:v.draft_id||undefined,draft:v.draft||undefined,intent:v.intent||'receive',code_role:v.code_role||'item',target_type:v.target_type,target_id:v.target_id,force_new:!!v.force_new,conflict_reason:v.conflict_reason||''}:{})}))}));
    const common=$('scan-batch-campus');if(!common)return;
    scanConfirmation={needsReview:false};
    const form=$('asset-form');form.elements.reason.value=batchReason;window.FormControls?.refresh(form.elements.reason);
    for(const [i,entry] of values.entries())for(const [prefix,key] of [['q','quantity'],['c','campusId'],['d','duplicateReason']]){
      const field=form.elements[prefix+i];if(field)field.oninput=()=>{entry[key]=field.value;if(key!=='duplicateReason')saveScan(entry);};
    }
    form.elements.reason.oninput=()=>{batchReason=form.elements.reason.value;};
    common.onchange=()=>{if(common.value)values.forEach((entry,i)=>{form.elements['c'+i].value=common.value;entry.campusId=common.value;saveScan(entry);});};
    $('asset-save').textContent=`确认整批入库（${values.length} 个包装）`;
  }
  async function submitUnits(){
    let values=[...currentUnits().values()];if(!values.length)throw Error('请先扫描实物加入本次清单。');
    if(task==='count'){
      if(!context.takeId)throw Error('请先选择盘点任务。');
      if(offline())throw Error('联网后可核对盘点。');
      if(countReview)return;
      const takeId=context.takeId,epoch=scanEpoch;
      const entries=entriesForCount(takeId);
      if([...entries.values()].some(entry=>entry.state!=='ready'))throw Error('请先核对清单中待识别的标签。');
      if(context.onSelected){await context.onSelected(values);close();return;}
      if(core.blocked)throw Error('请先恢复上一笔待确认登记。');
      const controller=new AbortController();
      const timeout=setTimeout(()=>controller.abort(),15000);
      countReview=controller;queue();
      try{
        const currentTake=await core.api('units/stocktakes/'+takeId,null,{signal:controller.signal});
        if(!dialog.open||!activeCount()||context.takeId!==takeId||scanEpoch!==epoch)return;
        if(offline())throw Error('联网后可核对盘点。');
        if(currentTake.take.status!=='open')throw Error('这次盘点已经结束，清单中的标签仍可查看和移除。');
        if([...entries.values()].some(entry=>entry.state!=='ready'))throw Error('请先核对清单中待识别的标签。');
        const seen=new Set(currentTake.units.filter(unit=>unit.seen_at).map(unit=>unit.unit_id));
        context.unitIds=currentTake.units.map(unit=>unit.unit_id);
        const previouslySeen=[...entries.values()].filter(entry=>seen.has(entry.unitId));
        for(const entry of previouslySeen)forgetCount(entry);
        values=[...currentUnits().values()];
        if(previouslySeen.length){
          status(`已有 ${previouslySeen.length} 件在本次盘点中登记，已从待登记清单移除。`);
          return;
        }
        if(!values.length)return;
      }catch(error){
        if(!dialog.open||scanEpoch!==epoch)return;
        if(controller.signal.aborted)throw Error('盘点查询超时，清单已保留，可以重新核对。');
        throw error;
      }finally{
        clearTimeout(timeout);
        if(countReview===controller){countReview=null;if(dialog.open)queue();}
      }
      if(core.blocked)throw Error('请先恢复上一笔待确认登记。');
      const outside=unitsOutsideTake(values);
      core.open('核对盘点实物',`<div class="asset-operation-summary"><strong>盘点 #${context.takeId} · 本次 ${values.length} 件</strong><p>${values.map(u=>'U:'+u.id).join('、')}</p><p>请确认已在现场核对这些实物。${outside.length?'其中 '+outside.map(u=>'U:'+u.id).join('、')+' 在盘点范围外，将单独记录为差异，不改变位置。':''}</p></div>`+reason(true),'units/stocktakes/scan-batch',{take_id:context.takeId,unit_ids:values.map(u=>u.id)});
      scanConfirmation={needsReview:false};
    }else await window.AssetUnits.scanOperate(task,values,context);
  }
  function forgetReceipt(entry){
    packages.delete(entry.key);lookupJobs.get(entry.key)?.cancel();forgetScan(entry.key);
    if(resolved===entry)clearResult();
  }
  async function act(action,element){
    if(action==='edit-selected'){await editDraft(currentPackages().filter(v=>v.checked));return;}
    if(action==='uncheck-packages'){for(const v of currentPackages())v.checked=false;queue();return;}
    if(action==='edit-package'){const v=currentPackages()[Number(element.dataset.index)];if(v){resolved=v;await editDraft([v]);}return;}
    if(action==='open-list'){openList();return;}
    if(action==='show-result'){showDetails();return;}
    if(action==='continue-scan'){continueScan();return;}
    if(action==='close-camera'){close();return;}
    if(action==='retry-package'||action==='review-package'){
      const value=currentPackages()[Number(element.dataset.index)];if(!value)return;
      if(action==='retry-package'){refreshReceipt(value);return;}
      resolved=value;renderResult(value);preview.scrollIntoView({block:'start'});preview.focus({preventScroll:true});return;
    }
    if(action==='remove-package'){const value=currentPackages()[Number(element.dataset.index)];if(value)forgetReceipt(value);queue();return;}
    if(action==='clear-packages'){for(const value of currentPackages())forgetReceipt(value);if(!packages.size){batchReason='';drafts.clear();}queue();return;}
    if(action==='batch-receive'){batchReceive();return;}
    if(['remove-count','retry-count','review-count'].includes(action)){
      const entry=activeCount()&&entriesForCount(context.takeId).get(element.dataset.countKey);
      if(!entry)return;
      if(action==='remove-count'){forgetCount(entry);queue();}
      else if(action==='retry-count')await checkCount(entry,true);
      else if(entry.value){resolved=entry.value;resolvedCount=entry;renderResult(resolved);showDetails();}
      return;
    }
    if(action==='remove-unit'){
      const id=Number(element.dataset.unitId);
      if(activeCount())for(const entry of entriesForCount(context.takeId).values())if(entry.unitId===id)forgetCount(entry);
      currentUnits().delete(id);queue();return;
    }
    if(action==='clear-units'){
      if(activeCount())for(const entry of entriesForCount(context.takeId).values())forgetCount(entry);
      currentUnits().clear();queue();return;
    }
    if(action==='submit-units'){if(!unitPending)await submitUnits();return;}
    if(action==='choose-count'){await window.AssetLifecycle.openCount();return;}
    if(!resolved)return;
    const value=resolved,item=value.item;
    if(action==='select-match'){
      const match=value.matches[Number(element.dataset.match)];if(!match)return;
      value.item=match.item;value.unit=match.unit;value.target_type=match.target_type;value.target_id=match.target_id;value.draft=null;value.draft_id=null;
      value.code_role=match.unit?'serial':'item';
      renderResult(value);queue();
      if(context.itemId&&match.item.id!==Number(context.itemId)){status('选择的对象不属于当前操作物料，请重新核对。');return;}
      if(match.unit&&['borrow','return','move','count'].includes(task)){
        if(activeCount()&&resolvedCount){
          const added=applyCountMatch(resolvedCount,value);
          status(added?'已加入本次实物清单。':'此实物已在本次清单中。');queue();
        }else status(addUnit(value));
      }
      return;
    }
    if(action==='edit-draft'||action==='new-draft'||action==='new-unit'){
      const entry=ensureEntry(value);setTask('receive');resolved=entry;
      await editDraft([entry],action==='new-draft'?'new':action==='new-unit'?'existing':'auto');return;
    }
    if(action==='duplicate-entry'){
      if(currentPackages().length>=20)throw Error('每批最多 20 条，请先入库当前清单。');
      const entry={...value,key:scanKey(),position:undefined,checked:false,edited:false};
      packages.set(entry.key,entry);saveScan(entry);resolved=entry;queue();await editDraft([entry],item?.tracking==='unit'?'existing':'new');return;
    }
    if(action==='print-result'&&item){await window.AssetLabels.open([value.unit||item]);return;}
    if(action==='send-to-intake'){
      clearResult();setTask('receive');collectReceipt(value.parsed.raw);openList();return;
    }
    if(action==='details'){location.href=core.itemDetailUrl(item.id);return;}
    if(action==='unit-details'){await window.AssetUnits.showRecord(item.id,value.unit.id);return;}
    if(action==='create'){create(value);return;}
    if(action==='bind'){bind(value);return;}
    if(!item?.active)throw Error('此物料已停用，仅可查看资料。');
    if(context.itemId&&Number(context.itemId)!==item.id)throw Error('扫描结果不属于当前操作物料。');
    if(!allowedActions(value).includes(action))throw Error('当前物料状态或权限不允许此操作。');
    if(action==='receive'){
      if(intake()){setTask('receive');$('asset-scan-preview').replaceChildren();collectReceipt(value.parsed.raw);return;}
      if(value.parsed.type==='package'){setTask('receive');$('asset-scan-preview').replaceChildren();collectReceipt(value.parsed.raw);return;}
      await receive(value);return;
    }
    if(value.unit){
      if(task!==action){setTask(action);renderResult(value);}
      if(action==='count'&&!context.takeId){await window.AssetLifecycle.openCount();return;}
      if(!currentUnits().has(value.unit.id))addUnit(value);
      await submitUnits();return;
    }
    if(item.tracking==='unit'){
      if(action==='count'){await window.AssetLifecycle.openCount();return;}
      await window.AssetUnits.show(item.id);status('已打开具体实物清单，请选择要'+taskNames[action].replace('扫码','')+'的实物。');return;
    }
    await core.scanQuantity(action,item.id,context);
  }
  $('asset-scan')?.addEventListener('click',()=>open('receive'));
  $('asset-scan-close').onclick=close;
  $('asset-scan-mode').onchange=()=>{
    $('asset-camera-stop')?.click();if(activeCount())cancel();clearResult();setTask($('asset-scan-mode').value);status(hints[task]);focusScanInput();resumeDraftQueries();
  };
  function submitRaw(){
    const raw=rawField.value.trim();
    if(!raw)return;
    rawField.value='';window.FormControls?.refresh(rawField);rawField.focus();
    return resolve(raw);
  }
  $('asset-scan-form').onsubmit=e=>{e.preventDefault();submitRaw();};
  rawField.onkeydown=e=>{if(e.key===$('asset-scan-end').value&&!e.shiftKey&&!e.isComposing){e.preventDefault();submitRaw();}};
  dialog.addEventListener('click',e=>{const target=e.target.closest('[data-scan-action]');if(target)act(target.dataset.scanAction,target).catch(error=>status(error.message));});
  dialog.addEventListener('change',e=>{if(e.target.dataset.scanSelect){const v=packages.get(e.target.dataset.scanSelect);if(v)v.checked=e.target.checked;}});
  let suspended=false;
  dialog.addEventListener('asset-dialog-suspended',()=>{suspended=true;});
  dialog.addEventListener('close',()=>{
    if(suspended){suspended=false;return;}
    if(!dialog.open)cancel();
  });
  dialog.addEventListener('asset-dialog-resumed',()=>{
    queue();focusScanInput();resumeDraftQueries();
    if(refreshAfterSave&&resolved){refreshAfterSave=false;if(task==='receive')renderResult(resolved);else resolve(resolved.parsed.raw);}
  });
  document.addEventListener('click',e=>{
    const target=e.target.closest('[data-asset-scan-task]');if(!target)return;
    e.preventDefault();open(target.dataset.assetScanTask,{itemId:Number(target.dataset.itemId)||undefined,campusId:Number(target.dataset.campusId)||undefined,takeId:Number(target.dataset.takeId)||undefined});
  });
  document.addEventListener('asset-operation-saved',e=>{
    const {path,body}=e.detail;
    if(path==='scan/batch'){
      const rawWithoutId=new Set();
      for(const receipt of body.receipts){
        if(receipt.entry_id){const entry=packages.get(receipt.entry_id);if(entry)forgetReceipt(entry);else forgetScan(receipt.entry_id);}
        else rawWithoutId.add(receipt.raw);
      }
      if(rawWithoutId.size)forgetSavedReceipts(rawWithoutId);
      if(task==='receive'){
        batchReason='';clearResult();queue();showView('scan');focusScanInput();status('整批包装已入库，可以继续扫描。');feedback('success','整批入库完成',`本次 ${body.receipts.length} 个包装已保存`,true);
      }
    }else if(['scan/receive','scan/create-receive'].includes(path)){
      forgetSavedReceipts(new Set([body.raw]));clearResult();queue();rawField.value='';window.FormControls?.refresh(rawField);status('已入库，可以继续扫描。');
    }else if(path==='units/operate'){
      for(const entries of unitQueues.values())for(const unit of body.units)if(entries.get(unit.id)?.version===unit.version)entries.delete(unit.id);
      clearResult();queue();status('实物操作已保存，可以继续扫描。');
    }else if(path==='units/stocktakes/scan-batch'){
      forgetSavedCount(body);
      if(activeCount()&&context.takeId===body.take_id){clearResult();queue();status('本批盘点已登记，可以继续扫描。');}
    }else if(path==='identifiers'||path==='catalog/items'){
      const code=String(body.code||body.supplier_code||'').trim().toUpperCase();
      for(const entry of packages.values())if(code&&entry.parsed.code===code)refreshReceipt(entry);
      refreshAfterSave=!!resolved;
    }
    else if(path==='units/receive'){clearResult();status('实物已入库，可以继续扫描。');}
    else if(path==='operations'){clearResult();status('操作已保存，可以继续扫描。');}
  });
  function afterStoredScans(action){
    const saved=loadStoredScans();
    if(saved&&!draftsLoaded)void saved.then(action);
    else action();
  }
  function forgetSavedReceipts(labels){
    afterStoredScans(()=>{
      for(const entry of packages.values())if(labels.has(entry.parsed.raw))forgetReceipt(entry);
      if(task==='receive')queue();
    });
  }
  function forgetSavedCount(body){
    const savedIds=new Set(body.unit_ids);
    afterStoredScans(()=>{
      for(const entry of entriesForCount(body.take_id).values())if(savedIds.has(entry.unitId||entry.observedUnitId))forgetCount(entry);
      const units=unitQueues.get('count:'+body.take_id);
      for(const id of savedIds)units?.delete(id);
      if(activeCount()&&context.takeId===body.take_id)queue();
    });
  }
  function cancel(){
    sequence++;receiptEpoch++;resetUnitScans();
    countReview?.abort();countReview=null;
    flushingLookups=true;for(const job of [...lookupJobs.values()])job.cancel();flushingLookups=false;
    for(const entry of packages.values())if(entry.state==='loading'){entry.lookup++;entry.state='error';entry.error='识别已中断，请重试';}
    for(const list of countDrafts.values())for(const entry of list.values())if(entry.state==='loading')entry.state='deferred';
  }
  function retry(raw){
    if(task==='receive'){
      const entry=currentPackages().find(value=>value.parsed.raw===raw);
      if(entry)return refreshReceipt(entry);
    }else if(activeCount()){
      const entry=[...entriesForCount(context.takeId).values()].find(value=>value.raw===raw&&value.state!=='ready');
      if(entry)return checkCount(entry,true);
    }
    return resolve(raw);
  }
  window.AssetScan={open,resolve,retry,cancel,selectInput,showDetails,openList,dialog,
    get resolved(){return resolved;},get task(){return task;},get hasUnsavedScans(){return unsavedScans.size>0;}};
  let scanShortcut=window.location?.search?new URLSearchParams(window.location.search).get('scan'):null;
  document.addEventListener('assets-loaded',()=>{
    if(scanShortcut==='1'||scanShortcut==='receive'){
      const mode=scanShortcut==='receive'?'receive':'general';scanShortcut=null;
      if(!dialog.open)open(mode);
    }
    afterStoredScans(resumeDraftQueries);
  });
  window.addEventListener('offline',()=>{
    cancel();clearResult(false);
    if(scanConfirmation)scanConfirmation.needsReview=true;
    for(const entry of packages.values()){entry.state='deferred';entry.error='';}
    for(const [takeId,entries] of countDrafts){
      unitQueues.delete('count:'+takeId);
      for(const entry of entries.values()){entry.unitId=null;entry.value=null;entry.state='deferred';entry.error='';}
    }
    if(dialog.open)queue();
    storageNotice();
  });
  window.addEventListener('online',()=>{storageNotice();resumeDraftQueries();});
  window.addEventListener('xtyf:pwa-owner-changed',async()=>{
    if(!window.XTYFPwaLocal||await window.XTYFPwaLocal.owner().catch(()=>null))return;
    const hadScanForm=!!(scanConfirmation||localEdit);
    accountRetired=true;cancel();packages.clear();countDrafts.clear();drafts.clear();unitQueues.clear();unsavedScans.clear();clearResult(false);
    rawField.value='';queueHost.replaceChildren();batchReason='';localEdit=null;
    if(hadScanForm&&!core.writing)$('asset-dialog').close();
    if(dialog.open)close();
    $('asset-status').textContent='登录账号已变更，请刷新后继续扫码。';
  });
})();
