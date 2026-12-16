#!/usr/bin/env bash
# Check every story of a built Storybook against WCAG 2.1, Levels A and AA, and
# write an HTML report (ucsb-cs156/workflows#120).
#
#   scan.sh <folder of the built Storybook> <folder for the report>
#
# The report is index.html, a page for each story with violations, and summary.json.
#
# MIN_PASSING (default 0) is the percentage of stories that must have no violation,
# from 0 to 100; a value outside of that counts as the nearest end.  A story that
# does not render cannot be checked, and counts as one that does not pass.
#
# Exit status: 0 when the report was written and enough stories pass, 2 when it was
# written and too few do, and 1 when the scan itself failed and there is no report.
#
# Uses the Chrome that is installed (GitHub's runners have it), or the browser that
# PUPPETEER_EXECUTABLE_PATH names.  Needs Node 22.13 or 24.11, or newer, and Python 3.
set -euo pipefail

if [ "$#" -ne 2 ] || [ ! -f "$1/index.json" ]; then
  echo "usage: scan.sh <folder of a built Storybook, with its index.json> <folder for the report>" >&2
  exit 1
fi
here=$(cd "$(dirname "$0")" && pwd)
STORYBOOK_DIR=$(cd "$1" && pwd)
mkdir -p "$2"
REPORT_DIR=$(cd "$2" && pwd)
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') # a free one
STORYBOOK_URL="http://127.0.0.1:${port}"
export STORYBOOK_DIR REPORT_DIR STORYBOOK_URL

if [ -z "${PUPPETEER_EXECUTABLE_PATH:-}" ]; then
  for chrome in google-chrome "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; do
    if PUPPETEER_EXECUTABLE_PATH=$(command -v "${chrome}"); then
      export PUPPETEER_EXECUTABLE_PATH
      break
    fi
  done
fi
if [ ! -d "${here}/node_modules" ]; then
  PUPPETEER_SKIP_DOWNLOAD=true npm ci --prefix "${here}" --no-audit --no-fund
fi

python3 -m http.server "${port}" --bind 127.0.0.1 --directory "${STORYBOOK_DIR}" > /dev/null 2>&1 &
server=$!
trap 'kill "${server}" 2> /dev/null || true' EXIT
curl --silent --fail --output /dev/null --retry 20 --retry-delay 1 --retry-connrefused "${STORYBOOK_URL}/index.json"

# Pa11y CI fails when there is any violation; what counts here is the report.
status=0
"${here}/node_modules/.bin/pa11y-ci" --config "${here}/pa11yci.cjs" || status=$?
if [ ! -f "${REPORT_DIR}/summary.json" ]; then
  echo "::error title=No accessibility report::The scan wrote no report (pa11y-ci ended with status ${status})."
  exit 1
fi
# shellcheck disable=SC2016 # the $ are JavaScript's
node -e '
  const { total, passes } = require(process.argv[1]);
  const minimum = Math.min(100, Math.max(0, Number(process.argv[2]) || 0));
  const result = `${passes} of ${total} stories have no violation that axe can find; the minimum is ${minimum}%.`;
  if (passes * 100 < minimum * total) {
    console.log(`::error title=Too many accessibility violations::${result}`);
    process.exit(2);
  }
  console.log(result);
' "${REPORT_DIR}/summary.json" "${MIN_PASSING:-0}"
