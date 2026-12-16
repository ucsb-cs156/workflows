'use strict';

// A runner for Pa11y (https://github.com/pa11y/pa11y#runners): axe-core with
// exactly its rules for WCAG 2.0 and 2.1, Levels A and AA (WCAG 2.1 contains all of
// WCAG 2.0), returning exactly the violations.
//
// Pa11y has an axe runner of its own, but it is not a check against WCAG: it adds
// axe's "best-practice" rules, counts what axe could not decide ("needs review") as
// errors, and by default hides violations of rules that axe gives a moderate or minor
// impact, some of which are WCAG rules.

const run = async () => {
  // Pa11y sends the text of this function to the page, so it can use nothing that is
  // defined outside of it.
  const { violations } = await window.axe.run(window.document, {
    runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] },
    resultTypes: ['violations'],
    elementRef: true,
  });
  return violations.flatMap(({ id, tags, description, help, helpUrl, impact, nodes }) =>
    nodes.map(({ element }) => ({
      code: id,
      element,
      message: `${help} (${helpUrl})`,
      type: 'error',
      runnerExtras: {
        description,
        help,
        helpUrl,
        impact,
        // The success criteria, e.g. "1.4.3": axe has them as tags, such as wcag143
        criteria: tags
          .map((tag) => /^wcag(\d)(\d)(\d+)$/.exec(tag))
          .filter(Boolean)
          .map(([, ...numbers]) => numbers.join('.')),
      },
    })),
  );
};

module.exports = {
  run,
  scripts: [require.resolve('axe-core/axe.min.js')],
  supports: '^10.0.0',
};
