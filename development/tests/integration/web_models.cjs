// Unified Models: exact tiers, independent filters, accessible multi-sort and routes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.events = {}; this.attrs = {}; this.text = ''; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(n => n.textContent).join(''); }
  append(...nodes) { for (const node of nodes) this.insertBefore(node, null); }
  insertBefore(node, next) { node.remove(); const index = next ? this.children.indexOf(next) : this.children.length; this.children.splice(index, 0, node); node.parentNode = this; }
  remove() { if (this.parentNode) { const list = this.parentNode.children; list.splice(list.indexOf(this), 1); this.parentNode = null; } }
  replaceChildren(...nodes) { for (const node of [...this.children]) node.remove(); this.text = ''; this.append(...nodes); }
  setAttribute(key, value) { this.attrs[key] = value; }
  addEventListener(key, handler) { this.events[key] = handler; }
}
const all = (n, tag) => [...(n.tag === tag ? [n] : []), ...n.children.flatMap(c => all(c, tag))];
const {view, fallback, benchmark, reviewed} = JSON.parse(fs.readFileSync(0, 'utf8'));
const output = new Node('main'), controls = new Node('div');
const state = {pages: {}, section: 'models'};
const context = vm.createContext({document: {createElement: tag => new Node(tag)}, output, controls, AbortController,
  state, result: {view, observed_at_ms: 1, source: {status: 'acquired'}}, URLSearchParams});
