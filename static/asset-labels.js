/* Preview and save the same authenticated PDF bytes. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id),form=$('asset-label-form'),link=$('asset-label-download');
  const Layout=window.AssetLabelLayout,print=$('asset-label-print'),retry=$('asset-label-retry');
  const presets=$('asset-label-size'),previewButton=$('asset-label-show-preview'),sheetKeys=['margin_x','margin_y','gap_x','gap_y'];
  const textFields=[...form.querySelectorAll('[data-label-text-field]')];
  const specTitles=form.querySelectorAll('[data-label-spec-title]');
  const SETTINGS_KEY='xtyf.asset.labels.v3',defaults={paper:'thermal',width:50,height:30,layout:'auto',font:11,font_width:88,
    show_text:true,show_qr:true,show_barcode:false,auto_fit:true,
    margin_x:10,margin_y:10,gap_x:0,gap_y:0};
  for(const input of textFields){
    const key=input.dataset.labelTextField;
    defaults[input.name]=input.defaultChecked;
    defaults[key+'_font']=Number(form.elements[key+'_font'].defaultValue);
    defaults[key+'_overflow']=form.elements[key+'_overflow'].value;
  }
  let customSize=false,labelKind='item';
  function setValues(values){
    for(const [key,value] of Object.entries(values)){
      const input=form.elements[key];
      if(input.type==='checkbox')input.checked=value;
      else input.value=String(value);
    }
  }
  function syncTextControls(){
    const enabled=form.elements.show_text.checked;
    const fields=$('asset-label-text-fields'),settings=$('asset-label-text-settings');
    fields.disabled=fields.hidden=!enabled;
    for(const input of textFields){
      const {labelTextField,labelKinds}=input.dataset;
      const available=!labelKinds||labelKinds.split(' ').includes(labelKind);
      input.disabled=input.parentElement.hidden=!available;
      const row=$('asset-label-text-'+labelTextField);
      row.hidden=!available||!input.checked;
      for(const control of row.querySelectorAll('input, select'))control.disabled=row.hidden;
    }
    settings.disabled=settings.hidden=!enabled||!textFields.some(input=>!input.disabled&&input.checked);
  }
  function layoutOptions(opts){
    return {...opts,show_text:opts.show_text&&textFields.some(input=>!input.disabled&&opts[input.name])};
  }
  function setFontSizes(size){
    const secondary=Math.round(Math.max(4,size*.77)*2)/2;
    for(const input of textFields){
      const key=input.dataset.labelTextField;
      form.elements[key+'_font'].value=key==='name'?size:secondary;
    }
  }
  function settings(){
    const o={};
    for(const [key,value] of Object.entries(defaults)){
      const input=form.elements[key];
      if(typeof value==='number'){
        const hidden=input.matches(':disabled')||
          (sheetKeys.includes(key)&&form.elements.paper.value==='thermal');
        const number=input.valueAsNumber;
        const invalid=!Number.isFinite(number)||number<Number(input.min)||number>Number(input.max);
        o[key]=hidden&&invalid?value:number;
      }else o[key]=typeof value==='boolean'?input.checked:input.value;
    }
    Layout.compute(o.width,o.height,o.layout,o);
    if(!['thermal','a4'].includes(o.paper))throw Error('纸张类型无效');
    if(!Number.isFinite(o.font)||o.font<6||o.font>18||!Number.isFinite(o.font_width)||o.font_width<70||o.font_width>110)throw Error('字体参数无效');
    for(const input of textFields){
      const key=input.dataset.labelTextField;
      if(!Number.isFinite(o[key+'_font'])||o[key+'_font']<4||o[key+'_font']>36)throw Error('各项文字字号须为 4–36 pt');
      if(!['wrap','truncate'].includes(o[key+'_overflow']))throw Error('过长文字处理方式无效');
    }
    for(const key of sheetKeys){
      const field=form.elements[key];
      if(!Number.isFinite(o[key])||o[key]<0||o[key]>Number(field.max))throw Error('A4 边距或标签间距超出范围');
    }
    return o;
  }
  function syncControls(){
    syncTextControls();
    const size=form.elements.width.valueAsNumber+'x'+form.elements.height.valueAsNumber;
    presets.value=!customSize&&[...presets.options].some(option=>option.value===size)?size:'custom';
    $('asset-label-dimensions').hidden=presets.value!=='custom';
    const a4=form.elements.paper.value==='a4',start=form.elements.start_slot;
    $('asset-label-sheet-settings').hidden=$('asset-label-start-field').hidden=!a4;
    start.disabled=!a4;
    $('asset-label-sheet').hidden=true;
    start.removeAttribute('max');
  }
  function printOptions(opts){
    const copies=form.elements.copies.valueAsNumber,maximum=Math.floor(100/records.length);
    if(!Number.isInteger(copies)||copies<1||copies>maximum)throw Error('每个标签可打印 1–'+maximum+' 张，每次共最多 100 张');
    if(opts.paper==='thermal')return {copies};
    const {width,height,margin_x,margin_y,gap_x,gap_y}=opts;
    const cols=Math.floor((210-2*margin_x+gap_x+1e-8)/(width+gap_x));
    const rows=Math.floor((297-2*margin_y+gap_y+1e-8)/(height+gap_y));
    if(cols<1||rows<1)throw Error('当前尺寸与边距无法在 A4 纸上排下一张标签');
    const limit=cols*rows,start=form.elements.start_slot,summary=$('asset-label-sheet');
    start.max=limit;
    summary.textContent=`每页 ${cols} 列 × ${rows} 行。从左上第 1 格起，先横向再到下一行。`;
    summary.hidden=false;
    const start_slot=start.valueAsNumber;
    if(!Number.isInteger(start_slot)||start_slot<1||start_slot>limit)throw Error('首页起始格须为 1–'+limit);
    return {copies,start_slot};
  }
  function remember(opts){
    try{localStorage.setItem(SETTINGS_KEY,JSON.stringify(opts));}catch(_){/* Private mode or in-progress input. */}
  }
  function restore(){
    let saved;
    try{saved=JSON.parse(localStorage.getItem(SETTINGS_KEY)||localStorage.getItem('xtyf.asset.labels.v2')||'null');}catch(_){return;}
    if(!saved||typeof saved!=='object')return;
    const f=$('asset-label-form');
    for(const [key,value] of Object.entries(defaults)){
      const v=saved[key];
      if(v===undefined)continue;
      if(typeof value==='boolean'){if(typeof v==='boolean')f.elements[key].checked=v;}
      else if(typeof value==='string'){if([...f.elements[key].options].some(o=>o.value===v))f.elements[key].value=v;}
      else if(Number.isFinite(Number(v)))f.elements[key].value=String(v);
    }
    if(saved.show_barcode===undefined)f.elements.show_barcode.checked=true;
    if(saved.name_font===undefined&&Number.isFinite(Number(saved.font)))setFontSizes(Number(saved.font));
    try{settings();}catch(_){setValues(defaults);}
  }
  let records=[],generation=0,controller=null,task=null,documentPdf=null,renderTask=null,url=null,bytes=null,page=1,pdfjs=null,renderTimer=null;
  const status=text=>$('asset-label-status').textContent=text;
  function clear(){
    clearTimeout(renderTimer);renderTimer=null;generation++;controller?.abort();controller=null;renderTask?.cancel();renderTask=null;
    if(task)task.destroy().catch(()=>{});task=null;documentPdf=null;bytes=null;
    if(url)URL.revokeObjectURL(url);
    url=null;
    for(const action of [link,print]){action.hidden=true;action.removeAttribute('href');}
    retry.hidden=previewButton.hidden=true;
    $('asset-label-preview').replaceChildren();$('asset-label-pages').hidden=true;
  }
  async function showPage(own){
    renderTask?.cancel();const current=page,doc=documentPdf,pdfPage=await doc.getPage(current);
    if(own!==generation||doc!==documentPdf||current!==page)return;
    const natural=pdfPage.getViewport({scale:1}),width=Math.min(800,$('asset-label-preview').clientWidth||600);
    const ratio=Math.min(devicePixelRatio||1,2),scale=Math.min(width/natural.width,1400/natural.height);
    const viewport=pdfPage.getViewport({scale:scale*ratio});
    const canvas=document.createElement('canvas');canvas.width=Math.ceil(viewport.width);canvas.height=Math.ceil(viewport.height);
    canvas.setAttribute('aria-label',`PDF 第 ${current} 页`);
    const rendering=pdfPage.render({canvasContext:canvas.getContext('2d'),viewport});renderTask=rendering;
    try{await rendering.promise;}catch(e){if(e.name==='RenderingCancelledException')return;throw e;}
    if(own!==generation||doc!==documentPdf||current!==page)return;
    $('asset-label-preview').replaceChildren(canvas);$('asset-label-pages').hidden=false;
    $('asset-label-page').textContent=`第 ${current} / ${doc.numPages} 页`;
    $('asset-label-prev').disabled=current===1;$('asset-label-next').disabled=current===doc.numPages;
  }
  async function render(){
    syncControls();clear();const own=generation;status('正在生成打印预览…');
    $('asset-label-layout-info').textContent='';
    try{
      const opts=settings(),job=printOptions(opts);
      const geometry=Layout.compute(opts.width,opts.height,opts.layout,layoutOptions(opts));
      remember(opts);
      $('asset-label-layout-info').textContent=Layout.warnings(geometry).join('；');
      const path='/api/assets/labels.pdf?'+new URLSearchParams({
        ids:records.map(record=>record.id).join(','),kind:labelKind,...opts,...job
      });
      let content;
      if(window.XTYF){
        const response=await window.XTYF.readResource(path);
        if(response.status!==200)throw Error('PDF 读取失败，请检查登录状态');
        content=Uint8Array.from(atob(response.body),c=>c.charCodeAt(0));
      }else{
        controller=new AbortController();const response=await fetch(path,{credentials:'same-origin',signal:controller.signal});
        if(!response.ok){const error=await response.json().catch(()=>null);throw Error(error?.error||'PDF 生成失败（'+response.status+'）');}
        content=new Uint8Array(await response.arrayBuffer());
      }
      if(own!==generation)return;
      if(content.length>20*1024*1024||new TextDecoder().decode(content.subarray(0,5))!=='%PDF-')throw Error('服务器没有返回有效 PDF');
      pdfjs??=await import('/vendor/pdfjs/pdf.mjs');if(own!==generation)return;
      const vendor=new URL('/vendor/pdfjs/',location.href).href;
      pdfjs.GlobalWorkerOptions.workerSrc=vendor+'pdf.worker.mjs';
      // Fetch fonts in the local worker, not the business frame's native API adapter.
      const loading=pdfjs.getDocument({data:content.slice(),isEvalSupported:false,enableXfa:false,useSystemFonts:true,useWorkerFetch:true,
        cMapUrl:vendor+'cmaps/',cMapPacked:true,standardFontDataUrl:vendor+'standard_fonts/',wasmUrl:vendor+'wasm/'});
      task=loading;const doc=await loading.promise;if(own!==generation){await loading.destroy();return;}
      documentPdf=doc;page=1;await showPage(own);if(own!==generation)return;
      bytes=content;url=URL.createObjectURL(new Blob([bytes],{type:'application/pdf'}));
      link.href=print.href=url;link.hidden=previewButton.hidden=false;print.hidden=!!window.XTYF;
      status(`${records.length*job.copies} 张标签 · ${doc.numPages} 页。打印时选「实际大小」或 100%。`);
      if(window.XTYF&&!window.XTYF.config?.capabilities?.includes('pdf_save')){
        link.hidden=true;status('预览已生成。可在浏览器中打开页面打印，或升级客户端以下载 PDF。');
      }
    }catch(e){if(own!==generation)return;previewFailed(e);}
  }
  function previewFailed(error){
    clear();retry.hidden=false;status('PDF 预览失败：'+error.message);
  }
  function updateSoon(){
    clear();status('正在更新打印预览…');
    renderTimer=setTimeout(render,250);
  }
  form.onsubmit=e=>{e.preventDefault();render();};
  presets.onchange=()=>{
    customSize=presets.value==='custom';
    if(!customSize){
      const [width,height]=presets.value.split('x').map(Number);
      setValues({width,height,start_slot:1});
    }
    syncControls();
    if(!customSize)updateSoon();
  };
  form.oninput=e=>{
    const key=e.target.name;
    if(!key)return;
    if(key==='font'){
      const size=Number(e.target.value);
      if(Number.isFinite(size)&&size>=6&&size<=18)setFontSizes(size);
    }
    if(['paper','width','height',...sheetKeys].includes(key))setValues({start_slot:1});
    syncControls();updateSoon();
  };
  retry.onclick=render;
  previewButton.onclick=()=>{
    const panel=$('asset-label-preview-panel');
    panel.scrollIntoView({block:'start'});
    panel.focus({preventScroll:true});
  };
  $('asset-label-recommend').onclick=()=>{
    try{
      const opts=settings(),sizes=Layout.recommend(opts.width,opts.height,opts.layout,layoutOptions(opts));
      setValues({...sizes,manufacturer_font:sizes.code_font,supplier_font:sizes.code_font,auto_fit:true});render();
    }
    catch(e){previewFailed(e);}
  };
  for(const [id,delta] of [['asset-label-prev',-1],['asset-label-next',1]])$(id).onclick=()=>{
    if(!documentPdf)return;page=Math.max(1,Math.min(documentPdf.numPages,page+delta));
    const own=generation;
    showPage(own).catch(e=>{if(own===generation)previewFailed(e);});
  };
  link.onclick=async e=>{
    if(!window.XTYF)return;e.preventDefault();if(!bytes)return;
    const own=generation;let binary='';for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
    try{await window.XTYF.invoke('download',{filename:'asset-labels.pdf',pdfBody:btoa(binary)});}
    catch(error){if(own===generation)status('PDF 保存失败：'+error.message);}
  };
  $('asset-label-close').onclick=()=>$('asset-label-dialog').close();
  $('asset-label-dialog').addEventListener('close',()=>{if(!$('asset-label-dialog').open)clear();});window.addEventListener('pagehide',clear);
  restore();syncControls();
  function open(values,kind){
    records=values;
    labelKind=kind||(records[0].item_id?'unit':'item');
    for(const title of specTitles)title.textContent=labelKind==='spec'?'计量单位':'型号 / 规格';
    const unit=!!records[0].item_id;
    const name=records.length===1&&(records[0].name||records[0].item_name);
    $('asset-label-summary').textContent=(name?name+' · ':'')+(unit?(records.length===1?'U:'+records[0].id:`${values.length} 件实物`):`${values.length} 种${labelKind==='spec'?'规格':'物料'}`);
    form.elements.copies.max=Math.floor(100/records.length);
    customSize=false;setValues({copies:1,start_slot:1});
    $('asset-label-advanced').open=$('asset-label-sheet-settings').open=false;
    window.AssetLedger.showDialog($('asset-label-dialog'));return render();
  }

  const core=window.AssetLedger,pick=$('asset-label-pick-dialog'),campus=$('asset-label-pick-campus');
  const pickList=$('asset-label-pick-units'),pickStatus=$('asset-label-pick-status');
  const pickAll=$('asset-label-pick-all'),pickClear=$('asset-label-pick-clear'),pickNext=$('asset-label-pick-next');
  const selected=new Map();
  let pickItem,pickPage=1,pickSize=20,pickRows=[],pickSequence=0;
  function updateSelection(){
    for(const field of pickList.querySelectorAll('[data-print-unit]'))field.checked=selected.has(Number(field.dataset.printUnit));
    pickAll.disabled=!pickRows.length||pickRows.every(unit=>selected.has(unit.id));
    pickNext.disabled=pickClear.disabled=!selected.size;
    pickNext.textContent=selected.size?`预览 ${selected.size} 张标签`:'预览标签';
  }
  async function loadUnits(){
    const own=++pickSequence;
    pickList.replaceChildren();
    pickRows=[];updateSelection();
    pickStatus.textContent='正在读取实物…';
    try{
      const query=new URLSearchParams({item_id:pickItem.id,campus_id:campus.value,page:pickPage,per_page:pickSize});
      const data=await core.api('units?'+query);
      if(own!==pickSequence||!pick.open)return;
      pickRows=data.units;pickPage=data.page;
      pickList.innerHTML=pickRows.map(unit=>`<div class="asset-label-pick-row"><label><input type="checkbox" data-print-unit="${unit.id}"><span><strong>U:${unit.id}</strong> ${core.esc(unit.serial?'SN '+unit.serial:'无厂家 SN')}<small>${core.esc(unit.campus_name)} · ${core.esc(unit.location||'未填写位置')}${unit.keeper_name?' · '+core.esc(unit.keeper_name):''}</small></span></label><button type="button" class="btn" data-print-one="${unit.id}" aria-label="打印 U:${unit.id} 的标签">打印此件</button></div>`).join('')+
        core.renderPager('label-units',pickPage,data.total,data.per_page||pickSize);
      pickStatus.textContent=data.total?`共 ${data.total} 件。跨页选择会保留。`:'当前校区暂无实物。';
      updateSelection();
    }catch(error){if(own===pickSequence&&pick.open)pickStatus.textContent=error.message;}
  }
  core.registerPager('label-units',(next,size)=>{pickPage=next;pickSize=size;return loadUnits();});
  function setSelected(units,checked){
    const count=new Set([...selected.keys(),...units.map(unit=>unit.id)]).size;
    if(checked&&count>100)pickStatus.textContent='每次最多选择 100 件，请减少当前选择。';
    else for(const unit of units){
      if(checked)selected.set(unit.id,unit);
      else selected.delete(unit.id);
    }
    updateSelection();
  }
  pickList.onchange=e=>{
    const unit=pickRows.find(value=>value.id===Number(e.target.dataset.printUnit));
    if(unit)setSelected([unit],e.target.checked);
  };
  pickList.onclick=e=>{
    const unit=pickRows.find(value=>value.id===Number(e.target.closest('[data-print-one]')?.dataset.printOne));
    if(unit)open([unit]);
  };
  campus.onchange=()=>{pickPage=1;loadUnits();};
  pickAll.onclick=()=>setSelected(pickRows,true);
  pickClear.onclick=()=>{selected.clear();updateSelection();};
  pickNext.onclick=()=>{if(selected.size)open([...selected.values()]);};
  $('asset-label-pick-close').onclick=()=>pick.close();
  async function pickUnits(item,campusId){
    pickItem=item;pickPage=1;pickSize=20;selected.clear();
    $('asset-label-pick-title').textContent='打印单件标签 · '+item.name;
    campus.innerHTML=core.options(core.catalog.campuses,campusId,'全部校区');
    core.showDialog(pick);
    await loadUnits();
  }
  window.AssetLabels={open,pickUnits};
})();
