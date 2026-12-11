const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const script = fs.readFileSync(require.resolve('../../static/ios-install.js'),'utf8');
for (const [name,userAgent,platform,maxTouchPoints,standalone,native,hidden] of [
  ['iPhone','iPhone','iPhone',5,false,false,false],
  ['mobile iPad','iPad','iPad',5,false,false,false],
  ['desktop iPad','Macintosh','MacIntel',5,false,false,false],
  ['desktop Mac','Macintosh','MacIntel',0,false,false,true],
  ['home screen','Macintosh','MacIntel',5,true,false,true],
  ['native shell','iPad','iPad',5,false,true,true],
]) test(name, () => {
  const element = {};
  vm.runInNewContext(script,{document:{querySelectorAll:()=>[element]},
    navigator:{userAgent,platform,maxTouchPoints,standalone},matchMedia:()=>({matches:false}),
    window:{XTYF:native ? {invoke(){}} : undefined}});
  assert.equal(element.hidden,hidden);
});