const helpText = require('../fixtures/web_help_vm.cjs')(vm, context);
vm.runInContext(fs.readFileSync('src/web/assets/render.js', 'utf8'), context);
vm.runInContext(fs.readFileSync('src/web/assets/benchmark.js', 'utf8'), context);
vm.runInContext(fs.readFileSync('src/web/assets/reports.js', 'utf8'), context);
const draw = () => vm.runInContext('ReportView.render(output, result, state)', context);
const rows = () => all(output, 'tbody')[0].children;
const names = () => rows().map(row => row.children[1].textContent);
const button = name => all(output, 'button').find(n => n.textContent.startsWith(name));
const click = (name, event = {}) => button(name).events.click(event);
const check = (index, value) => { const input = all(output, 'input')[index]; input.checked = value; input.events.change(); };
draw();
if (reviewed) {
  const ids = () => rows().map(r => r.children[0].textContent + '/' + r.children[1].textContent).sort();
  const always = ['Google/Gemini 4 Carbon', 'Google/Gemini 4 Neon', 'Microsoft/MAI Code 2 Flash',
    'Other/Gemini 4 Argon', 'OpenAI/GPT-5.2'];
  assert.deepEqual(ids(), [...always, 'Google/Gemini 3.8 Flash'].sort());
  check(0, true);
  assert.deepEqual(ids(), [...always, 'Google/Gemini 4 Hydrogen'].sort());
  check(1, false);
  assert.deepEqual(ids(), [...always, 'Google/Gemini 3.8 Flash', 'Google/Gemini 4 Hydrogen',
    'Google/Gemini 4 Argon', 'Microsoft/MAI-Code-1.1-Flash', 'OpenAI/GPT-5.1'].sort());

  const bv = state.benchmark;
  bv.data = benchmark; bv.draw();
  const runs = () => bv.body.children.map(r => r.children.slice(1).map(c => c.textContent).join(' / '));
  const toggle = (input, checked) => { input.checked = checked; input.events.change(); };
  const control = key => all(bv.root, 'input').find(n => n.attrs['data-benchmark-control'] === key);
  const flash = 'Gemini 3.8 Flash / high / 1.0x / 61.0%';
  const hydrogen = 'Gemini 4 Hydrogen / max / 2.0x / 61.0%';
  const argon = 'Gemini 4 Argon / high / 3.0x / 61.0%';
  assert.deepEqual(runs(), [flash, argon]);
  toggle(control('all'), true);
  assert.deepEqual(runs(), [argon, hydrogen]);
  toggle(control('latest'), false);
  assert.deepEqual(runs(), [flash, argon, hydrogen, 'GPT-5.1 / high / 4.0x / 61.0%']);
  toggle(control('latest'), true);
  toggle(bv.effortInputs.find(([key]) => key === 'max')[1], false);
  assert.deepEqual(runs(), [flash, argon]);
  return;
}
const modelRoot=output.children[0],priceRows=[...rows()],benchmarkRoot=state.benchmark.root;
view.pricing_retrieved_at_ms += 1000;draw();
assert.equal(output.children[0],modelRoot,'new observation retains Models root');
assert.equal(state.benchmark.root.parentNode,modelRoot,'benchmark never leaves its owner');
assert.equal(state.benchmark.root,benchmarkRoot);
assert.deepEqual(rows(),priceRows,'same price records retain physical rows');
assert.equal(all(output, 'th').length, 9);
assert.equal(all(output, 'input').length, 4);
assert.equal(all(output, 'button').length, 11);
const headings = all(output, 'h2');
assert.equal(headings[0].textContent, 'GitHub Reference Pricing(GitHub Copilot · View source)');
assert.equal(headings[1].children[0].textContent, 'Coding Benchmark – Cost per Task');
assert.equal(all(headings[1], 'a')[0].hidden, true, 'no edition claimed before first acquisition');
assert.equal(all(headings[1], 'a')[0].href, undefined);
assert.equal(headings[2].textContent, 'More Coding Benchmarks');
assert.equal(headings[0].className, 'model-section-heading');
assert.equal(headings[1].className, headings[0].className);
for (const heading of headings.slice(0, 2)) {
  const source = heading.children[1], link = all(source, 'a')[0];
  assert.equal(source.className, 'model-source');
  assert.equal(link.target, '_blank'); assert.equal(link.rel, 'noopener noreferrer');
}
const more = all(output,'div').find(n=>n.className==='more-benchmarks'), external = all(more, 'a');
assert.equal(more.className, 'more-benchmarks');
assert.deepEqual(more.children.map(n => n.tag), ['h2', 'ul']);
assert.deepEqual(more.children[1].children.map(n => n.tag), ['li', 'li']);
assert.equal(external.length, 2);
assert.equal(external[0].href, 'https://artificialanalysis.ai/agents/coding-agents/');
assert.equal(external[0].target, '_blank'); assert.equal(external[0].rel, 'noopener noreferrer');
assert.match(external[0].textContent, /Artificial Analysis.*Coding Agent Index/);
assert.equal(external[0].textContent, 'Artificial Analysis — Coding Agent Index');
assert.equal(external[1].textContent, 'Slopalytics — Cost per task / Cost vs intelligence');
assert.equal(external[1].href, 'https://slopalytics.com/');
assert.equal(external[1].target, '_blank'); assert.equal(external[1].rel, 'noopener noreferrer');
assert.ok(!output.textContent.includes('✦ New Models:'));
assert.equal(button('Refresh price list').attrs['data-model-control'], 'refresh');
assert.equal(all(output, 'div').filter(n => n.className === 'model-price-controls').length, 2);
for (const toolbar of all(output, 'div').filter(n => n.className === 'model-price-controls')) {
  assert.deepEqual(toolbar.children.map(n => n.tag), ['button', 'span', 'span']);
  assert.ok(toolbar.children[1].textContent.startsWith('Last fetched:'));
  assert.equal(toolbar.children[2].attrs.role, 'status');
}
assert.ok(!all(output, 'div').some(n => n.className === 'model-prices'), 'toolbar must not inherit price-cell typography');
assert.equal(button('Refresh price list').attrs['aria-pressed'], undefined);
assert.ok(output.textContent.includes('Last fetched:'));
assert.ok(!output.textContent.includes('More information'));
assert.equal(all(output, 'details').length, 1);
const explanations = all(output, 'th').slice(0, 4).map(th => helpText(th.children[0]));
assert.equal(new Set(explanations).size, 4);
assert.equal(explanations[0], 'The model’s developer/manufacturer.');
assert.equal(explanations[1], 'The model identity in the published catalog.');
assert.equal(explanations[3], 'The published/verified model release date.');
assert.equal(explanations[2], 'Reference-price ratio to the cheapest comparable model (1.0x); not task performance.\n\nToken Mix is the percentage split of Input, Cached input, Cache write and Output tokens. This comparison uses a fixed statistical average: Input 3%, Cached input 95%, Cache write 1%, Output 1%.');
assert.equal(explanations[2].split('\n\n').length, 2);
assert.ok(rows().every(r => helpText(r.children[2].children[0]).startsWith('GitHub Copilot · USD / 1M tokens')));
assert.equal(all(output, 'a')[0].href, 'https://docs.github.com/en/copilot/reference/copilot-billing/models-and-pricing');
let refreshes = 0; state.refreshPrices = () => refreshes++;
state.priceControls(true); click('Refresh price list'); assert.equal(refreshes, 1);
state.loading = state.priceRefreshing = true; state.priceControls(true);
assert.equal(button('Refresh price list').disabled, true);
assert.ok(output.textContent.includes('Refreshing…'));
state.loading = state.priceRefreshing = false; state.priceControls(false);
assert.equal(button('Refresh price list').disabled, true);
assert.ok(!Object.hasOwn(state.models, 'additive'));
assert.ok(!output.textContent.includes('Add sort keys'));
assert.equal(all(output, 'input')[0].checked, false);
assert.equal(all(output, 'input')[1].checked, true);
assert.equal(button('Relative Price List Cost').textContent, 'Relative Price List Cost ↓');
assert.ok(!names().includes('GPT-5.1'));
assert.ok(!output.textContent.includes('Accounts Overview'));
assert.ok(!output.textContent.includes('GitHub USD/M'));
check(1, false);
const old = rows().find(row => row.children[1].textContent === 'GPT-5.1');
assert.ok(!old.className.includes('superseded'));
assert.equal(old.children[2].textContent, fallback ? 'N/A → N/A (>200K) → N/A (≥1M) *' : '8.0x → 16.0x (>200K) → 32.0x (≥1M) *');
assert.ok(!output.textContent.includes('*1 Fixture promotional terms'));
const priceHelp = helpText(old.children[2].children[0]);
assert.ok(priceHelp.includes('\n\nPrice Promotion\n50% of original price (50% off)\nTemporary GitHub Copilot promotional pricing\n50% off standard GitHub Copilot rates\nPromotion ends: 2026-11-10\nStandard prices resume: 2026-11-11'));
assert.ok(priceHelp.includes('Input context >200K tokens:\nInput: $16\nCached input: $16\nCache write: $16\nOutput: $16'));
assert.ok(!priceHelp.includes('Token Mix'));
assert.equal(old.children[2].children[0].attrs.title, undefined);
assert.ok(!output.textContent.includes('8.040000'));
assert.ok(explanations[2].length < 400, 'technical derivation must not fill the header tooltip');
const originalModels = view.model_comparison;
view.model_comparison = view.model_comparison.map(r => r.model === 'GPT-5.1' ? {...r,
   price_help:'GitHub Copilot · USD / 1M tokens\nInput: $0.0000000001\nCached input: N/A\nCache write: N/A\nOutput: $7',
  promotion:{...r.promotion,description:'Updated exact-source promotion'}} : r);
