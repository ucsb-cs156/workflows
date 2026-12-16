'use strict';

// The name of the file with a story's issues, e.g. "pages-homepage-logged-in.html":
// only characters that are fine in a file name, in an address, and for
// actions/upload-artifact, which refuses a file with any of " : < > | * ? in its name.
const fileNameOf = (label) => `${label.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')}.html`;

// The stories in the index.json of a built Storybook, as {url, label}, e.g.
// "Pages/HomePage: Logged In".  Documentation pages are left out.
const storiesOf = (index, baseUrl) => {
  const seen = new Set(['index.html']);
  return Object.values(index.entries)
    .filter((entry) => entry.type === 'story')
    .map(({ id, title, name }) => {
      // Two stories that would share a file get their id added.
      const label = `${title}: ${name}`;
      const unique = seen.has(fileNameOf(label)) ? `${label} (${id})` : label;
      seen.add(fileNameOf(unique));
      return { label: unique, url: `${baseUrl}/iframe.html?id=${encodeURIComponent(id)}&viewMode=story` };
    });
};

module.exports = { fileNameOf, storiesOf };
