'use strict';

// Runs scan.sh, with a real Chrome, on the small stand-in for a Storybook in
// test/storybook.  Takes about 35 seconds: one story never renders, and the scan
// waits 30 seconds for it.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const scan = path.join(__dirname, '..', 'scan.sh');
const storybook = path.join(__dirname, 'storybook');
const temporary = (t) => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'accessibility-'));
  t.after(() => fs.rmSync(folder, { recursive: true }));
  return folder;
};
const run = (from, to, env = {}) =>
  spawnSync(scan, [from, to], { encoding: 'utf8', env: { ...process.env, GITHUB_STEP_SUMMARY: '', ...env } });

// The stand-in, with only these stories
const only = (folder, ...names) => {
  const copy = path.join(folder, 'storybook');
  fs.cpSync(storybook, copy, { recursive: true });
  const index = JSON.parse(fs.readFileSync(path.join(copy, 'index.json'), 'utf8'));
  index.entries = Object.fromEntries(names.map((name) => [name, index.entries[`pages-home--${name}`]]));
  fs.writeFileSync(path.join(copy, 'index.json'), JSON.stringify(index));
  return copy;
};

test('a Storybook with violations', (t) => {
  const folder = temporary(t);
  const to = path.join(folder, 'report');
  const summary = path.join(folder, 'summary.md');
  // without a minimum, violations do not fail the scan
  const { status, stdout, stderr } = run(storybook, to, { GITHUB_STEP_SUMMARY: summary });
  assert.equal(status, 0, stdout + stderr);
  assert.match(stdout, /3 of 7 stories have no violation that axe can find; the minimum is 0%/);

  const index = fs.readFileSync(path.join(to, 'index.html'), 'utf8');
  // clean, best practice only, and undecided pass; the story that does not render does not
  assert.match(index, /Summary: 7 pages \(3 passed \/ 4\s+failed\), 4 accessibility issues/);
  assert.match(index, /1 of the stories could not be checked/);
  assert.doesNotMatch(index, /127\.0\.0\.1/);

  const order = [...index.matchAll(/class="page-link"[^>]*>([^<]*)</g)].map((m) => m[1]);
  assert.deepEqual(order, [
    'Pages/Home: Broken',
    'Pages/Home: Contrast &lt;b&gt;',
    'Pages/Home: Minor Impact',
    'Pages/Home: No Label',
    'Pages/Home: Best Practice Only',
    'Pages/Home: Clean',
    'Pages/Home: Undecided',
  ]);

  // each story with violations has a page, which the index links to
  const links = [...index.matchAll(/class="page-link" href="([^"]*)"/g)].map((m) => m[1]);
  assert.deepEqual(links, ['pages-home-contrast-b.html', 'pages-home-minor-impact.html', 'pages-home-no-label.html']);
  assert.deepEqual(fs.readdirSync(to).sort(), ['index.html', ...links, 'summary.json']);
  for (const link of links) {
    assert.match(fs.readFileSync(path.join(to, link), 'utf8'), /axe: (aria-deprecated-role|color-contrast|label)/);
  }

  const rows = fs.readFileSync(summary, 'utf8').split('\n').filter((line) => line.includes('](https://dequeuniversity'));
  assert.deepEqual(
    rows.map((row) => /\(`([a-z-]+)`\) \| (.*) \|$/.exec(row).slice(1).join(' | ')),
    ['color-contrast | 1.4.3 | 1 | 2', 'aria-deprecated-role | 4.1.2 | 1 | 1', 'label | 4.1.2 | 1 | 1'],
  );
});

test('a Storybook without violations', (t) => {
  const folder = temporary(t);
  // more than 100 counts as 100
  const { status, stdout, stderr } = run(only(folder, 'clean'), path.join(folder, 'report'), { MIN_PASSING: '250' });
  assert.equal(status, 0, stdout + stderr);
  assert.match(stdout, /1 of 1 stories have no violation that axe can find; the minimum is 100%/);
  assert.match(fs.readFileSync(path.join(folder, 'report', 'index.html'), 'utf8'), /No violations were found/);
});

test('a minimum', (t) => {
  const folder = temporary(t);
  const to = path.join(folder, 'report');
  const two = only(folder, 'clean', 'contrast');
  assert.equal(run(two, to, { MIN_PASSING: '50' }).status, 0);
  const { status, stdout } = run(two, to, { MIN_PASSING: '50.5' });
  assert.equal(status, 2);
  assert.match(stdout, /::error title=Too many accessibility violations::1 of 2 stories/);
  assert.ok(fs.existsSync(path.join(to, 'index.html'))); // the report is there all the same
});

test('a folder that is not a Storybook', (t) => {
  const folder = temporary(t);
  const { status, stderr } = run(folder, path.join(folder, 'report'));
  assert.equal(status, 1);
  assert.match(stderr, /usage/);
  assert.ok(!fs.existsSync(path.join(folder, 'report')));
});
