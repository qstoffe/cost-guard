// Watch-only dashboard and shared compact subscriptions, over source-prepared DTOs.
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const pending = require('../fixtures/pending_value.cjs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
class Node {
  constructor(tag) { this.tag=tag;this.children=[];this.text='';this.dataset={};this.attributes={};this.events={};this.style={setProperty(name,value){this[name]=value;}}; }
  set textContent(value) { this.text=String(value);this.children=[]; }
  get textContent() { return this.text+this.children.map(c=>c.textContent).join(''); }
  append(...items) { for(const item of items){item.remove();this.children.push(item);item.parentNode=this;} }
  replaceChildren(...items) { for(const child of this.children)child.parentNode=null;this.children=[];this.text='';this.append(...items); }
  insertBefore(child,before) { child.remove();this.children.splice(before?this.children.indexOf(before):this.children.length,0,child);child.parentNode=this; }
  remove() { if(this.parentNode)this.parentNode.children.splice(this.parentNode.children.indexOf(this),1);this.parentNode=null; }
  contains(node) { return node===this||this.children.some(c=>c.contains(node)); }
  querySelectorAll(tag) { return this.children.flatMap(c=>[...(c.tag===tag?[c]:[]),...c.querySelectorAll(tag)]); }
  setAttribute(name,value) { this.attributes[name]=value; }
  addEventListener(kind,handler) { this.events[kind]=handler; }
  appendTag(tag) { const node=new Node(tag);this.append(node);return node; }
  createTHead() { return this.appendTag('thead'); }
  createTBody() { return this.appendTag('tbody'); }
  insertRow() { return this.appendTag('tr'); }
}
let now=1000;
class Clock extends Date { static now(){return now;} }
const controls=new Node('div'), toggle=new Node('button');controls.append(toggle);
const context=vm.createContext({document:{createElement:tag=>new Node(tag),
  createElementNS:(namespaceURI,tag)=>Object.assign(new Node(tag),{namespaceURI}),
  getElementById:id=>id==='mini-watch-controls'?controls:null},
  window:{addEventListener(){},matchMedia:()=>({addEventListener(){},removeEventListener(){}})},
  input,Date:Clock,parent:new Node('div'),console});
const helpText=require('../fixtures/web_help_vm.cjs')(vm,context);
for(const name of ['render','account-cards','watch'])vm.runInContext(fs.readFileSync(`src/web/assets/${name}.js`,'utf8'),context);
const render=()=>vm.runInContext('ReportView.renderLive(parent,input,state)',context);
vm.runInContext('globalThis.state={connection:"Live connected."}',context);render();
const watch=context.state.watch,card=[...watch.cards.values()][0],row=card.body.children[0];
assert.equal(watch.history,undefined);assert.equal(watch.earlier,undefined);
assert.equal(watch.cards.size,input.view.active_cards.length);
assert.equal(watch.root.children[0],watch.band);
assert.deepEqual(watch.band.children,[watch.daily,watch.accounts,controls]);
assert.equal(controls.children[0],toggle);
assert.equal(watch.root.children.at(-1),watch.active);
assert.equal(watch.accounts.className,'mini-accounts');
assert.equal(row.children[2].textContent,'#37'+input.view.active_cards[0].rows[0].prompt.preview);
assert.equal(row.attributes['aria-label'],'Prompt 37 · Running');
assert.equal(card.title.className,'watch-running-title');
const headers=card.root.querySelectorAll('th');
assert.equal(helpText(headers[1].children[0]),'Time spent on this prompt.');
const definition = require('../fixtures/ccost_definition.cjs');
definition(helpText(headers[5].children[0]), /this prompt.*linked subagent/);
assert.doesNotMatch(helpText(headers[7].children[0]),/N\/A or running|No reliable/);
assert.match(helpText(row.children[5].children[0]),/Session Models:\n• [\s\S]*Sub Agents:\n• /);
assert.doesNotMatch(helpText(row.children[5].children[0]),/Duration: N\/A/);
assert.doesNotMatch(helpText(row.children[5].children[0]),/Incoming Context CCost|Extra CCost|Total CCost/);
assert.match(helpText(row.children[6].children[0]),/fixture\/main-model \(High\): 2 calls/);
assert.match(helpText(row.children[6].children[0]),/fixture\/child-model \(Low\): 2 calls/);
assert.doesNotMatch(helpText(row.children[6].children[0]),/Subagent|Main prompt|Total Calls|prompts|tier/);
assert.deepEqual(watch.daily.children.map(n=>n.textContent),['CCost Today','34','37 prompts']);
definition(helpText(watch.daily.children[0]), /local calendar day/);
for(const node of watch.daily.children.slice(1))assert.equal(node.events.focus,undefined);
// Exact shared compact list, including quota modes, unit changes and edge cases.
vm.runInContext('globalThis.compact=new AccountCards.CompactView();compact.update(input.view)',context);
assert.equal(watch.accounts.textContent,context.compact.root.textContent);
assert.deepEqual(watch.accounts.children.map(line=>line.helpText),context.compact.root.children.map(line=>line.helpText));
const monthly=structuredClone(input.view.accounts.accounts[0]);
const capacitySample=structuredClone(input.view.accounts.accounts[1]);
assert.match(watch.accounts.children[1].textContent,/Weekly · 100% used \(840\)/);
{
  const original=input.view.accounts.accounts;
  const slot=(label,used,cost,reset)=>({
    used_fraction:used/100,display:{mini_reset:reset},
    quota:{label,display:{ccost_used:cost,ccost_remaining:'0',capacity_amount:cost+' credits'},
      quota_display:{
        used:{fraction:used/100,percent:used+'%',mode:'used',exhausted:used===100},
        remaining:{fraction:(100-used)/100,percent:(100-used)+'%',mode:'remaining',exhausted:used===100}
      }}
  });
  const short=slot('5-hour',5,'12','soon'), month=slot('Monthly',50,'30','later'), model=slot('Model',50,'42','tonight');
  const show=(primary,...secondary)=>{
    input.view.accounts.accounts=[{...monthly,primary,secondary,blocking_quota:primary!==short}];
    render();return watch.accounts.children[0];
  };
  const line=show(short,slot('Weekly',99,'79','Friday'),month,model);
  const bars=()=>Array.from(line.children[1].children,b=>Number(b.value));
  assert.match(line.textContent,/ · 5H · 5% used \(12\)/);
  assert.deepEqual(bars(),[.99,.5,.5,.05]);
  const legend=()=>helpText(line.children[0].children[0]);
  const help=legend();
  for(const entry of ['5H · 5% used\nCapacity: 12 credits\nNext reset: soon',
    'Weekly · 99% used\nCapacity: 79 credits\nNext reset: Friday',
    'Monthly · 50% used\nCapacity: 30 credits\nNext reset: later',
    'Model · 50% used\nCapacity: 42 credits\nNext reset: tonight']) assert.ok(help.includes(entry),help);
  assert.equal(show(slot('Weekly',100,'80','Friday'),short,month,model),line);
  assert.match(line.textContent,/Weekly · 100% used \(80\)/);
  assert.equal(line.children[1].children[0].style.color,'var(--error)');
  vm.runInContext('ReportView.setQuotaMode("remaining");ReportView.syncUnits(parent)',context);
  assert.deepEqual(bars(),[.95,.5,.5,0]);
  assert.equal(line.className,'mini-exhausted');
  assert.match(legend(),/Weekly · 0% remaining/);
  vm.runInContext('ReportView.setQuotaMode("used")',context);
  show(short,slot('Weekly',0,'0','next week'));
  assert.deepEqual(bars(),[.05,0]);
  assert.match(line.textContent,/5H · 5% used \(12\)/);
  assert.match(legend(),/Weekly · 0% used/);
  input.view.accounts.accounts=original;render();
}
for(const fixture of input.quota_cases||[]) {
  input.view.accounts.accounts=[{...monthly,primary:fixture.value,secondary:[],
    observation:{...monthly.observation,id:'case-'+fixture.name}}];
  render();
  const line=watch.accounts.children[0],bar=line.children[1];
  const capacity=fixture.value.quota.display.capacity_amount;
  const summary=`Capacity: ${capacity==='?'?'N/A':capacity}\nNext reset: ${fixture.value.display.mini_reset}`;
  const help=helpText(line.children[0].children[0]).split('\n').slice(1).join('\n');
  assert.equal(help.split('\n\n')[0],summary);
  if (!fixture.value.quota.ccost_pace) assert.equal(help,summary);
  assert.equal(bar.hidden,fixture.value.used_fraction==null||fixture.value.quota.unlimited);
  assert.equal(line.children[0].querySelectorAll('button').length,0);
  assert.ok(line.textContent.includes(fixture.value.quota.unlimited?'Unlimited':
    fixture.percent==='—'?'Usage unavailable':fixture.percent+' used'),fixture.name);
  vm.runInContext('ReportView.setQuotaMode("remaining");ReportView.syncUnits(parent)',context);
  const shown=fixture.value.quota.quota_display.remaining;
  if(shown.mode==='remaining') {
    assert.match(line.textContent,/remaining/);
    if(!bar.hidden) assert.equal(Number(bar.children[0].value),Number(shown.fraction));
  }
  vm.runInContext('ReportView.setQuotaMode("used");ReportView.setUnit("credits",parent)',context);
}
// Pending token mix retains only within one source/epoch/prompt; corrections clear.
const live=input.view.active_cards[0],prompt=live.rows[0].prompt;
prompt.token_mix_percent=null;prompt.display.token_mix_percent='running';render();
pending(row.children[7].children[0],'token mix');
prompt.token_mix_percent=[10,20,30,40];prompt.display.token_mix_percent='10/20/30/40';render();
const cells=[...row.children];live.state='partial';prompt.token_mix_percent=null;prompt.display.token_mix_percent='running';render();
assert.equal(row.children[7].textContent,'10/20/30/40');
assert.ok(cells.every((cell,i)=>cell===row.children[i]));
prompt.token_mix_percent=[20,20,20,40];prompt.display.token_mix_percent='20/20/20/40';render();
assert.equal(row.children[7].textContent,'20/20/20/40');
live.session_summary.context={...live.session_summary.context,context_scope:'another-source'};
prompt.token_mix_percent=null;render();const pendingMix=pending(row.children[7].children[0],'token mix');
live.state='observed';render();assert.equal(pending(row.children[7].children[0],'token mix'),pendingMix);
// Terminal rows leave Watch, without modifying the independent Mini history DTOs.
const history=JSON.stringify(input.view.history_cards);
prompt.in_progress=false;live.ongoing=null;render();assert.equal(watch.cards.size,0);
assert.equal(JSON.stringify(input.view.history_cards),history);
prompt.in_progress=true;live.ongoing={phase:'running'};render();
// The one existing control survives detachment and another Watch view.
context.parent.replaceChildren(new Node('div'));
vm.runInContext('globalThis.reopened=new WatchView.View({miniControls:state.miniControls||document.getElementById("mini-watch-controls")});reopened.attach(parent)',context);
assert.equal(context.reopened.band.children.at(-1),controls);
assert.equal(controls.children[0],toggle);
// Accounts route still uses full native cards, capacity, reset, pace and details.
context.shared={...input.view,accounts:{accounts:[monthly]},quota_stale:false,quota_recovering_count:0};
vm.runInContext('globalThis.accountsPage=new AccountCards.View(true)',context);
const page=context.accountsPage;assert.equal(page.root.textContent,'Loading…');
vm.runInContext('accountsPage.update(shared)',context);
const account=page.grid.children[0],label=account.children[2];
assert.equal(label.textContent,'Monthly · 8.4% used (2088)');
assert.equal(account.children[3].textContent,'Monthly Capacity: 25000');
assert.match(account.textContent,/Reset/);
context.shared.accounts.accounts[0].primary.display.watch_reset='Reset in 15m';
vm.runInContext('accountsPage.update(shared)',context);
assert.equal(page.grid.children[0],account);assert.equal(account.children[2],label);
assert.match(account.textContent,/Reset in 15m/);
vm.runInContext('ReportView.setQuotaMode("remaining");ReportView.setUnit("usd",accountsPage.root)',context);
assert.match(label.textContent,/remaining.*\$/);
vm.runInContext('ReportView.setQuotaMode("used");ReportView.setUnit("credits",accountsPage.root)',context);
context.shared.accounts.accounts=[capacitySample];
page.update(context.shared);
assert.equal(page.grid.children[0].children[2].textContent,'Weekly · 100% used (840)');
const failed={...capacitySample,blocking_quota:false,primary:capacitySample.secondary[0],secondary:[],
  observation:{...capacitySample.observation,availability:'error'}};
context.shared.accounts.accounts=[failed];
page.update(context.shared);
assert.equal(page.grid.children[0].children[2].textContent,'5-hour · 25% used (420)');
// Refresh the same two Accounts cards through a sign-in change and an unrelated failure.
if (input.quota_cases) {
  const readable = ['first','second'].map(id => ({...monthly, secondary:[], blocking_quota:false,
    observation:{...monthly.observation, provider_id:'openai', id, availability:'available'}}));
  const publish = accounts => page.update({...context.shared, accounts:{accounts}});
  publish(readable);
  const [affected, peer] = page.grid.children;
  const missing = input.quota_cases.find(row => row.name === 'unknown used').value;
  publish(readable.map((item,index) => ({...item, primary:missing,
    observation:{...item.observation, availability:'unavailable'},
    quota_hint:index === 0 ? 'chatgpt_sign_in' : undefined})));
  assert.match(affected.textContent,/can’t read your Codex quota with “Sign in with ChatGPT”/);
  assert.match(affected.textContent,/try “Codex browser” under Settings → Providers → OpenAI in OpenCode/);
  assert.doesNotMatch(affected.textContent,/legacy|8\.4%/);
  assert.match(peer.textContent,/8\.4% used/);
  assert.doesNotMatch(peer.textContent,/ChatGPT|Codex browser/);
  publish(readable);
  assert.doesNotMatch(affected.textContent,/ChatGPT|Codex browser/);
  assert.match(affected.textContent,/8\.4% used/);
}
require('../fixtures/account_links.cjs')(vm,context,monthly);
require('../fixtures/account_model_comparison.cjs')(vm,context,monthly,capacitySample,helpText);
require('../fixtures/account_today.cjs')(vm,context,monthly,helpText);
require('../fixtures/account_capacity.cjs')(vm,context,capacitySample,helpText);
require('../fixtures/ccost_refresh.cjs')(vm,context);
require('../fixtures/live_status.cjs')(vm,context,value=>value===undefined?now:(now=value));
require('../fixtures/watch_refresh.cjs')(vm,context);
console.log('watch summary passed');