draw();
const revisedHelp=helpText(rows().find(r=>r.children[1].textContent==='GPT-5.1').children[2].children[0]);
assert.ok(revisedHelp.includes('Input: $0.0000000001') && revisedHelp.includes('Updated exact-source promotion'));
assert.ok(!revisedHelp.includes('50% off standard'));
assert.ok(!revisedHelp.includes('Token Mix'));
view.model_comparison=originalModels;draw();

// Four filter states use table-local conservative flags exported by Python.
const base = view.model_comparison[0];
const sampleSize = view.model_comparison_sample_size;
for (const count of [0, 1, 57]) {
  view.model_comparison_sample_size = count; draw();
  const help = helpText(all(output, 'th')[2].children[0]);
  assert.equal(help, explanations[2], 'sample count does not expand the compact help');
  assert.ok(!help.includes('latest 100 qualifying completed'), 'never invent the maximum sample size');
}
view.model_comparison_sample_size = sampleSize;
const row = (model, selectable, superseded, superseded_selectable, ratios = ['1'], date = '2026-10-01') => ({...base,
  model, publisher: 'OpenAI', selectable, superseded, superseded_selectable, release_date: date,
  relative_cost: ratios[0], relative_levels: ratios.map(relative_cost => ({relative_cost})), display_roles: [], recent: false});
