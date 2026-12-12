'use strict';

// Pa11y CI's configuration: every story of the Storybook in STORYBOOK_DIR, which
// scan.sh serves at STORYBOOK_URL.  The report goes to REPORT_DIR.

const fs = require('node:fs');
const path = require('node:path');
const { storiesOf } = require('./stories.cjs');

const { STORYBOOK_DIR, STORYBOOK_URL, REPORT_DIR } = process.env;
const index = JSON.parse(fs.readFileSync(path.join(STORYBOOK_DIR, 'index.json'), 'utf8'));
const stories = storiesOf(index, STORYBOOK_URL);

module.exports = {
  defaults: {
    runners: [path.join(__dirname, 'axe-runner.cjs')], // this decides what is checked

    // Storybook gives the body this class when it shows a story.  A story that
    // does not render never gets it, and is listed in the report as a page error.
    actions: ['wait for element body.sb-show-main to be added'],
    wait: 300, // ms, for what a story does right after it is shown
    timeout: 30000, // ms, for one story
    viewport: { width: 1200, height: 900 },

    // Four stories at a time, in one browser context.  With a context for each
    // story (Pa11y CI's default), stories fail with "Target.closeTarget" errors and
    // timeouts as soon as two of them run at a time.
    concurrency: 4,
    useIncognitoBrowserContext: false,

    chromeLaunchConfig: {
      // Text in the middle of fading in has too little contrast for a moment.
      args: ['--force-prefers-reduced-motion'],
    },
    reporters: [[path.join(__dirname, 'story-reporter.cjs'), { destination: REPORT_DIR, stories }]],
  },
  urls: stories.map((story) => story.url),
};
