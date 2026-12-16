'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { fileNameOf, storiesOf } = require('../stories.cjs');
const { addIntro, markdown, renamePages, summarize, withStoryNames } = require('../story-reporter.cjs');

const issue = (code, criteria) => ({
  code,
  runner: '/somewhere/axe-runner.cjs',
  type: 'error',
  runnerExtras: { help: `Help for ${code}`, helpUrl: `https://example.org/${code}`, criteria },
});
const stories = ['Clean', 'Few', 'Many', 'Broken'].map((label) => ({ label, url: `http://x/${label}` }));
const report = {
  total: 4,
  passes: 1,
  errors: 4,
  results: {
    'http://x/Few': [issue('label', ['4.1.2'])],
    'http://x/Clean': [],
    'http://x/Many': [issue('label', ['4.1.2']), issue('color-contrast', ['1.4.3']), issue('color-contrast', ['1.4.3'])],
    'http://x/Broken': [new Error('Timed out')],
  },
};

test('stories are named, and documentation pages are left out', () => {
  const index = {
    entries: {
      a: { type: 'story', id: 'a--b', title: 'Pages/A', name: 'B' },
      d: { type: 'docs', id: 'a--docs', title: 'Pages/A', name: 'Docs' },
    },
  };
  assert.deepEqual(storiesOf(index, 'http://x'), [
    { label: 'Pages/A: B', url: 'http://x/iframe.html?id=a--b&viewMode=story' },
  ]);
});

test('stories whose files would have the same name get their id added', () => {
  const entry = (id, name) => [id, { type: 'story', id, title: 'A', name }];
  const index = { entries: Object.fromEntries([entry('a--1', 'x y'), entry('a--2', 'X/Y?'), entry('a--3', 'z')]) };
  assert.deepEqual(storiesOf(index, '').map((s) => s.label), ['A: x y', 'A: X/Y? (a--2)', 'A: z']);
});

test('the page of a story gets a plain file name, whatever is in the name of the story', (t) => {
  assert.equal(fileNameOf('Pages/Home: "Why?" <b> & 100%'), 'pages-home-why-b-100.html');
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'accessibility-'));
  t.after(() => fs.rmSync(folder, { recursive: true }));
  fs.writeFileSync(path.join(folder, `A- it's <b> & "c"=d?.html`), 'page');
  const html = renamePages(
    '<a class="page-link" href="A- it&#x27;s &lt;b&gt; &amp; &quot;c&quot;&#x3D;d?.html">A: it&#x27;s &lt;b&gt; &amp; &quot;c&quot;&#x3D;d?</a>',
    folder,
  );
  assert.deepEqual(fs.readdirSync(folder), ['a-it-s-b-c-d.html']);
  assert.match(html, /^<a class="page-link" href="a-it-s-b-c-d\.html">A: it&#x27;s/);
});

test('the stories that need work come first, by name', () => {
  const named = withStoryNames(report, stories);
  assert.deepEqual(Object.keys(named.results), ['Broken', 'Many', 'Few', 'Clean']);
  assert.equal(named.results.Few[0].runner, 'axe');
  assert.ok(named.results.Broken[0] instanceof Error); // or the HTML report takes it for an issue
  assert.equal(named.total, 4);
});

test('the summary has one entry per rule, with stories and elements', () => {
  const { rules, notChecked, passes } = summarize(withStoryNames(report, stories));
  assert.equal(notChecked, 1);
  assert.equal(passes, 1);
  assert.deepEqual(
    rules.map((r) => [r.code, r.criteria.join(), r.stories, r.elements]),
    [['label', '4.1.2', 2, 2], ['color-contrast', '1.4.3', 1, 2]],
  );
});

test('the job summary', () => {
  const text = markdown(summarize(withStoryNames(report, stories)));
  assert.match(text, /\*\*1 of 4 stories have no violation/);
  assert.match(text, /1 of the stories could not be checked/);
  assert.match(text, /\| \[Help for label\]\(https:\/\/example\.org\/label\) \(`label`\) \| 4\.1\.2 \| 2 \| 2 \|/);
});

test('the introduction goes in front of the list, and is escaped', () => {
  const rules = [{ code: 'x', help: '<b> & "c" $& $1', helpUrl: 'https://e/?a&b', criteria: ['1.1.1'], stories: 1, elements: 2 }];
  const html = addIntro('<h2>Summary</h2><div class="filter"></div>', { rules, notChecked: 0 });
  assert.match(html, /^<h2>Summary<\/h2><style>[\s\S]*<\/section>\n<div class="filter">/);
  assert.ok(html.includes('&lt;b&gt; &amp; &quot;c&quot; $&amp; $1'));
  assert.doesNotMatch(html, /could not be checked/);
});

test('a report without violations says so, and still names its limits', () => {
  const html = addIntro('<div class="filter"></div>', { rules: [], notChecked: 0 });
  assert.match(html, /No violations were found/);
  assert.match(html, /does not show that the application conforms/);
});

test('a template without the place for the introduction is an error, not a silent omission', () => {
  assert.throws(() => addIntro('<p>new template</p>', { rules: [], notChecked: 0 }), /template/);
});
