// Canonical fixture exports through actual Full/Mini PiP, Sessions and detail DOM.
const assert = require('node:assert/strict');
module.exports = async ({command,evaluate,until,owner,mini,checks,layouts}) => {
  async function heading(id, selector, label, scope) {
    await command('Page.bringToFront',{},id);
    await command('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9},id);
    const target = `document.querySelector(${JSON.stringify(selector)})`;
    assert.equal(await evaluate(id, `${target}?.textContent.trim()`), label, selector);
    await evaluate(id, `${target}.focus()`);
    await until(id, `${target}.getAttribute('aria-describedby')?.includes('context-help') &&
      document.querySelector('#context-help')?.matches(':popover-open')`);
    require('../fixtures/ccost_definition.cjs')(await evaluate(id, `document.querySelector('#context-help').textContent`), scope);
    await evaluate(id, `${target}.blur()`);
  }
  await heading(owner,'.watch-daily strong','CCost Today',/local calendar day/);
  await heading(owner,'.watch-active th:nth-child(6) button','CCost',/this prompt.*linked subagent/);
  await heading(owner,'.watch-active .watch-session-summary > div:last-child > span:first-child','Total CCost:',/entire session.*linked subagent/);
  await heading(mini,'.mini-daily > span:first-child > span','CCost Today',/local calendar day/);
  await heading(mini,'.mini-prompts th:nth-child(3) button','CCost',/latest represented prompt/);
  await heading(mini,'.mini-prompts th:nth-child(4) button','Total',/entire session/);
  const full = '.watch-active tbody td:nth-child(6) .help-value';
  const prompt = '.mini-prompts tbody td:nth-child(3) .mini-cost-value';
  const total = '.mini-prompts tbody td:nth-child(4) .mini-cost-value';
  await require('./probe_tiny_ccost.cjs')({command,evaluate,until,owner,mini,checks,layouts,full,prompt,total,heading});
  for (const unit of ['credits','usd']) {
    for (const mode of ['mixed','zero','absent','mixed']) {
      await evaluate(owner,`(() => {
        document.activeElement?.blur();miniWatch.window.document.activeElement?.blur();
        ReportView.setUnit('${unit}',current.watch.root);ReportView.setUnit('${unit}',miniWatch.view.root);
        const p={...liveValue,view:structuredClone(liveValue.probe_ccost_unavailable['${mode}'])};
        p.source_observed_at_ms=p.view.now_ms=Date.now();
        // Distinct synthetic sessions isolate each source fixture's state.
         for(const c of [...p.view.active_cards,...p.view.history_cards]) {
           c.observed_at_ms=Date.now();c.session_id+='-numeric-${mode}';
         }
         // Main Watch now requires positively running rows. Keep the canonical
         // cost fixture amounts intact; only adapt this synthetic lifecycle.
         for(const c of p.view.active_cards) for(const r of c.rows) {
           r.prompt.in_progress=true;r.prompt.execution_unverified=false;
         }
        current.watch.update(p);miniWatch.update(p);
      })()`);
      for (const [id,selector] of [[owner,full],[mini,prompt],[mini,total]]) {
        const text=await evaluate(id,`document.querySelector(${JSON.stringify(selector)}).textContent`);
        // The whole-session fixture includes one supported zero-cost compaction.
        // Mini intentionally uses its priced subtotal, not prompt unknownness.
        if(mode==='absent') {
          const expected=selector===total ? unit==='usd'?'$0.00':'0' : id===mini?'':'N/A';
          assert.equal(text,expected,`${unit} ${mode} ${selector}`);
          if(id===mini && selector===prompt)
            assert.equal(await evaluate(mini,`document.querySelector('${prompt} .metric-spinner')?.getAttribute('aria-label')`),'Loading prompt CCost');
        }
        else if(mode==='zero') assert.equal(text,unit==='usd'?'$0.00':'0',`${unit} ${mode} ${selector}`);
        else {
          assert.match(text,unit==='usd'?/^<?\$\d/:/^[<\d]/);
          assert.doesNotMatch(text,/\?|Partial /);
        }
        layouts.push({unit,mode,surface:id===mini?'Mini':'Full',selector,text});
      }
      if(mode==='mixed') {
        for (const [id,selector] of [[owner,full],[mini,prompt],[mini,total]]) {
          await command('Page.bringToFront',{},id);
          await command('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9},id);
          await evaluate(id,`document.querySelector(${JSON.stringify(selector)}).focus()`);
          await until(id,`document.querySelector('#context-help')?.matches(':popover-open')`);
          const help=await evaluate(id,`document.querySelector('#context-help').textContent`);
          assert.doesNotMatch(help,/\?\s*(?:\$|[<\d])/);
          await command('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27},id);
        }
      }
    }
  }
  // Same identity, successful-but-unpriced publications, and genuine corrections.
  for (const unit of ['credits','usd']) {
    await evaluate(owner,`(() => {
      document.activeElement?.blur();miniWatch.window.document.activeElement?.blur();
      ReportView.setUnit('${unit}',document.body);ReportView.setUnit('${unit}',miniWatch.view.root);
      window.zeroPending={...liveValue,view:structuredClone(liveValue.probe_ccost_unavailable.absent)};
      zeroPending.source_observed_at_ms=zeroPending.view.now_ms=
        Math.max(Date.now(),(miniWatch.publication?.view?.now_ms ?? 0)+1);
      zeroPending.view.history_cards=[];zeroPending.view.recent_finished_cards=[];
      for(const c of zeroPending.view.active_cards) {
        c.session_id='zero-retention-${unit}';
        c.session_summary.context={...c.session_summary.context,context_scope:'zero-source-${unit}'};
        c.rows[0].prompt.in_progress=true;c.rows[0].prompt.completed_successfully=false;
      }
      current.watch.update(zeroPending);miniWatch.update(zeroPending);
    })()`);
    const retainedPrompt=`tr[data-id="zero-retention-${unit}"] td:nth-child(3) .mini-cost-value`;
    assert.equal(await evaluate(owner,`miniWatch.publication===zeroPending`),true,`${unit} publication accepted`);
    assert.equal(await evaluate(mini,`!!document.querySelector(${JSON.stringify(retainedPrompt)})`),true,
      `${unit} intended running prompt exists`);
    for(const [raw,complete,expected] of [[null,false,null],['125',false,125],['0',false,125],
      [null,false,125],['100',true,100],['0',true,0]]) {
      await evaluate(owner,`(() => {
        const p=structuredClone(zeroPending),c=p.view.active_cards[0],r=c.rows[0].prompt;
        r.ccost=${JSON.stringify(raw)};r.unresolved_cost=${!complete};
        r.display.ccost=${JSON.stringify(raw ?? 'N/A')};
        r.display_units={credits:{ccost:${JSON.stringify(raw ?? 'N/A')}},
          usd:{ccost:${JSON.stringify(raw===null?'N/A':'$'+(Number(raw)/100).toFixed(2))}}};
        current.watch.update(p);miniWatch.update(p);
      })()`);
      const wanted=expected===null?'N/A':unit==='usd'?'$'+(expected/100).toFixed(2):String(expected);
      for(const [id,selector] of [[owner,full],[mini,retainedPrompt]]) {
        const shown=id===mini && expected===null?'':wanted;
        assert.equal(await evaluate(id,`document.querySelector(${JSON.stringify(selector)}).textContent`),shown,
          `${unit} retention raw=${raw} complete=${complete} ${selector}`);
        if(id===mini) {
          const name=expected===null
            ? `document.querySelector(${JSON.stringify(selector+' .metric-spinner')})?.getAttribute('aria-label')`
            : `document.querySelector(${JSON.stringify(selector)}).getAttribute('aria-label')`;
          assert.equal(await evaluate(id,name),expected===null?'Loading prompt CCost':'Prompt reference CCost: '+wanted);
        }
      }
    }
    await evaluate(owner,`(() => {
      const p=structuredClone(zeroPending),r=p.view.active_cards[0].rows[0].prompt;
      r.event_id+='-new';r.ccost=null;r.unresolved_cost=true;r.display.ccost='N/A';
      r.display_units={credits:{ccost:'N/A'},usd:{ccost:'N/A'}};
      p.view.active_cards[0].focal_id=r.event_id;current.watch.update(p);miniWatch.update(p);
    })()`);
    assert.equal(await evaluate(mini,`document.querySelector(${JSON.stringify(retainedPrompt+' .metric-spinner')})?.getAttribute('aria-label')`),'Loading prompt CCost',
      `${unit} new prompt isolation`);
  }
  checks.push('Unknown → positive partial → observed unresolved zero/retry retains → lower correction → verified zero; new prompt isolation and Mini accessible cost label in both units');
  await evaluate(owner,`miniWatch.close();window.numericSessions=new SessionsCatalog.View(()=>Promise.resolve());
    numericSessions.data={view:{timezone_id:'UTC'}};
    window.numericDetail=new SessionDetail.View(()=>Promise.resolve(),'root');document.body.append(numericSessions.root,numericDetail.root)`);
  for(const unit of ['credits','usd']) {
    for(const mode of ['mixed','absent','zero','mixed']) {
      await evaluate(owner,`ReportView.setUnit('${unit}',document.body);
        numericSessions.data.source={identity:'fixture-${mode}',generation:'v2'};
        numericSessions.rows(liveValue.probe_ccost_unavailable['${mode}'].probe_sessions);numericSessions.pan.hidden=false;
        numericDetail.update({revision:'${unit}-${mode}',state:'observed',result:{observed_at_ms:Date.now(),
          source:{identity:'fixture-${mode}',generation:'v2'},
          view:liveValue.probe_ccost_unavailable['${mode}'].probe_detail}})`);
      const cells=await evaluate(owner,`['.sessions-catalog tbody td:nth-child(4)',
        '.session-detail tbody .session-history-ccost','.session-detail tfoot .session-history-ccost']
        .map(selector=>document.querySelector(selector).textContent)`);
      for(const [index,text] of cells.entries()) {
        if(mode==='absent') assert.equal(text,index===0?'':'N/A',`${unit} ${mode} Sessions/detail/footer`);
        else assert.match(text,unit==='usd'?/^<?\$\d/:/^[<\d]/);
        assert.doesNotMatch(text,/\?|Partial /);
      }
      if(mode==='absent')
        assert.equal(await evaluate(owner,`numericSessions.root.querySelector('tbody td:nth-child(4) .metric-spinner')?.getAttribute('aria-label')`),'Loading CCost');
      layouts.push({unit,mode,surface:'Sessions/detail/footer',cells});
      if (unit === 'credits' && mode === 'zero') {
        await heading(owner,'.sessions-catalog th:nth-child(4) button','CCost',/entire session.*linked subagent/);
        for (const [col,label,scope] of [[6,'CCost',/this prompt/],[7,'Ictx CCost',/first request/],[8,'Extra CCost',/output.*later requests/]])
          await heading(owner,`.session-detail th:nth-child(${col}) button`,label,scope);
      }
    }
  }
  checks.push('Both units: canonical partial, unavailable, zero and refresh-back values in Full Watch, Mini/PiP, Sessions, detail/footer and cost-help amounts; no numeric prefix or replacement decoration');
  await evaluate(owner,`window.numericStats=new AIStatsView.View(()=>{});
    window.numericStatsState={period:'today',result:null};document.body.replaceChildren(numericStats.root)`);
  for(const unit of ['credits','usd']) {
    await evaluate(owner,`ReportView.setUnit('${unit}',document.body);numericStats.update(numericStatsState)`);
    const pending = require('../fixtures/stats_pending.cjs')('.ai-stat[data-metric]', 'numericStats.root');
    assert.equal(await evaluate(owner,pending),true);
    await evaluate(owner,`(() => {
      const names=['hourly-rate','total-cost','subagent-cost','total-tokens','token-rate','working-time','average-cost',
        'expensive-session','longest-session','busiest-day','night-owl','streak','parallel'];
      const metrics=names.map(metric=>({metric,value:metric==='token-rate'?'0':'125',exact_value:'125',reasons:[],podium:[],
        display:{value:'125 CCost',trait:'Fixture',token_help:'125 tokens',response_help:'No response sample',
          rate_help:'Fixture rates'},
        display_units:{usd:{value:'$1.25'}}}));
      numericStatsState={period:'today',result:{source:{identity:'stats-${unit}',generation:'v2'},view:{
        kind:'ai-stats',timezone_id:'UTC',ai_stats_policy:'fun-5-buckets',ai_stats_work:{scopes:{today:{ready:true}}},
        ai_stats:[{period:'today',start_ms:1000,metrics}]}}};
       numericStats.update(numericStatsState);
     })()`);
    if (unit === 'credits') {
      for (const [metric,label,scope] of [
        ['hourly-rate','AI Hourly Rate',/Fixture rates/],['total-cost','Total AI Cost',/selected period/],
        ['subagent-cost','Subagent Cost',/subagent work/],['average-cost','Average Cost per Session',/per session/],
        ['expensive-session','Most Expensive Session',/highest reference cost/]])
        await heading(owner,`[data-metric="${metric}"] h4 button`,label,scope);
    }
    for(const [raw,complete,expected] of [['0',false,125],['100',true,100],['0',true,0]]) {
      await evaluate(owner,`(() => {
        const metric=numericStatsState.result.view.ai_stats[0].metrics.find(m=>m.metric==='total-cost');
        metric.value='${raw}';metric.reasons=${complete?'[]':"['pricing_gap']"};
        metric.display.value='${raw} CCost';metric.display_units.usd.value='$${(Number(raw)/100).toFixed(2)}';
        numericStats.update(numericStatsState);
      })()`);
      assert.equal(await evaluate(owner,`numericStats.cards.get('total-cost').value.textContent`),
        unit==='usd'?'$'+(expected/100).toFixed(2):expected+' CCost');
    }
    await evaluate(owner,`numericStatsState.period='all';numericStatsState.result=null;numericStats.update(numericStatsState)`);
    assert.equal(await evaluate(owner,pending),true,'pending period cannot inherit another period');
    const stable=await evaluate(owner,`(() => {
      const slot=numericStats.root.querySelector('[data-metric="total-cost"] .ai-stat-value');
      const spinner=slot.firstElementChild;
      numericStats.update(numericStatsState);
      return spinner===slot.firstElementChild && !spinner.closest('[aria-live],[role="status"]') && spinner.tabIndex===-1;
    })()`);
    assert.equal(stable,true,'quiet polls retain the named indicator without adding a live region or tab stop');
    await evaluate(owner,`numericStats.update(numericStatsState,true)`);
    assert.equal(await evaluate(owner,`!numericStats.root.querySelector('.metric-spinner') &&
      numericStats.cards.get('total-cost').value.textContent==='—'`),true,'cold, source-blocked values are not pending');
    await evaluate(owner,`numericStats.update(numericStatsState)`);
    assert.equal(await evaluate(owner,pending),true,'recovering acquisition restores pending values');
  }
  checks.push('AI Stats DOM: stable field-named spinners, blocked/recovering states, both units, incomplete zero retains, qualified decrease/zero replaces, period isolation');
  checks.push('Exact first line and scope in focused Full/Mini, Accounts card, Sessions/Detail and AI Stats heading popovers');
  await require('./probe_ccost_reports.cjs')({evaluate,until,owner,heading,checks});
};
