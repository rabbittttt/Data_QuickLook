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
assert.equal(token('control-border'),'#d8dee8');
assert.equal(token('control-border-hover'),'#b7c4d8');
assert.match(css,/@media\(prefers-contrast:more\)\s*\{\s*:root\{[^}]*--control-border:var\(--strong-border\)[^}]*--control-border-hover:var\(--focus\)/);
assert.ok(contrast(token('strong-border'))>=3,'enhanced contrast keeps form boundaries visible against white');
assert.ok(contrast(token('focus'),'#f4f6f9')>=3,'focus is visible against the workbench canvas');
assert.ok(contrast(token('text-secondary'))>=4.5,'secondary body text remains readable');
const chartPalette=app.match(/const colors=\[([^\]]+)\]/)[1].match(/#[0-9a-f]{6}/g);
assert.equal(chartPalette.length,6,'the established six-color chart identity remains intact');
chartPalette.forEach(color=>assert.ok(contrast(color)>=3,`chart stroke ${color} meets non-text contrast on white`));
assert.match(css,/button:focus-visible,a:focus-visible,summary:focus-visible,input:focus,select:focus\{[^}]*outline:2px solid var\(--focus\);outline-offset:2px/);
assert.match(css,/\.studio-builder>summary:focus-visible[^}]*outline:3px solid var\(--focus\)/);
assert.match(css,/\.tab-heading\{[^}]*position:absolute[^}]*clip-path:inset\(50%\)/,'tab headings are visually hidden and occupy no layout space');
assert.match(css,/\.series-toolbar\{[^}]*flex-wrap:wrap/,'new-series action has a wrapping toolbar outside the manager');
assert.match(css,/\.applied-series-manager \.series-ribbon\{[^}]*overflow-y:auto/,'applied series have an explicit local scroll region');
assert.match(css,/\.series-ribbon \.series-remove\{position:static/,'delete action no longer overlays the edit target');
assert.match(css,/\.series-ribbon \.series-edit\{[^}]*overflow-wrap:anywhere/,'long source labels wrap rather than escape their chips');
assert.match(css,/\.tablewrap\{[^}]*max-width:100%/,'table overflow stays inside its container');
assert.match(css,/\.studio-builder>summary[^}]*justify-content:flex-start/,'disclosure indicator and label stay grouped');