view.model_catalog = {rows: [{...row('GPT-4.8', true, true, false), category: 'Versatile'},
  row('GPT-5', false, true, false), {...row('GPT-5.5', false, false, false), category: 'Powerful'},
  {...row('GPT-5 mini', true, false, false), category: 'Lightweight'},
  row('GPT-6 preview', true, false, false), row('Ambiguous', true, false, false), row('Unknown', true, false, false, [null])],
  promotion_notes: [], recent_notices: []};
const modelName = name => rows().find(row => row.children[1].textContent === name).children[1].children[0];
const assertCategory = (name, label) => {
  const trigger = modelName(name);
  assert.equal(trigger.tabIndex, 0);
  assert.equal(trigger.parentNode.events.focus, undefined, 'only the name is a help trigger');
  assert.equal(helpText(trigger), 'GitHub category: ' + label);
  trigger.events.blur();
};
state.models = undefined; draw();
assert.deepEqual(names(), ['GPT-4.8', 'GPT-5 mini', 'GPT-6 preview', 'Ambiguous', 'Unknown']);
assertCategory('GPT-4.8', 'Versatile');
assertCategory('GPT-5 mini', 'Lightweight');
assert.equal(modelName('Unknown').tabIndex, undefined);
assert.equal(modelName('Unknown').events.focus, undefined);
check(0, true);
assert.deepEqual(names(), ['GPT-5.5', 'GPT-5 mini', 'GPT-6 preview', 'Ambiguous', 'Unknown']);
assertCategory('GPT-5.5', 'Powerful');
assertCategory('GPT-5 mini', 'Lightweight');
check(1, false); assert.equal(rows().length, 7);
assertCategory('GPT-4.8', 'Versatile');
check(0, false); assert.equal(rows().length, 5);
assert.ok(names().includes('GPT-4.8'));
assert.ok(rows().every(row => !row.className?.includes('superseded')));
const mini = modelName('GPT-5 mini');
click('Model');
assert.equal(modelName('GPT-5 mini'), mini, 'sorting retains the model’s physical trigger');
assertCategory('GPT-5 mini', 'Lightweight');
const retainedRoot = state.modelView.root, olderName = modelName('GPT-4.8');
view.model_catalog.rows = view.model_catalog.rows.map(r => r.model === 'GPT-5 mini' ? {...r, category: 'Powerful'} : r);
draw();
assert.equal(state.modelView.root, retainedRoot);
assert.equal(modelName('GPT-5 mini'), mini, 'category text can update without replacing the focused trigger');
assert.equal(modelName('GPT-4.8'), olderName, 'category changes do not replace adjacent nodes');
assertCategory('GPT-5 mini', 'Powerful');
view.model_catalog.rows = view.model_catalog.rows.map(r => r.model === 'GPT-5 mini' ? {...r, category: null} : r);
draw();
assert.equal(modelName('GPT-5 mini').events.focus, undefined, 'removed category does not leave a stale trigger');

// Exact decimals, later tiers BEFORE secondary keys, no threshold ranking, missing last.
view.model_catalog.rows = [row('Z lower tier', true, false, false, ['8.00000000000000000001', '16']),
  row('A higher tier', true, false, false, ['8.00000000000000000001', '32']),
  row('Higher base', true, false, false, ['8.00000000000000000002', '1']),
  row('No tier', true, false, false, ['8.00000000000000000001']), row('Unknown', true, false, false, [null])];
