// Real HTTP and canonical synthetic history. Whole-session records are readable
// without expanding a tool group or individual call, even before paging.
const assert = require('node:assert/strict');
module.exports = async function activity({evaluate, until, fixture, command}) {
  const checks = [], layouts = [];
  await fixture('activity-source');
  await evaluate("location.hash='#/sessions/root'");
  await until('current?.detail?.data?.activity?.failed_count === 60');
  await evaluate(`window.activityRoot=document.querySelector('.session-detail-activity');
    window.headings=[...activityRoot.querySelectorAll('h2')];
    [window.toolCard,window.skillCard]=headings.map(h=>h.nextElementSibling);
    window.records=()=>[...toolCard.querySelectorAll('.session-activity-records > li')];
    window.firstRecord=records()[0]; window.input=firstRecord.querySelector('pre');`);
  assert.deepEqual(await evaluate('headings.map(h=>h.innerText.trim())'),['Tools','Skills']);
  assert.equal(await evaluate(`activityRoot.querySelectorAll('details, summary, [aria-expanded]').length`),0);
  assert.match(await evaluate('toolCard.innerText'),/65 tool calls · 5 tools · 61 failed \/ cancelled/);
  const toolCounts = await evaluate(`[...toolCard.querySelector('.session-activity-counts').children]
    .map(li=>[...li.children].map(cell=>cell.innerText))`);
  assert.deepEqual(Object.fromEntries(toolCounts),{
    read:'60 · 60 failed',shell:'1 · 1 cancelled',grep:'1','custom skill':'2',task:'1',
  });
  assert.match(await evaluate('skillCard.innerText'),/1 confirmed custom skill[\s\S]+auto-github-api/);
  assert.equal(await evaluate('current.detail.body.querySelector(".session-history-calls").textContent'),'3');
  assert.match(await evaluate('firstRecord.innerText'),/src\/same.py.*Recorded outcome: failed; source status: error.*prompt #/s);
  assert.equal(await evaluate('records().length'),25);
  for (const count of [50,61]) {
    const point = await evaluate(`(() => {const button=toolCard.querySelector('button:not([hidden])');
      button.scrollIntoView({block:'center'});const r=button.getBoundingClientRect();
      return {x:r.left+r.width/2,y:r.top+r.height/2};})()`);
    await command('Input.dispatchMouseEvent',{type:'mousePressed',button:'left',clickCount:1,...point});
    await command('Input.dispatchMouseEvent',{type:'mouseReleased',button:'left',clickCount:1,...point});
    await until(`records().length===${count}`);
  }
  assert.equal(await evaluate('toolCard.querySelectorAll("button:not([hidden])").length'),0);
  assert.match(await evaluate('toolCard.innerText'),/Failure reason unavailable/);
  assert.match(await evaluate(`records().find(r=>r.innerText.includes('Recorded outcome: cancelled')).innerText`),
    /--token \[redacted\] --check[\s\S]*source status: error/);
  assert.doesNotMatch(await evaluate('activityRoot.textContent'),/synthetic-secret|private file contents|private arbitrary error/);
  checks.push('Across three prompts, 65 tool calls are distinct from model calls; confirmed skill, 61 readable paged outcomes, unavailable reason and redaction');

  await evaluate(`input.scrollIntoView({block:'center'});const range=document.createRange();range.selectNodeContents(input);
    getSelection().removeAllRanges();getSelection().addRange(range);window.selected=getSelection().toString();
    window.beforeY=scrollY;`);
  assert.match(await evaluate('selected'),/src\/same.py/);
  await fixture('activity-update');
  await until("toolCard.innerText.includes('66 tool calls') && toolCard.innerText.includes('62 failed / cancelled')");
  assert.equal(await evaluate(`records()[0]===firstRecord && getSelection().toString()===selected && Math.abs(scrollY-beforeY)<2`),true);
  await fixture('activity-correction');
  await until("input.innerText.includes('src/corrected.py')");
  assert.match(await evaluate('firstRecord.innerText'),/Permission denied/);
  checks.push('New failures preserve selected invocation and reader scroll; terminal correction replaces the reason and invocation');
  await evaluate('getSelection().removeAllRanges()');
  for (const width of [360,1366]) for (const zoom of [1,1.5]) {
    await command('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});
    await evaluate(`document.body.style.zoom=${zoom}`);
    const geometry = await evaluate(`(() => {const [tool,skill]=[toolCard,skillCard].map(n=>n.getBoundingClientRect());
      const [a,b]=headings.map(h=>h.getBoundingClientRect());return {
        above:a.bottom<=tool.top+1 && b.bottom<=skill.top+1 && a.width>0 && b.width>0,
        sideBySide:tool.right<=skill.left+1 && Math.abs(tool.top-skill.top)<2,
        stacked:tool.bottom<=b.top+1 && Math.abs(tool.left-skill.left)<2,
        inputVisible:input.getBoundingClientRect().width>0,overflow:document.documentElement.scrollWidth>innerWidth+1};
    })()`);
    assert.ok(geometry.above && geometry.inputVisible && !geometry.overflow,JSON.stringify(geometry));
    assert.ok(width===360 ? geometry.stacked : geometry.sideBySide,JSON.stringify(geometry));
    layouts.push({width,zoom,...geometry});
  }
  await evaluate("location.hash='#/sessions/root-0001'");
  await until('current?.detail?.id==="root-0001" && current.detail.data');
  assert.equal(await evaluate(`activityRoot.hidden && !input.textContent &&
    !current.detail.activity.root.innerText.includes('src/corrected.py')`),true);
  checks.push('Each heading immediately precedes its visible card; desktop columns, narrow stack, no horizontal page overflow; navigation clears prior invocation');
  return {checks,layouts};
};
