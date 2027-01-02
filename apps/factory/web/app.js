const REFRESH = 3000;
const STATUS = {
  queued: 'Waiting for its turn',
  working: 'Working',
  waiting: 'Needs your decision',
  done: 'Ready for your review',
  failed: 'Stopped: needs your help',
  cancelled: 'Cancelled',
};
const STEP = {
  plan: 'Plan',
  build: 'Build',
  check: 'Checks',
  review: 'Review',
  publish: 'Publish',
  note: 'Your note',
};
const STEP_STATUS = {
  working: 'in progress',
  passed: 'done',
  rejected: 'not good enough',
  question: 'asks you',
  failed: 'broke',
  interrupted: 'interrupted',
};
const NEEDS_YOU = ['waiting', 'failed'];

const view = document.getElementById('view');
const problem = document.getElementById('problem');
let shown = '';

/** Creates an element. Text is never read as HTML, because agents write much of it. */
function el(tag, properties = {}, ...children) {
  const element = Object.assign(document.createElement(tag), properties);
  element.append(...children);
  return element;
}

async function call(path, body) {
  const response = await fetch(
    path,
    body && {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
    },
  );
  const reply = await response.json();
  if (!response.ok) throw new Error(reply.error);
  return reply;
}

function report(error) {
  problem.hidden = !error;
  problem.textContent = error
    ? error instanceof TypeError
      ? 'The factory cannot be reached. Trying again.'
      : error.message
    : '';
}

/** Runs an action once per tap and shows what went wrong. */
async function act(button, action) {
  button.disabled = true;
  try {
    await action();
    report();
  } catch (error) {
    report(error);
  } finally {
    button.disabled = false;
  }
}

function modelField(label, models, key, fallback) {
  const select = el('select', { name: key });
  for (const model of models) select.append(el('option', { value: model.id }, model.label));
  select.value = localStorage.getItem(key) ?? fallback;
  if (!select.value) select.value = fallback;
  select.onchange = () => localStorage.setItem(key, select.value);
  return el('label', {}, label, select);
}

function composer(models) {
  const text = el('textarea', { required: true, name: 'request', maxLength: 50_000 });
  text.value = localStorage.getItem('draft') ?? '';
  text.oninput = () => localStorage.setItem('draft', text.value);
  const lead = modelField('Lead: plans and reviews', models, 'lead', 'claude/opus');
  const builder = modelField('Builder: writes the code', models, 'builder', 'claude/sonnet');
  const send = el('button', { className: 'main' }, 'Start');
  const form = el('form', {}, el('label', {}, 'What should change?', text), lead, builder, send);
  form.onsubmit = (event) => {
    event.preventDefault();
    act(send, async () => {
      const run = await call('/api/runs', Object.fromEntries(new FormData(form)));
      localStorage.removeItem('draft');
      location.hash = `#/runs/${run.id}`;
    });
  };
  return form;
}

function runItem(run) {
  const status = el(
    'span',
    { className: NEEDS_YOU.includes(run.status) ? 'alert' : 'quiet' },
    STATUS[run.status],
  );
  return el('li', {}, el('a', { href: `#/runs/${run.id}` }, el('strong', {}, run.request), status));
}

function renderHome({ runs, models }) {
  const urgent = runs.filter((run) => NEEDS_YOU.includes(run.status));
  const others = runs.filter((run) => !NEEDS_YOU.includes(run.status));
  const list = document.getElementById('runs') ?? el('div', { id: 'runs' });
  list.replaceChildren();
  if (urgent.length) {
    list.append(el('h2', {}, 'Needs you'), el('ul', {}, ...urgent.map(runItem)));
  }
  if (others.length) list.append(el('h2', {}, 'Runs'), el('ul', {}, ...others.map(runItem)));
  // The form stays in place, so a refresh never disturbs typing.
  if (!list.isConnected) view.replaceChildren(el('h1', {}, 'New request'), composer(models), list);
}

