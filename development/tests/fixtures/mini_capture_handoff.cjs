// Feed the shipped Mini controller successive source-backed Live publications.
const assert = require('node:assert/strict');
module.exports = (controller, frames, helpText) => {
  const view = controller.view, target = 'root-0000', older = 'root-0002';
  const ids = () => view.body.children.filter(row => row.dataset.id).map(row => row.dataset.id);
  let step = frames.metadata.now_ms;
  const show = frame => controller.update({state:'running', view:{...frame, now_ms:step++}});
  const capacity = miniWatchRows => controller.settings({miniWatchRows, miniWatchPlacement:'remember-last'});

  for (const first of [frames.metadata, frames.history]) {
    capacity(2);
    show(first);
    assert.deepEqual(ids(), [older, target]);
    const row = view.promptRows.get(target), activity = row.time.textContent;
    assert.match(activity, /^\d{2}:\d{2}$/);
    if (first === frames.history) assert.match(row.attributes['aria-label'], /Prompt 1$/);
    else assert.match(row.attributes['aria-label'], /Session activity$/);
    for (const next of [frames.pending, frames.delayed]) {
      show(next);
      assert.deepEqual(ids(), [older, target], 'no gap, duplicate or older substitute');
      assert.equal(view.promptRows.get(target), row);
      assert.equal(row.statusIcon.hidden, true);
      assert.equal(row.className, '');
      assert.equal(row.time.textContent, activity);
      assert.match(helpText(row.time), /^Session activity · /);
      assert.match(row.attributes['aria-label'], /Session activity$/);
      for (const [i, field] of ['prompt CCost','total CCost','context'].entries()) {
        const cell = row.children[2 + i];
        assert.equal(cell.textContent, '');
        assert.ok(cell.querySelectorAll('span').some(el => el.attributes['aria-label'] === `Loading ${field}`));
      }
      assert.equal(view.needsHistory, false, 'two current histories still meet normal demand');
    }
    capacity(3);
    assert.equal(view.needsHistory, true, 'the pending filler is not completed history');
    show(frames.running);
    assert.equal(view.promptRows.get(target), row);
    assert.match(row.attributes['aria-label'], /Prompt 2 · Running$/);
    assert.equal(row.className, 'mini-running');
    const current = frames.running.active_cards.find(card => card.session_id === target);
    const focal = current.rows.find(item => item.prompt.event_id === current.focal_id);
    const previous = frames.history.earlier_cards.find(card => card.session_id === target);
    assert.notEqual(focal.prompt.display.ccost, previous.rows[0].prompt.display.ccost);
    assert.equal(row.time.textContent, focal.prompt.display.clock);
    assert.equal(row.children[2].textContent, focal.prompt.display.ccost);
  }

  // Removal, terminal capture failure and a new source epoch all release the bridge.
  for (const release of [frames.removed, frames.failed, frames.replaced]) {
    show(frames.history); show(frames.pending); show(release);
    assert.ok(!ids().includes(target));
  }
  show(frames.history); show(frames.pending);
  capacity(0);
  assert.deepEqual(ids(), []);
  capacity(2);
  assert.ok(!ids().includes(target), 'increasing capacity cannot resurrect an evicted filler');
  show(frames.running);
  capacity(0);
  assert.deepEqual(ids(), [target], 'qualified Running is not limited by filler capacity');
};
