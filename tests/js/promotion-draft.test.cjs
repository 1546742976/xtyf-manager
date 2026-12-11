const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync(require.resolve('../../static/promotion-draft.js'), 'utf8');
test('promotion draft survives fresh forms, isolates identities and expires', () => {
  const store = new Map();
  const sessionStorage = {getItem:k=>store.get(k), setItem:(k,v)=>store.set(k,v), removeItem:k=>store.delete(k)};
  let now = 1;
  function page(operator, file, promotionMode='candidate') {
    const handlers = {};
    const group = {value:'7', checked:false};
    const elements = Object.fromEntries(['name','username','method','evidence'].map(k=>[k,{value:''}]));
    const form = {elements, reset(){for (const f of Object.values(elements)) f.value=''; group.checked=false;},
      querySelectorAll:()=>[group], addEventListener:(k,v)=>handlers[k]=v};
    const panel = {dataset:{operator,file,promotionMode},querySelector:s=>s==='[data-promotion-input]' ?
      (promotionMode==='candidate' ? form : null) : {addEventListener:(_,v)=>handlers.discard=v}};
    vm.runInNewContext(code,{document:{querySelector:()=>panel}, window:{addEventListener(){}},sessionStorage,Date:{now:()=>now}});
    return {elements,group,handlers};
  }
  const first = page('1','2');
  for (const [key,field] of Object.entries(first.elements)) field.value=key+'测试';
  first.group.checked=true;
  first.handlers.submit();
  page('1','2','preview');
  assert.deepEqual(page('1','2').elements, first.elements);
  assert.equal(page('1','2').group.checked,true);
  assert.equal(page('9','2').elements.name.value,'');
  assert.equal(page('1','9').elements.name.value,'');
  page('1','2').handlers.discard();
  assert.equal(store.size,0);
  first.handlers.change();
  page('1','2','success');
  assert.equal(store.size,0);
  first.handlers.input();
  now+=600001;
  assert.equal(page('1','2').elements.evidence.value,'');
});