function stepItem(run, step, open) {
  const title = `${STEP[step.kind]}: ${step.kind === 'note' ? 'sent' : STEP_STATUS[step.status]}`;
  const details = el('details', { open }, el('summary', {}, title));
  details.dataset.step = step.id;
  details.append(el('p', { className: 'text' }, step.text || 'No result yet.'));
  if (step.kind !== 'note') {
    const link = (name, label) =>
      el('a', { href: `/api/runs/${run.id}/steps/${step.id}/${name}`, target: '_blank' }, label);
    const links = el('p', { className: 'links' }, link('log', 'Full log'));
    if (['plan', 'build', 'review'].includes(step.kind))
      links.append(link('prompt', 'Instructions'));
    details.append(links);
  }
  return el('li', {}, details);
}

function noteForm(run) {
  const text = el('textarea', { required: true, name: 'text', maxLength: 50_000 });
  const send = el('button', { className: 'main' }, 'Send and continue');
  const label = run.status === 'waiting' ? 'Your answer' : 'What should the crew do differently?';
  const form = el('form', {}, el('label', {}, label, text), send);
  form.onsubmit = (event) => {
    event.preventDefault();
    act(send, async () => {
      await call(`/api/runs/${run.id}/note`, { text: text.value });
      await refresh();
    });
  };
  return form;
}

function renderRun({ run, steps }) {
  const open = new Set(
    [...view.querySelectorAll('details[open]')].map((d) => Number(d.dataset.step)),
  );
  const first = !view.querySelector('ol');
  const last = steps.at(-1);
  const parts = [
    el('h1', {}, steps.findLast((step) => step.title)?.title ?? `Request ${run.id}`),
    el(
      'p',
      { className: NEEDS_YOU.includes(run.status) ? 'alert' : 'quiet', role: 'status' },
      STATUS[run.status],
    ),
  ];
  if (run.reason) parts.push(el('p', {}, run.reason));
  if (run.status === 'done') {
    parts.push(el('p', {}, el('a', { href: last.text, target: '_blank' }, 'Review on GitHub')));
  }
  if (run.status === 'waiting') parts.push(el('p', { className: 'text' }, last.text));
  if (NEEDS_YOU.includes(run.status)) parts.push(noteForm(run));
  if (['queued', 'working', 'waiting'].includes(run.status)) {
    const cancel = el('button', { type: 'button' }, 'Cancel run');
    cancel.onclick = () => {
      if (!confirm('Cancel this run? It cannot be continued.')) return;
      act(cancel, async () => {
        await call(`/api/runs/${run.id}/cancel`, {});
        await refresh();
      });
    };
    parts.push(cancel);
  }
  parts.push(
    el('h2', {}, 'Request'),
    el('p', { className: 'text' }, run.request),
    el('h2', {}, 'Steps'),
    el(
      'ol',
      {},
      ...steps.map((step) =>
        stepItem(
          run,
          step,
          open.has(step.id) || (first && step === last && run.status === 'failed'),
        ),
      ),
    ),
  );
  view.replaceChildren(...parts);
}

async function refresh() {
  const page = location.hash;
  const id = /^#\/runs\/(\d+)$/.exec(page)?.[1];
  try {
    const state = await call(id ? `/api/runs/${id}` : '/api/runs');
    if (page !== location.hash) return;
    const current = page + JSON.stringify(state);
    if (current !== shown) {
      if (id) renderRun(state);
      else renderHome(state);
      shown = current;
    }
    if (!problem.textContent || problem.textContent.startsWith('The factory cannot')) report();
  } catch (error) {
    report(error);
  }
}

addEventListener('hashchange', () => {
  view.replaceChildren();
  shown = '';
  report();
  refresh();
  scrollTo(0, 0);
});
document.addEventListener('visibilitychange', () => document.hidden || refresh());
setInterval(() => document.hidden || refresh(), REFRESH);
refresh();
