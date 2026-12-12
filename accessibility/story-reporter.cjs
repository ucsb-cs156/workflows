'use strict';

// A reporter for Pa11y CI: the HTML report of pa11y-ci-reporter-html, with
//
//   * the name of each story, in place of its address on the machine that ran the
//     scan, and the stories that need work first;
//   * plain names for the files of the stories: the names that the HTML report
//     gives them keep the spaces and most of the punctuation of the story's name;
//   * a section at the top of index.html that says what was checked and what
//     was not, and lists the rules that were broken: many issues often have one
//     cause.
//
// The same list of rules goes to the summary of the GitHub Actions run, and, with the
// number of stories that passed, to summary.json, which scan.sh and
// python/report_score.py read.

const fs = require('node:fs');
const path = require('node:path');
const htmlReporter = require('pa11y-ci-reporter-html');
const { version: axeVersion } = require('axe-core/package.json');
const { fileNameOf } = require('./stories.cjs');

const isPageError = (issues) => issues.length === 1 && issues[0] instanceof Error;

// The report of Pa11y CI with story names as its keys, sorted: stories that could
// not be checked, then those with the most issues, then the rest by name.  The
// runner's name is the path of axe-runner.cjs; the pages show it, so make it "axe".
const withStoryNames = (report, stories) => {
  const labels = new Map(stories.map(({ url, label }) => [url, label]));
  const weight = (issues) => (isPageError(issues) ? Infinity : issues.length);
  const results = Object.entries(report.results)
    .map(([url, issues]) => [
      labels.get(url) ?? url,
      isPageError(issues) ? issues : issues.map((issue) => ({ ...issue, runner: 'axe' })),
    ])
    .sort(([a, x], [b, y]) => (weight(x) === weight(y) ? a.localeCompare(b) : weight(y) - weight(x)));
  return { ...report, results: Object.fromEntries(results) };
};

// What was found: one entry per rule, the one in the most stories first, and how
// many stories could not be checked.
const summarize = (report) => {
  const rules = new Map();
  let notChecked = 0;
  for (const [story, issues] of Object.entries(report.results)) {
    if (isPageError(issues)) {
      notChecked += 1;
      continue;
    }
    for (const { code, runnerExtras = {} } of issues) {
      if (!rules.has(code)) {
        const { help = code, helpUrl = '', criteria = [] } = runnerExtras;
        rules.set(code, { code, help, helpUrl, criteria, elements: 0, stories: new Set() });
      }
      const rule = rules.get(code);
      rule.elements += 1;
      rule.stories.add(story);
    }
  }
  return {
    total: report.total,
    passes: report.passes,
    notChecked,
    rules: [...rules.values()]
      .map((rule) => ({ ...rule, stories: rule.stories.size }))
      .sort((a, b) => b.stories - a.stories || b.elements - a.elements || a.code.localeCompare(b.code)),
  };
};

const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

const LIMITS =
  'A report without issues does not show that the application conforms to WCAG. Automated checks find only some ' +
  'kinds of problems: a person still has to judge, for example, whether alternative text makes sense, whether ' +
  'everything works with the keyboard alone, and what a screen reader says. A page or a state that has no story ' +
  'is not checked at all, and what axe could not decide is not listed.';

