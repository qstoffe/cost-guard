// Only an eligible account offers this route; detail consumes a combined result.
const assert = require('node:assert/strict');
module.exports = (vm, context, credit, subscription, helpText) => {
  const eligible = {...structuredClone(subscription), model_quota:{id:'quota-one', reference:null, rows:[]}};
  context.quotaCase = {timezone_id:'UTC', accounts:{accounts:[credit, eligible]}};
  vm.runInContext(`globalThis.quotaPage = new AccountCards.View(true, true);
    quotaPage.update(quotaCase);
    globalThis.quotaDetail = new AccountCards.Detail('quota-one');
    globalThis.quotaParent = ReportView.element('main');
    quotaDetail.attach(quotaParent, quotaCase)`, context);
  const details = node => node.querySelectorAll('a').filter(link => link.textContent === 'Details');
  const [first, second] = context.quotaPage.grid.children;
  assert.equal(details(first).length, 0);
  assert.deepEqual(details(second).map(link => link.href), ['#/accounts/quota-one']);
  const root = context.quotaParent;
  assert.equal(root.querySelectorAll('h1')[0].textContent, eligible.observation.label);
  assert.match(root.textContent, /not enough evidence/i);
  assert.equal(root.querySelectorAll('table').length, 0);
  assert.equal(root.querySelectorAll('a')[0].href, '#/accounts');

  const row = {model:'a', label:'Alpha', allowance:'1', observed_at_ms:1792933200000,
    windows:['5-hour','weekly'], strength:'limited', inferred:true};
  eligible.model_quota = {id:'quota-one', reference:'a', rows:[row,
    {...row, model:'b', label:'Beta', allowance:'4', older:true}]};
  vm.runInContext('quotaDetail.attach(quotaParent, quotaCase)', context);
  assert.equal(root.querySelectorAll('table').length, 1);
  assert.equal(root.querySelectorAll('select').length, 0);
  const [reference, older] = root.querySelectorAll('tbody')[0].children;
  assert.match(reference.textContent, /Alpha1× \(reference\)/);
  assert.match(older.textContent, /Beta~4×Older estimate/);
  const help = helpText(older.children[2].children[0]);
  assert.match(help, /5-hour, weekly/);
  assert.match(help, /billing identity was not verified/);
  delete eligible.model_quota;
  vm.runInContext('quotaPage.update(quotaCase); quotaDetail.attach(quotaParent, quotaCase)', context);
  assert.equal(details(second).length, 0);
  assert.equal(root.querySelectorAll('table').length, 0);
  assert.match(root.textContent, /unavailable/);
};