state.models = undefined; draw();
click('Model', {shiftKey: true});
assert.deepEqual(names(), ['Higher base', 'A higher tier', 'Z lower tier', 'No tier', 'Unknown']);
assert.equal(button('Relative Price List Cost').textContent, 'Relative Price List Cost ↓ 1');
assert.equal(button('Model').textContent, 'Model ↑ 2');
assert.equal(all(output, 'th')[2].attrs['aria-sort'], 'descending');
assert.equal(all(output, 'th')[1].attrs['aria-sort'], 'none');
click('Relative Price List Cost', {shiftKey: true});
assert.deepEqual(names(), ['Z lower tier', 'A higher tier', 'No tier', 'Higher base', 'Unknown']);
check(0, true); assert.equal(button('Relative Price List Cost').textContent, 'Relative Price List Cost ↑ 1');
click('Model'); assert.equal(button('Relative Price List Cost').textContent, 'Relative Price List Cost');
click('Publisher', {shiftKey: true});
assert.equal(button('Publisher').textContent, 'Publisher ↑ 2');
let prevented = false;
button('Release date').events.keydown({key: 'Enter', shiftKey: true, preventDefault() { prevented = true; }});
assert.ok(prevented); assert.equal(button('Release date').textContent, 'Release date ↑ 3');
button('Release date').events.keydown({key: ' ', shiftKey: true, preventDefault() {}});
assert.equal(button('Release date').textContent, 'Release date ↓ 3');
click('Publisher');
assert.equal(button('Publisher').textContent, 'Publisher ↓');
assert.equal(button('Model').textContent, 'Model');
assert.equal(all(output, 'th')[0].attrs['aria-sort'], 'descending');

// Valid dates are chronological, invalid rollover and missing stay last both ways.
view.model_catalog.rows = [row('Old', true, false, false, ['1'], '2025-12-31'),
  row('New', true, false, false, ['1'], '2026-01-01'), row('Invalid', true, false, false, ['1'], '2026-02-30'),
  row('Missing', true, false, false, ['1'], null)];
state.models = undefined; draw(); click('Release date');
assert.deepEqual(names(), ['Old', 'New', 'Invalid', 'Missing']);
click('Release date'); assert.deepEqual(names(), ['New', 'Old', 'Invalid', 'Missing']);
for (const count of [0, 1, 51, 123]) {
  view.model_catalog.rows = Array.from({length: count}, (_, i) => row('Model ' + i, true, false, false));
  draw(); assert.equal(rows().length, count); assert.ok(!button('Next'));
}
view.model_availability_unverified = true; draw();
assert.ok(!output.textContent.includes('Model availability unverified'));
view.model_availability_unverified = false; view.model_availability_empty = true; draw();
assert.ok(output.textContent.includes('No available OpenCode models match'));
for (const hash of ['', '#/overview', '#/models/all', '#/models']) {
  context.hash = hash;
  assert.equal(vm.runInContext('ReportRoutes.resolve(hash).section', context), 'models');
  assert.equal(vm.runInContext('ReportRoutes.resolve(hash).request.kind', context), 'normal');
}
vm.runInContext('ReportRoutes.controls(controls, {section: "models"})', context);
assert.equal(controls.children.length, 0);

// The benchmark retains five sortable headers, row-specific help and independent choices.
state.benchmark.data = benchmark; state.benchmark.draw();
const benchmarkRows = () => state.benchmark.body.children;
const stableBenchmarkRows=[...benchmarkRows()];
state.benchmark.data={...benchmark,refreshing:true,fetched_text:'new factual observation'};state.benchmark.draw();
assert.deepEqual(benchmarkRows(),stableBenchmarkRows,'status/date-only draw retains benchmark rows');
state.benchmark.data=benchmark;state.benchmark.draw();
assert.deepEqual([...state.benchmark.headers].map(([th]) => th.textContent),
  ['Publisher', 'Model', 'Effort', 'Relative Task Cost', 'Solved ↓']);