const mobile=css.slice(css.indexOf('@media(max-width:760px)'));
assert.match(css,/\.workspace-header\{[^}]*display:grid[^}]*grid-template-areas:"brand search actions" "nav nav nav"/,'desktop navigation occupies a top toolbar');
assert.match(css,/#nav \{[^}]*flex-wrap: nowrap[^}]*overflow-x: auto[^}]*scrollbar-width: none/,'tabs stay on one scrollable row');
assert.match(css,/\.app\{margin-left:0\}/,'content has no child sidebar inset');
assert.match(css,/main\{max-width:none\}/,'the plotting area uses the available width');
assert.match(mobile,/\.workspace-header\{[^}]*visibility:hidden[^}]*transform:translateY\(-100%\)/,'the closed mobile panel is hidden above the viewport');
assert.match(mobile,/body\.sidebar-open \.workspace-header\{visibility:visible;transform:translateY\(0\)/,'opening the menu exposes the top panel');
assert.match(mobile,/body\.sidebar-open\{overflow:hidden\}/,'the modal drawer prevents background scrolling while it is open');
assert.match(mobile,/\.sidebar-toggle\{[^}]*min-height:44px/,'the mobile menu opener remains touch-sized');
assert.match(mobile,/\.sidebar-close\{[^}]*width:44px;min-height:44px/,'the mobile close action remains touch-sized');
assert.match(css,/\.sidebar-backdrop\[hidden\]\{display:none\}/,'closing the drawer removes its backdrop from hit testing');
assert.match(css,/#nav button\{[^}]*min-height:56px/,'compact tabs keep their own navigation height');
assert.doesNotMatch(mobile,/(?:^|,)\s*#nav button\s*(?:,[^{]+)?\{[^}]*min-height:\s*44px/m,'44px drawer sizing must not override the compact tab strip');
assert.match(mobile,/\.workspace-header #nav button\{[^}]*min-height:44px/,'drawer links retain touch-sized targets');
assert.match(mobile,/\.workspace-header \.top-actions button\{min-height:44px/,'drawer data actions retain touch-sized targets');
assert.match(mobile,/main\{padding:var\(--dashboard-gap\) var\(--content-gutter\) calc\(24px \+ env\(safe-area-inset-bottom\)\)/,'mobile content keeps its bottom safe area');
assert.match(mobile,/padding:12px max\(12px,env\(safe-area-inset-right\)\) calc\(16px \+ env\(safe-area-inset-bottom\)\) max\(12px,env\(safe-area-inset-left\)\)/,'drawer controls respect device safe areas');

const sidebar=html.match(/<header\b[^>]*\bid="workspaceSidebar"[^>]*>([\s\S]*?)<\/header>/)?.[1];
assert.ok(sidebar,'navigation and data operations have one semantic header');
for(const id of ['nav','search','syncStatus','importButton','syncButton','tableCount','basketCount']){
  assert.match(sidebar,new RegExp('\\bid="'+id+'"'),`${id} remains inside the top navigation`);
  assert.equal((html.match(new RegExp('\\bid="'+id+'"','g'))||[]).length,1,`${id} has one entry point`);
}
assert.equal((sidebar.match(/\bdata-page="/g)||[]).length,4,'all four destinations remain available');
assert.match(html,/<button\b[^>]*id="menuToggle"[^>]*aria-controls="workspaceSidebar"[^>]*aria-expanded="false"/,'the mobile opener exposes its controlled region and collapsed state');
assert.match(sidebar,/<button\b[^>]*id="sidebarClose"[^>]*aria-label="关闭菜单"/,'the drawer has an explicitly named close action');
assert.match(html,/<button\b[^>]*id="sidebarBackdrop"[^>]*hidden/,'the mobile backdrop starts inactive');
assert.doesNotMatch(html,/<header\b[^>]*class="[^"]*\btopbar\b/,'the old top action bar does not duplicate sidebar controls');
assert.match(mobile,/\.series-ribbon \.series-remove\{width:44px;height:44px;min-height:44px/,'mobile delete target is fully touch-sized');
assert.match(mobile,/\.series-choices label,\.mapping-picker \.series-choices label\{min-height:44px/);
assert.match(mobile,/input:not\(\[type=checkbox\]\):not\(\[type=radio\]\),select[^}]*font-size:16px/,'mobile fields avoid small text and focus zoom');
const sidebarSearch=css.match(/\.workspace-header \.search\{([^}]+)\}/)?.[1];
const sidebarSearchFocus=css.match(/\.workspace-header \.search:focus-within\{([^}]+)\}/)?.[1];
assert.match(sidebarSearch,/border:1px solid var\(--control-border\);border-radius:var\(--control-radius\);background:var\(--card\)/);
assert.match(sidebarSearchFocus,/outline:2px solid var\(--focus\)/,'the wrapper draws the keyboard focus for the search input');
assert.match(css,/--control-height:36px/);
assert.match(css,/--control-radius:12px/);
assert.match(mobile,/--control-height:44px/);
assert.match(css,/button\.primary\{[^}]*min-height:var\(--control-height\)[^}]*border-radius:var\(--control-radius\)[^}]*font-weight:600/);
assert.match(css,/\.filter-row\) :is\(select,input[^}]*min-height:var\(--control-height\)[^}]*border-radius:var\(--control-radius\)[^}]*font-weight:400/);
assert.ok(contrast(token('primary-hover'))>=4.5,'primary button hover preserves white text contrast');
assert.match(mobile,/\.series-toolbar>div\{[^}]*justify-content:flex-end/,'mobile chart actions remain together on one row when room permits');
assert.match(mobile,/\.series-toolbar>\.series-ribbon-label\{width:auto;flex:0 1 auto/,'applied-series count no longer forces a whole toolbar row');
assert.match(mobile,/#studioNew\{order:-1\}/,'new-series action remains first even when undo is available');
assert.match(mobile,/\.charttools\{display:grid;grid-template-columns:repeat\(6,minmax\(0,1fr\)\)/,'mobile chart tools fit selectors and actions into two rows');
assert.match(mobile,/\.charttools label\{grid-column:span 3/,'each chart selector occupies half the available width');
assert.match(mobile,/\.charttools>button\{grid-column:span 2;min-height:44px[^}]*overflow-wrap:anywhere/,'three actions retain touch targets and wrap without clipping');
assert.match(mobile,/#png\{grid-column:span 2\}/,'export no longer forces an additional mobile toolbar row');
assert.match(css,/\.builder-loading\{display:flex;align-items:center;gap:8px[^}]*background:#f5f7ff/,'loading feedback aligns text and spinner on a quiet surface');
assert.match(css,/\.builder-loading \.ui-busy-indicator\{flex-shrink:0\}/,'loading spinner retains its dimensions beside wrapped text');
assert.match(mobile,/\.workspace-header #nav\{display:grid;grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/,'mobile drawer navigation uses a 2-column grid without being overridden');
assert.match(mobile,/#compactNav #nav\{[^}]*padding:0 12px/,'compact mobile tab bar trims wide desktop side padding');
assert.match(css,/@media\(min-width:1180px\)\{[^}]*\.studio-layout:has\(\.studio-builder\[open\],\.applied-series-manager\[open\]\)/,'wide viewports split studio settings beside the chart canvas');
assert.equal(fs.existsSync('web/responsive.css'),false,'obsolete responsive.css has been removed');
assert.doesNotMatch(fs.readFileSync('web/style.css','utf8'),/\.rail\{|\.topbar\{/,'obsolete sidebar and topbar rules are removed from style.css');
assert.equal((css.match(/{/g)||[]).length,(css.match(/}/g)||[]).length,'all CSS blocks close');
assert.doesNotMatch(css,/overflow-x\s*:\s*hidden/,'responsive layout does not conceal horizontal overflow globally');

// The visual layer does not silently change chart data or limit series counts.
assert.match(app,/CSV 包含全部系列/);
console.log('UI styles: contrast, focus, top navigation, unique data actions, long labels, local overflow and mobile panel checks passed');