const introHtml = ({ rules, notChecked }) => {
  const rows = rules
    .map(
      (rule) =>
        `<tr><td><a href="${escapeHtml(rule.helpUrl)}">${escapeHtml(rule.help)}</a> (${escapeHtml(rule.code)})</td>` +
        `<td>${rule.criteria.join(', ')}</td><td>${rule.stories}</td><td>${rule.elements}</td></tr>`,
    )
    .join('\n');
  const table = rules.length
    ? `<h2>Rules that were broken</h2>
<table><thead><tr><th scope="col">Rule</th><th scope="col">WCAG criteria</th><th scope="col">Stories</th><th scope="col">Elements</th></tr></thead>
<tbody>
${rows}
</tbody></table>`
    : '<p><strong>No violations were found.</strong></p>';
  const errors = notChecked
    ? `<p><strong>${notChecked} of the stories could not be checked</strong>, because they did not render in time. They are first in the list below.</p>`
    : '';
  return `<style>
.about { margin: 1rem auto; max-inline-size: 60rem; text-align: start; }
.about h2 { font-weight: bold; margin-block: 1rem 0.5rem; }
.about p { margin-block-end: 0.75rem; }
.about table { border-collapse: collapse; }
.about th, .about td { border: 1px solid #767676; padding: 0.3rem 0.6rem; text-align: start; }
</style>
<section class="about" aria-label="About this report">
<p>Every story in this project's Storybook, checked against the rules of <a href="https://www.w3.org/TR/WCAG21/">WCAG 2.1</a>, Levels A and AA, that axe-core ${escapeHtml(axeVersion)} can test. WCAG 2.1 AA is the standard that <a href="https://digitalaccessibility.ucop.edu/frequently-asked-questions/index.html">UC policy</a> requires. Each "page" below is one story.</p>
<p>${LIMITS}</p>
${errors}
${table}
</section>
`;
};

// In front of the filter buttons, which come right before the list of stories.
const FILTER = '<div class="filter">';
const addIntro = (html, summary) => {
  if (!html.includes(FILTER)) {
    throw new Error(`index.html has no ${FILTER}: did pa11y-ci-reporter-html change its template?`);
  }
  return html.replace(FILTER, () => introHtml(summary) + FILTER);
};

// Give the page of each story its plain name, and return index.html with the new links.
const renamePages = (html, folder) => {
  const characters = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#x27;': "'", '&#x60;': '`', '&#x3D;': '=' };
  return html.replace(/(<a class="page-link" href=")([^"]*)(">)([^<]*)/g, (_, before, href, after, label) => {
    const text = (escaped) => escaped.replace(/&(?:amp|lt|gt|quot|#x27|#x60|#x3D);/g, (c) => characters[c]);
    const name = fileNameOf(text(label));
    fs.renameSync(path.join(folder, text(href)), path.join(folder, name));
    return before + name + after + label;
  });
};

const markdown = ({ total, passes, notChecked, rules }) => {
  const cell = (text) => String(text).replace(/[|<>]/g, (c) => `\\${c}`);
  const lines = [
    '# Accessibility: WCAG 2.1, Levels A and AA',
    '',
    `**${passes} of ${total} stories have no violation that axe-core ${axeVersion} can find.**`,
    '',
  ];
  if (notChecked) lines.push(`${notChecked} of the stories could not be checked, because they did not render in time.`, '');
  if (rules.length) {
    lines.push('| Rule | WCAG criteria | Stories | Elements |', '|---|---|--:|--:|');
    for (const r of rules) {
      lines.push(`| [${cell(r.help)}](${r.helpUrl}) (\`${r.code}\`) | ${r.criteria.join(', ')} | ${r.stories} | ${r.elements} |`);
    }
    lines.push('');
  }
  lines.push(LIMITS, '');
  return lines.join('\n');
};

const reporter = ({ destination, stories }) => {
  const html = htmlReporter({ destination });
  return {
    async afterAll(report) {
      const named = withStoryNames(report, stories);
      const summary = summarize(named);
      await html.afterAll(named);
      const index = path.join(destination, 'index.html');
      const page = renamePages(fs.readFileSync(index, 'utf8'), destination);
      fs.writeFileSync(index, addIntro(page, summary));
      fs.writeFileSync(path.join(destination, 'summary.json'), `${JSON.stringify(summary, null, 2)}\n`);
      const text = markdown(summary);
      if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, text);
      console.log(`\n${text}`);
    },
  };
};

module.exports = Object.assign(reporter, { addIntro, markdown, renamePages, summarize, withStoryNames });