assert.equal(state.benchmark.headers[4][0].attrs['aria-sort'], 'descending');
assert.deepEqual(benchmarkRows().map(r => r.children[3].textContent), ['2.0x', '3.0x', '1.0x', '4.0x'], 'equal solved scores use stable client/effort identity ties');
assert.equal(benchmarkRows().length, 4);
assert.ok(benchmarkRows().every(r => r.children[0].textContent === 'Anthropic' && r.children[1].textContent === 'Claude Opus 5.5'));
assert.ok(helpText(benchmarkRows()[0].children[1].children[0]).startsWith('Coding Client: Claude Code'));
assert.equal(helpText(benchmarkRows()[0].children[1].children[0]).split('\n').length, 2);
assert.match(helpText(benchmarkRows()[0].children[1].children[0]), /^Coding Client: [^\n]+\nSource date: [^\n]+$/);
assert.equal(helpText(state.benchmark.headers[0][1]), 'The matched GitHub catalog’s model developer/manufacturer.');
assert.equal(helpText(state.benchmark.headers[1][1]), 'The matched GitHub model. The name reveals this configuration’s coding client.');
assert.equal(helpText(state.benchmark.headers[2][1]), 'The tested reasoning effort.');
assert.ok(helpText(benchmarkRows()[0].children[3].children[0]).includes('USD/Task: $2 per attempted task'));
assert.ok(benchmarkRows().every(r => !r.className?.includes('promotion')));
const referenceOrder = names(), referenceSort = JSON.stringify(state.models);
state.benchmark.data = {...benchmark, rows: benchmark.rows.map((r, i) => ({...r, solved: [9,100,null,80,0][i]}))};
state.benchmark.draw();
assert.deepEqual(benchmarkRows().map(r=>r.children[3].textContent), ['2.0x','4.0x','1.0x','3.0x'], 'raw numeric scores sort 100 > 80 > 9, unknown last');
state.benchmark.data = benchmark;
state.benchmark.headers[0][1].events.click();
assert.deepEqual(benchmarkRows().map(r => helpText(r.children[1].children[0]).split('\n')[0]),
  ['Coding Client: Claude Code', 'Coding Client: Claude Code', 'Coding Client: Claude Code', 'Coding Client: Other client']);
state.benchmark.headers[4][1].events.click();
assert.deepEqual(names(), referenceOrder);
assert.equal(JSON.stringify(state.models), referenceSort);
const retainedSort = JSON.stringify(state.benchmark.sort); draw();
assert.equal(JSON.stringify(state.benchmark.sort), retainedSort);
assert.ok(state.benchmark.fetched.textContent.includes('Last fetched:'));
state.benchmark.data = {...benchmark, rows: [benchmark.rows[0], benchmark.rows[1]].map((r, i) => ({...r,
  relative_cost: i ? '1.00000000000000000002' : '1.00000000000000000001', relative_text: '1.0x'}))};
state.benchmark.sort = {index:3, direction:-1}; state.benchmark.draw();
assert.equal(benchmarkRows()[0].children[2].textContent, 'high', 'sort uses exact raw values, not identical displayed ratios');

const bv = state.benchmark;
const sourceEfforts = ['zeta', 'None', 'x-high', 'Low', 'MAX', 'extra high', 'High', 'medium', 'Alpha', 'xhigh', 'constructor'];
bv.data = {...benchmark, efforts: sourceEfforts}; bv.draw();
assert.deepEqual([...bv.effortInputs].map(([key]) => key),
  ['MAX', 'extra high', 'x-high', 'xhigh', 'High', 'medium', 'Low', 'None', 'Alpha', 'constructor', 'zeta']);
assert.deepEqual(sourceEfforts, ['zeta', 'None', 'x-high', 'Low', 'MAX', 'extra high', 'High', 'medium', 'Alpha', 'xhigh', 'constructor'], 'source order is not mutated');
assert.ok(!all(bv.options, 'label').some(n => n.textContent === 'Not specified'), 'no invented missing-effort option');
bv.data = {...benchmark, efforts: ['zeta', '', 'Not specified', 'None', 'Max', 'Max']}; bv.draw();
assert.deepEqual([...bv.effortInputs].map(([key]) => key), ['Max', '', 'None', 'Not specified', 'zeta'], 'deduplicate exact keys only');
bv.data = {...benchmark, efforts: ['', 'high', 'medium', 'max', 'unmatched-only'], rows: benchmark.rows.map((r, i) => ({...r,
  effort: i === 3 ? null : r.effort, selectable: i !== 1, superseded: i === 0, superseded_selectable: i === 2}))};
