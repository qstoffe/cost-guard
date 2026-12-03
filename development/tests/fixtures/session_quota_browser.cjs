'use strict';
const assert = require('node:assert/strict');

module.exports = async ({evaluate,until,fixture,command}) => {
  const checks=[],layouts=[];
  await fixture('quota-source');
  await evaluate("location.hash='#/sessions/root'");
  await until("current.detail?.data && document.querySelector('.session-detail-overview .session-quota-usage li')");
  await evaluate(`window.originalDetail=current.detail;window.originalRevision=current.detail.data.revision;
    window.quotaRoot=document.querySelector('.session-detail-overview .session-quota-usage');
    window.quotaLine=quotaRoot.querySelector('li');window.share=quotaLine.lastChild`);
  const label='GitHub Copilot Plan · account 1 · Weekly — ';
  assert.deepEqual(await evaluate(`[...quotaRoot.querySelectorAll('li')].map(n=>n.textContent)`),[label+'?']);
  assert.doesNotMatch(await evaluate(`quotaRoot.innerText`),/Monthly|Special|account 2|by Session/);
  const before=await fixture('quota-observe');
  await fixture('quota-ready');
  await until(`share.textContent==='~235%'`);
  await evaluate('share.focus()');
  assert.match(await evaluate("document.getElementById(share.getAttribute('aria-describedby')).textContent"),/Whole-session consumption/);
  await fixture('quota-capacity');
  await until(`share.textContent==='~117.5%'`);
  const after=await fixture('quota-observe');
  assert.equal(after.history_reads,before.history_reads,'capacity changes do not reread session history');
  assert.equal(await evaluate(`current.detail.data.revision===originalRevision && document.activeElement===share &&
    quotaRoot.querySelector('li')===quotaLine`),true);
  for (const unit of ['usd','credits']) {
    await evaluate(`ReportView.setUnit('${unit}');ReportView.syncUnits(current.detail.root)`);
    assert.equal(await evaluate('quotaLine.textContent'),label+'~117.5%');
  }
  checks.push('Non-first primary Weekly goes from unknown to ~235% to ~117.5% without reading history or losing focus; exact Monthly, model quota and unused account stay omitted');
  for(const width of [360,1280]) {
    await command('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});
    const layout=await evaluate(`(()=>{
      const detail=current.detail.root,result=document.querySelector('#result'), sections=[...detail.querySelectorAll(':scope > section')];
       return {headings:[...detail.querySelectorAll('h2')].map(h=>h.textContent), overviewBorder:getComputedStyle(sections[0]).borderTopWidth,
        plain:sections.slice(1).every(s=>{const style=getComputedStyle(s);return style.borderTopWidth==='0px' &&
          style.borderRadius==='0px' && style.backgroundColor==='rgba(0, 0, 0, 0)'}),
        width:detail.getBoundingClientRect().width,available:result.clientWidth,
        overflow:document.documentElement.scrollWidth>innerWidth+1,selector:!!result.querySelector('.sessions-catalog, input[type=search]')};
    })()`);
    assert.deepEqual(layout.headings,['Session overview','Prompt history','Tools','Skills']);
    assert.notEqual(layout.overviewBorder,'0px');
    assert.ok(layout.plain && !layout.selector && !layout.overflow && Math.abs(layout.width-layout.available)<2,JSON.stringify(layout));
    layouts.push({viewport:width,...layout});
  }
  checks.push('At 360 and 1280px Detail occupies result width with no selector; Overview framed, history unframed');
  for (const page of ['accounts','watch','ai-stats']) {
    await evaluate(`location.hash='#/${page}'`);
    await until(`current.section==='${page}'`);
    assert.equal((await fixture('quota-observe')).leases,0);
    await evaluate(`document.querySelector('nav a[href^="#/sessions"]').click()`);
    await until(`current.detail===originalDetail && current.detail.token && !current.detail.busy`);
    assert.equal(await evaluate(`location.hash==='#/sessions/root' && document.activeElement===share`),true);
  }
  await evaluate("location.hash='#/sessions/root-0001'");
  await until("current.detail?.id==='root-0001' && current.detail.data");
  await evaluate("current.detail.back.click()");
  await until('current.catalog && !rememberedSession');
  await evaluate("location.hash='#/sessions/root'");
  await until('current.detail===originalDetail && current.detail.token');
  await evaluate('history.back()');
  await until('current.catalog && !rememberedSession');
  await evaluate('history.forward()');
  await until('current.detail===originalDetail && current.detail.token');
  checks.push('Sessions returns to the selected detail from other sections; back-to-list, browser Back and Forward retain their destinations');
  await fixture('quota-remove');
  await until(`!quotaRoot.querySelector('li') && quotaRoot.innerText.includes('No applicable quota usage')`);
  await command('Page.reload');
  await until(`typeof current!=='undefined' && current?.detail?.data && current.detail.id==='root' &&
    current.detail.quotaUsage.root.innerText.includes('No applicable quota usage')`);
  await evaluate(`connectionStatus('Synthetic authentication expiry',{kind:'authorization_required',terminal:true,writable:false})`);
  assert.equal(await evaluate(`!current.detail.data && !current.detail.token && !current.detail.quotaUsage.root.querySelector('li')`),true);
  checks.push('Removed subscription leaves empty-state feedback; direct reload works and terminal identity loss releases the detail lease');
  return {checks,layouts,measurements:{history_reads_before_capacity:before.history_reads,history_reads_after_capacity:after.history_reads}};
};
