// Real hidden browser: shared native arithmetic, retained views and open Document PiP.
const assert = require('node:assert/strict');
module.exports = async ({evaluate,until,command,sessionId,pipSession,checks,layouts,fixture,navigate}) => {
  const route = async section => {
    // Detailed quotas now belong only to Accounts; Watch is independently compact.
    if(section==='watch')section='accounts';
    if(navigate) await navigate(section);
    else { await evaluate(`location.hash='#/${section}'`); await until(`document.body.dataset.section==='${section}'`); }
  };
  const change = async (id,value) => {
    await route('settings');
    await until(`document.getElementById('${id}')?.disabled===false`);
    await evaluate(`(() => {const select=document.getElementById('${id}');select.focus();select.value='${value}';select.dispatchEvent(new Event('change'));})()`);
    await until(`document.getElementById('${id}').disabled===false && document.getElementById('${id}').value==='${value}'`);
    assert.equal(await evaluate(`document.activeElement.id`),id);
  };
  const initial = await evaluate(`(() => {window.quotaProbe={source:JSON.stringify(liveValue.view.accounts),
    bar:miniWatch.view.accounts.querySelector('progress'),cost:views.get('#/accounts')?.accounts?.root.querySelector('.watch-period-cost')};
    return {streams:probeStreams,mini:miniWatch.view.accounts.children[0].textContent};})()`);
  assert.match(initial.mini,/8.4% used \(2088\)/);
  await change('quota-display','remaining');
   assert.match(await evaluate(`miniWatch.view.accounts.children[0].textContent`),/91.6% remaining \(22912\)/);
  assert.equal(await evaluate(`miniWatch.view.accounts.querySelector('progress')===quotaProbe.bar`),true);
  assert.equal(await evaluate(`miniWatch.view.accounts.querySelector('progress').value`),0.91648);
  await route('watch'); await until(`document.querySelector('.watch-account-grid')!==null`);
   assert.equal(await evaluate(`document.querySelector('.watch-quota-summary').textContent`),'Monthly · 91.6% remaining (22912)');
   assert.equal(await evaluate(`document.querySelector('.watch-quota-capacity').textContent`),'Monthly Capacity: 25000');
   assert.equal(await evaluate(`document.querySelector('.watch-period-cost')===quotaProbe.cost`),true);
   await command('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false},sessionId);
   await evaluate(`new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))`);
   const aligned = await evaluate(`(() => {const cards=[...document.querySelectorAll('.watch-subscription')];
      return cards.map(card=>({top:card.getBoundingClientRect().top,known:!!card.querySelector(':scope > .watch-quota-capacity'),
       bar:card.querySelector('.watch-quota-track').getBoundingClientRect().top,
       rows:[...card.children].slice(1,5).map(n=>n.className)}));})()`);
   for (const card of aligned.filter(card=>card.known)) for (const other of aligned.filter(other=>other.known&&Math.abs(other.top-card.top)<1))
     assert.ok(Math.abs(card.bar-other.bar)<1,'conditional subgrid aligns primary bars across neighboring cards');
   layouts.push({case:'quota-capacity-alignment',cards:aligned});
  const exhausted = await evaluate(`(() => {const bar=[...document.querySelectorAll('.watch-quota-track progress')].find(bar=>bar.getAttribute('aria-label')==='Weekly remaining');
    return {value:bar.value,text:bar.getAttribute('aria-valuetext'),color:getComputedStyle(bar).color};})()`);
  assert.equal(exhausted.value,0); assert.match(exhausted.text,/exhausted/);
  await evaluate(`(() => {window.quotaAccounts=document.createElement('section');
    ReportView.overviewAccounts(quotaAccounts,liveValue.probe_accounts,'Accounts',true);
    document.getElementById('result').replaceChildren(quotaAccounts);})()`);
  assert.match(await evaluate(`quotaAccounts.textContent`),/Remaining 22912\/25000 AI credits/);
  assert.equal(await evaluate(`quotaAccounts.querySelector('progress').value`),0.91648);
  for (const scheme of ['light','dark']) {
    await change('web-theme','web');
    await command('Emulation.setEmulatedMedia',{features:[{name:'prefers-color-scheme',value:scheme}]},sessionId);
    await command('Emulation.setEmulatedMedia',{features:[{name:'prefers-color-scheme',value:scheme}]},pipSession);
    for (const width of [360,560]) for (const scale of [1,1.25]) {
      await command('Emulation.setDeviceMetricsOverride',{width,height:800,deviceScaleFactor:scale,mobile:false},sessionId);
      await command('Emulation.setDeviceMetricsOverride',{width,height:450,deviceScaleFactor:scale,mobile:false},pipSession);
      await evaluate(`document.documentElement.style.zoom='${scale}';miniWatch.window.document.documentElement.style.zoom='${scale}'`);
      const layout = await evaluate(`(() => {const w=miniWatch.window,d=w.document;return {width:innerWidth,
        watchOverflow:(() => {document.getElementById('result').replaceChildren(views.get('#/watch').watch.root);return document.documentElement.scrollWidth>innerWidth;})(),
        pageOverflow:(() => {document.getElementById('result').replaceChildren(quotaAccounts);return document.documentElement.scrollWidth>innerWidth;})(),
        miniWidth:w.innerWidth,
        miniOverflow:d.documentElement.scrollWidth>w.innerWidth,mini:miniWatch.view.accounts.children[0].textContent,
        description:miniWatch.view.accounts.children[0].helpText[0].text,
        accessible:[...quotaAccounts.querySelectorAll('progress')].every(bar=>bar.getAttribute('aria-label')&&bar.getAttribute('aria-valuetext'))};})()`);
      assert.equal(layout.pageOverflow,false); assert.equal(layout.watchOverflow,false);
      assert.equal(layout.miniOverflow,false); assert.equal(layout.accessible,true);
       assert.match(layout.description.split('\n\n')[0],/^Monthly · .*\nCapacity: [^\n]+\nNext reset: [^\n]+$/);
      layouts.push({case:'quota-remaining',scheme,width,scale,...layout});
    }
  }
  await command('Emulation.clearDeviceMetricsOverride',{},sessionId);
  await command('Emulation.clearDeviceMetricsOverride',{},pipSession);
  await evaluate(`document.documentElement.style.zoom='';miniWatch.window.document.documentElement.style.zoom=''`);
  await change('ccost-unit','usd');
   assert.match(await evaluate(`miniWatch.view.accounts.children[0].textContent`),/remaining \(\$229.12\)/);
   await change('ccost-unit','credits'); await change('web-theme','default');
  await change('quota-display','used');
  await evaluate(`ReportView.syncUnits(quotaAccounts)`);
  assert.match(await evaluate(`quotaAccounts.textContent`),/Used 2088\/25000 AI credits/);
  await change('quota-display','default');
  assert.equal(await evaluate(`miniWatch.view.accounts.children[0].textContent`),initial.mini);
  assert.equal(await evaluate(`JSON.stringify(liveValue.view.accounts)===quotaProbe.source`),true);
  assert.equal(await evaluate('probeStreams'),initial.streams);
    assert.deepEqual(await evaluate(`({local:localStorage.length,session:sessionStorage.length})`),{local:0,session:0});
   await fixture('quota-authoritative');
   await until(`liveValue.view.accounts.accounts.length===1 && liveValue.view.accounts.accounts[0].primary.quota.used==='3000'`);
   const authoritative = await evaluate(`({raw:JSON.stringify(liveValue.view.accounts),streams:probeStreams,reports:probeReports})`);
   for (const mode of ['used','remaining']) for (const unit of ['credits','usd']) {
     await change('quota-display',mode); await change('ccost-unit',unit);
     const amount = unit==='usd' ? (mode==='used'?'$30.00':'$70.00') : (mode==='used'?'3000':'7000');
     const secondary = unit==='usd' ? (mode==='used'?'$6.00':'$14.00') : (mode==='used'?'600':'1400');
     const percent = mode==='used'?'30%':'70%', capacity=unit==='usd'?'$100.00':'10000';
     for (const section of ['accounts']) {
       await route(section);
       const rendered = await evaluate(`(() => {const card=document.querySelector('.watch-subscription');return {
         labels:[...card.querySelectorAll('.watch-quota-summary')].map(n=>n.textContent),
         capacities:[...card.querySelectorAll('.watch-quota-capacity')].map(n=>n.textContent),
         bars:[...card.querySelectorAll('progress')].map(n=>n.value),
         mini:miniWatch.view.accounts.children[0].textContent,help:miniWatch.view.accounts.children[0].helpText.find(q=>q.text.startsWith('Monthly ·')).text,
         local:liveValue.view.accounts.accounts[0].primary.cost.known_ccost,
         today:liveValue.view.daily_usage.total.known_ccost,
         raw:JSON.stringify(liveValue.view.accounts),streams:probeStreams,reports:probeReports};})()`);
       assert.deepEqual(rendered.labels,[`Monthly · ${percent} ${mode} (${amount})`,`Model allowance · ${percent} ${mode} (${secondary})`]);
       assert.equal(rendered.capacities[0],`Monthly Capacity: ${capacity}`);
       assert.deepEqual(rendered.bars,mode==='used'?[.3,.3]:[.7,.7]);
       assert.ok(rendered.mini.includes(`${percent} ${mode} (${amount})`));
        assert.ok(rendered.help.includes(`Capacity: ${capacity}${unit==='credits'?' Credits':''}\nNext reset: `));
       assert.equal(rendered.local,'450');assert.equal(rendered.today,'34');
       assert.equal(rendered.raw,authoritative.raw);assert.equal(rendered.streams,authoritative.streams);
       assert.equal(rendered.reports,authoritative.reports);
     }
   }
   checks.push('Synthetic 10000/3000/7000 provider allowance versus 450 local Credits: both shared routes and already-open PiP match in Used/Remaining × Credits/USD; independent verified request-to-reference secondary, native bars/capacity/reset, unchanged Today/source/stream/report count');
   await change('ccost-unit','credits');await change('quota-display','used');
    await fixture('quota-idle');
   await until(`liveValue.view.accounts.accounts.length===1 && liveValue.view.accounts.accounts[0].primary.quota.window_active===false`);
   await change('quota-display','remaining');
   assert.match(await evaluate(`miniWatch.view.accounts.children[0].textContent`),/100% remaining \(\?\)/);
   await route('watch');
   await until(`document.querySelector('.watch-quota-summary')?.textContent.includes('100% remaining')`);
   const idle = await evaluate(`(() => {const root=document.querySelector('.watch-account-grid');
     const bars=[...root.querySelectorAll('progress')];const accounts=document.createElement('section');
     ReportView.overviewAccounts(accounts,liveValue.probe_accounts,'Accounts',true);
     return {labels:[...root.querySelectorAll('.watch-quota-summary')].map(n=>n.textContent),
       capacity:[...root.querySelectorAll('.watch-quota-capacity')].map(n=>n.textContent),
       bars:bars.map(n=>[n.value,n.getAttribute('aria-valuetext'),n.className]),
       reset:[...root.querySelectorAll('.detail')].map(n=>n.textContent),
       accounts:accounts.textContent,accountBars:[...accounts.querySelectorAll('progress')].map(n=>n.value),
       mini:miniWatch.view.accounts.querySelector('progress').value};})()`);
   assert.deepEqual(idle.labels,['5-hour · 100% remaining (?)','Weekly · 100% remaining (?)']);
     assert.deepEqual(idle.capacity,['5-hour Capacity: ?','Weekly Capacity: ?']);
   assert.deepEqual(await evaluate(`[...document.querySelectorAll('.watch-monthly-capacity')].map(n=>n.textContent)`),
       ['Monthly Capacity: ?','Monthly Capacity: ?']);
   assert.ok(idle.bars.every(([value,text,name])=>value===1 && text==='100% remaining' && !name.includes('exhausted')));
   assert.deepEqual(idle.accountBars,[1,1]); assert.equal(idle.mini,1);
   assert.match(idle.accounts,/100% remaining \(\?\)/); assert.ok(idle.reset.includes('Window not started'));
   await change('quota-display','used');
   assert.match(await evaluate(`miniWatch.view.accounts.children[0].textContent`),/0% used \(0\)/);
   await route('watch');
   await until(`document.querySelector('.watch-quota-summary')?.textContent.includes('0% used (0)')`);
   assert.equal(await evaluate(`document.querySelector('.watch-quota-track progress').value`),0);
   await fixture('quota-ratio');
   await until(`liveValue.view.accounts.accounts[0].primary.quota.remaining_fraction==='0.9'`);
   await until(`document.querySelector('.watch-quota-summary')?.textContent==='5-hour · 10% used (100)'`);
    assert.equal(await evaluate(`document.querySelector('.watch-quota-capacity').textContent`),'5-hour Capacity: ~1000');
     assert.equal(await evaluate(`document.querySelector('.watch-monthly-capacity').textContent`),'Monthly Capacity: ~140000');
    assert.match(await evaluate(`miniWatch.view.accounts.children[0].helpText[0].text`),/Capacity: ~1000/);
   await change('quota-display','remaining');
   assert.match(await evaluate(`miniWatch.view.accounts.children[0].textContent`),/90% remaining \(900\)/);
   await change('ccost-unit','usd');
   assert.match(await evaluate(`miniWatch.view.accounts.children[0].textContent`),/90% remaining \(\$9.00\)/);
   await route('watch');
    await until(`document.querySelector('.watch-quota-capacity')?.textContent==='5-hour Capacity: ~$10.00'`);
   assert.equal(await evaluate(`document.querySelector('.watch-quota-summary').textContent`),'5-hour · 90% remaining ($9.00)');
   await evaluate(`(() => {const account=document.createElement('section');ReportView.overviewAccounts(account,liveValue.probe_accounts,'Accounts',true);
     window.ratioAccountText=account.textContent;})()`);
    assert.match(await evaluate('ratioAccountText'),/90% remaining \(\$9.00\)Capacity: ~\$10.00/);
    await change('ccost-unit','credits');
    await require('./probe_quota_estimates.cjs')({evaluate,until,command,sessionId,pipSession,checks,fixture,route,change});
    await fixture('running'); await until(`liveValue.view.accounts.accounts.length===6`);
   await change('quota-display','default');
   await route('watch'); await until(`document.querySelector('.watch-account-grid')!==null`);
   checks.push('Quota CCost/Capacity: provider-based native Used/Remaining, immediate Remaining/USD in Accounts/Watch/open PiP, healthy provider-confirmed idle primary/secondary 100% bars with unknown estimates, reset label and Used zero preserved; light/dark narrow/zoom and one SSE');
};