bv.draw();
const bcheck = (key, value) => {const input=all(bv.root,'input').find(n=>n.attrs['data-benchmark-control']===key);input.checked=value;input.events.change();};
for (const [allModels, latest, count] of [[false,true,2],[true,true,3],[true,false,4],[false,false,3]]) {
  bcheck('all',allModels);bcheck('latest',latest);assert.equal(benchmarkRows().length,count);
  assert.equal(bv.effortInputs.length,5,'source options never depend on Copilot visibility');
}
const effort = (key, value) => {const input=bv.effortInputs.find(([k])=>k===key)[1];input.checked=value;input.events.change();};
for (const [key] of bv.effortInputs) effort(key,false);
assert.equal(benchmarkRows().length,0);assert.equal(bv.empty.textContent,'No matching benchmark rows');
effort('high',true);bcheck('all',true);
assert.deepEqual(benchmarkRows().map(r=>r.children[2].textContent),['high']);
bv.data = {...bv.data, efforts: [...bv.data.efforts,'new-source-level']};bv.draw();
assert.equal(bv.effortInputs.find(([k])=>k==='new-source-level')[1].checked,false,'subset excludes new source options');
bv.choice.efforts=null;bv.draw();
assert.ok(bv.effortInputs.every(([,n])=>n.checked),'default All includes new source levels');
bv.choice.efforts=new Set(['']);bv.draw();assert.equal(benchmarkRows()[0].children[2].textContent,'N/A');
assert.ok(all(bv.root,'label').some(n=>n.textContent==='Not specified'));
bv.data = {...bv.data, efforts: ['high', 'max']}; bv.draw();
assert.equal(bv.choice.efforts.size, 0, 'a removed selected source option reconciles to an honest empty subset');
assert.equal(bv.summary.textContent, 'Effort levels · None');

(async()=>{
  const priorRows=[...bv.body.children];
  await bv.load(async()=>({...bv.data,refreshing:true}),true);
  assert.equal(bv.status.textContent,'','automatic refresh has no visible/live-region progress');
  assert.deepEqual([...bv.body.children],priorRows);
  await bv.load(async()=>({...bv.data,refreshing:false}),true);
  let calls=[];bv.controls(true,async(path,value)=>{calls.push([path,value]);return path.endsWith('/refresh')?{status:'refreshing'}:{...benchmark,refreshing:true};});
  await bv.refreshSource();assert.deepEqual(calls.map(([p])=>p),['/api/models/benchmark/refresh','/api/models/benchmark']);
  assert.equal(bv.refresh.disabled,true);await bv.refreshSource();assert.equal(calls.length,2);
  await bv.load(async()=>({...benchmark,refreshing:false,unavailable:true}),true);
  assert.equal(bv.refresh.disabled,false);assert.ok(bv.status.textContent.includes('failed'));
  const retained=bv.data;await bv.load(async()=>{throw Error('offline');},true);assert.equal(bv.data,retained);
  const fresh = vm.runInContext('new BenchmarkView.View()', context);
  const heading = all(fresh.root, 'h2')[0], link = all(heading, 'a')[0];
  const hub = 'https://hub.harborframework.com/orgs/terminal-bench/datasets/terminal-bench';
  // No matched rows in either edition: provenance must not depend on a row-signature change.
  for (const [version, slug] of [['4.0', '4-0-0'], ['4.10', '4-10-0']]) {
    const url = `${hub}?leaderboard=${slug}&tab=leaderboard`;
    await fresh.load(async()=>({...benchmark, rows:[], version, source_url:url}),true);
    assert.equal(link.hidden, false);
    assert.equal(link.href, url);
    assert.equal(heading.textContent, `Coding Benchmark – Cost per Task(Terminal-Bench ${version} · Harbor Hub · View source)`);
    assert.ok(helpText(heading.children[0]).startsWith(`Terminal-Bench ${version} results`));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
