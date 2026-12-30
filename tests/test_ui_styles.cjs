const fs=require('node:fs');
const assert=require('node:assert/strict');
const css=fs.readFileSync('web/ux.css','utf8');
const app=fs.readFileSync('web/app.js','utf8');
const html=fs.readFileSync('web/index.html','utf8');

function luminance(hex){
  const [r,g,b]=hex.replace('#','').match(/../g).map(v=>parseInt(v,16)/255).map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4);
  return r*0.2126+g*0.7152+b*0.0722;
}
function contrast(a,b='#ffffff'){
  const values=[luminance(a),luminance(b)].sort((a,b)=>b-a);
  return (values[0]+0.05)/(values[1]+0.05);
}
const token=name=>css.match(new RegExp('--'+name+':(#[0-9a-f]{6})'))?.[1];
assert.ok(contrast(token('focus'))>=3,'keyboard focus meets non-text contrast');
assert.match(css, /@media\s*\(\s*prefers-contrast\s*:\s*more\s*\)[^{]*\{[^}]*--control-border\s*:/);
assert.ok(contrast(token('strong-border'))>=3,'enhanced contrast keeps form boundaries visible against white');
assert.ok(contrast(token('focus'),'#f4f6f9')>=3,'focus is visible against the workbench canvas');
assert.ok(contrast(token('text-secondary'))>=4.5,'secondary body text remains readable');
const chartPalette=app.match(/const colors=\[([^\]]+)\]/)[1].match(/#[0-9a-f]{6}/g);
assert.ok(chartPalette.length > 0);
chartPalette.forEach(color=>assert.ok(contrast(color)>=3,`chart stroke ${color} meets non-text contrast on white`));
assert.match(css, /:focus-visible[^{]*\{[^}]*outline\s*:\s*[^;}]*var\(--focus\)/);
assert.match(css, /\.search:focus-within[^{]*\{[^}]*outline\s*:\s*[^;}]*var\(--focus\)/);
assert.match(css, /body\.sidebar-open\s*\{[^}]*overflow\s*:\s*hidden/, 'prevent background scroll while the drawer is open');

const sidebar=html.match(/<header\b[^>]*\bid="workspaceSidebar"[^>]*>([\s\S]*?)<\/header>/)?.[1];
assert.ok(sidebar,'navigation and data operations have one semantic header');
for(const id of ['nav','search','syncStatus','importButton','syncButton','tableCount','basketCount']){
  assert.match(sidebar,new RegExp('\\bid="'+id+'"'),`${id} remains inside the top navigation`);
  assert.equal((html.match(new RegExp('\\bid="'+id+'"','g'))||[]).length,1,`${id} has one entry point`);
}
for (const page of ['home','explore','compare','saved']) {
  assert.ok(sidebar.includes('data-page="'+page+'"'), page+' remains available');
}
const button = id => html.match(new RegExp('<button\\b[^>]*\\bid="'+id+'"[^>]*>'))?.[0] || '';
assert.match(button('menuToggle'), /aria-controls="workspaceSidebar"/);
assert.match(button('menuToggle'), /aria-expanded="false"/);
assert.match(button('sidebarClose'), /aria-label="[^"]+"/);
assert.match(button('sidebarBackdrop'), /\bhidden\b/);
assert.ok(contrast(token('primary-hover'))>=4.5,'primary button hover preserves white text contrast');
assert.equal((css.match(/{/g)||[]).length,(css.match(/}/g)||[]).length,'all CSS blocks close');
console.log('UI: contrast, keyboard focus, navigation and drawer controls passed');
