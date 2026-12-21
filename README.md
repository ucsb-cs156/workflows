# workflows
Reusable workflows for ucsb-cs156 projects

Each workflow starts with a comment showing an example invocation.

* `01-gh-pages-pr-table.yml` and the `docs-index/` folder: the index page of a repo's GitHub
  Pages site, with the tables of reports for main and for each open pull request. The page is the
  `docs-index/` folder of this repository, one copy for every project repo: workflow `01` (and
  part 2 of the rebuild, `04`) copies it to the caller's `gh-pages` branch and adds the repo's name
  and its open pull requests to `_config.yml`. So a change to the page is one pull request here,
  and it reaches each site the next time workflow `01` runs there; a `frontend/docs-index` folder
  in a project repo is no longer read. `125-test-docs-index-page.yml` renders the page the way
  GitHub Pages does and checks its tables. To try a changed page on one site before merging, call
  `01` from a branch of that repo with `@<branch of this repo>` instead of `@main`.
  The page says when it was published (the time of the GitHub Pages build, in Pacific time).
  Its section "Status of main" has live badges: from shields.io, the checks of the newest commit
  on main, the last commit, the number of open pull requests and the commits per week; and, in a
  list that opens on a click, GitHub's badge for the last run on main of each workflow that runs
  on pushes to main. Workflows `01` and `04` read that list from the caller's main branch with
  `python/main_workflows.py` (tests in `python/test_main_workflows.py`) and add it to `_config.yml`
  as `main_workflows`. Above the report tables of the open pull requests, the table "Status of pull
  requests" has live shields.io badges for each one: its state (draft, open, merged, rejected), the
  checks of its head commit, how many commits of main its branch does not have, and when it was
  last updated. For that, the pull request list of `01` and `04` includes `headRefOid` and
  `isCrossRepository`. After the open pull requests, "Recently Closed Pull Requests" lists those
  closed in the last `PRUNE_GRACE_DAYS` days (also an input of `04`, default 7) whose reports are
  still on the site, with links to those reports; once `01` has removed a pull request's folder,
  it is no longer listed.
  Next to the page, `01` and `04` publish `main.json`, the newest commit on main as of that run,
  for example `{"repo": "ucsb-cs156-f26/proj-courses-f26-01", "sha": "05034b2…", "published":
  "2026-12-04T23:40:12Z"}`, at `https://<org>.github.io/<repo>/main.json`. The overview page of a
  course organization (#97, ucsb-cs156-f26/ucsb-cs156-f26.github.io) reads its "main SHA" column
  from there: the same origin, so no CORS and none of the GitHub API's rate limit. When main
  cannot be fetched, the file is left as it was (#116).
  `01` also looks at the `prs/<number>/` folders on `gh-pages`, where the
  reports of each pull request are, and removes those whose pull request has been closed for at
  least `PRUNE_GRACE_DAYS` days (default 7), at most `PRUNE_MAX` (default 50) per run, in the
  commit that publishes the page. `PRUNE_CLOSED_PRS` selects `on` (the default), `dry-run` (only list in the job summary
  what would be removed) or `off`; a repo that wants to keep the folders passes one of the last
  two in its wrapper. A removed folder stays in the history of `gh-pages`. `python/gh_pages_prune.py`
  finds the folders that can go, in the job that can only read the repository, and `05` removes them (tests in
  `python/test_gh_pages_prune.py`, and `126-test-gh-pages-prune.yml` against scratch branches).
  The page can also show how the run behind a report ended: a ✅ or a ❌ after the link, or
  "N/A ❌" when the run failed before it wrote a report. It knows this from a file named
  `report-result.json` that a workflow puts into the report's folder (for example
  `prs/<N>/stryker/`), so that it is published by the same commit as the report. The file starts
  with a short YAML header, `report_result: passed` or `failed` and `report_written: true` or
  `false`; Jekyll reads the header, and publishes the rest of the file, one line of JSON. A report
  folder without the file gets no mark. A workflow for another report needs the same step, and no
  change to the page. The header can also have `report_score:`, the report's main number (for
  example 99.5), which the page shows before the mark: "stryker 99.5% ❌". The step reads it with
  `python/report_score.py` (tests in `python/test_report_score.py`): instruction coverage for
  JaCoCo, mutation coverage for Pitest, statement coverage for frontend coverage, and the mutation
  score for Stryker, rounded to one decimal but never up to 100. A step just before it checks out
  the `python` folder of this repo; if that fails, there is no score and nothing else changes.
  These write the file:
  * Stryker: `33`, `34` and the two Stryker jobs of the rebuild, `02`.
  * Pitest: `13`, `14` and the two Pitest jobs of the rebuild. Here the file is also written when
    Pitest did not run because an earlier step failed, so that an older report, with its older
    mark, does not stay on the site. `128-test-report-result-step.yml` runs this form of the step
    by itself, and checks that its copies in the workflows do not differ.
  * Frontend coverage: `32` and the two coverage jobs of the rebuild, with the same step. A page
    that is not a coverage report (a placeholder) does not count as a report. In `32` such a run
    fails, and shows "N/A ❌"; in the rebuild it gets no mark.
  * JaCoCo: `12` and the two JaCoCo jobs of the rebuild, with the same step. "Passed" is the whole
    of `mvn test jacoco:report verify`, so a ❌ can also mean a failing test or another check of
    `verify`. Workflow `12` now publishes the result also when a build left no report.
* `02-gh-pages-rebuild.yml` and `04-gh-pages-rebuild-part-2.yml`: rebuild a repo's whole GitHub
  Pages site, started by hand. Part 1 (`02`) builds every report for main and for each open pull
  request and uploads each one as an artifact; it does not write to `gh-pages`. Part 2 (`04`),
  called next by the same wrapper, publishes the artifacts of that run together with the index
  page, in one commit. A report that was not built is not published, and is listed in a warning
  and in the job summary; if nothing was built, part 2 fails and leaves the site as it is. With
  `RESET_GH_PAGES: true`, part 2's commit also removes everything that the run did not build.
  Chromatic is not run unless the caller passes `CHROMATIC: main` or `CHROMATIC: all` (main and
  each open pull request), because it can cost snapshots; part 2 keeps the Chromatic pages that
  workflows 53 and 55 have already published. The Storybooks of `52` and `54` are part of the
  rebuild for each branch that has the wrapper of those workflows. The
  wrapper should call part 2 with `if: ${{ !cancelled() }}`, so that one failed or timed-out build
  does not keep the other reports from being published (example at the top of `02`).
  `123-test-gh-pages-rebuild.yml` tests part 2 against scratch branches of this repo.
* `05-gh-pages-publish.yml`: publishes a report, or the index page, to a repo's GitHub Pages site.
  It is the only workflow here that writes to `gh-pages` (#50). It is called by the other workflows
  here as their last job, not by project repos. Publishes of a repo wait in one
  queue, so they do not collide, and the job that builds and tests needs only read access, because
  it no longer writes to `gh-pages` itself. It also writes a summary for students at the end of the
  run: where the report is, what it shows, and how the workflows work together. `01`, `04`, `12`, `13`,
  `14`, `32`, `33`, `34`, `37`, `38`, `52` to `56` and `58` use it. The header of the file shows how to
  call it.
  The work is done by `python/gh_pages_publish.py` (tests in `python/test_gh_pages_publish.py`), which
  adds the report without downloading the site. `122-test-gh-pages-deploy-contention.yml` tests it
  with many publishers at once, some of them outside of the queue.
* `08-rerun-pr-checks.yml`: started by hand in this repository. Given the URL of a pull request
  in any course repository (`ucsb-cs156` or `ucsb-cs156-*`), it re-runs all jobs of that pull
  request's finished workflow runs, so that they pick up the current `@main` of the reusable
  workflows here; runs still in progress are left alone, and `00 - All Checks Pass` goes last.
  Inputs choose all finished runs or only the failed ones, a pattern of workflows to skip
  (`chromatic` by default, because of its cost), and a dry run that only lists what would be
  re-run. It needs the `PAT` secret. The header of the file lists what to know before using it;
  the rules are in `python/rerun_pr_checks.py` (tests in `python/test_rerun_pr_checks.py`).
* `124-smoke-test-gh-pages-sites.yml` and `127-smoke-test-gh-pages-site-by-url.yml`: started by
  hand in this repository. A smoke test of a published GitHub Pages site: it follows every report
  link on the index page (the row for main and the rows of the open pull requests) and checks that
  the page behind it is of the kind the link promises, for example that a `coverage` link leads to
  a coverage report and not to a placeholder or a "not found" page. It does not read what a report
  says. `124` has a dropdown: one of the eight project repos of `ucsb-cs156`, or `ALL` (one job
  per site). `127` takes the address of any course site, for example a team's
  `https://ucsb-cs156-f26.github.io/proj-courses-f26-01`; addresses outside `ucsb-cs156` and
  `ucsb-cs156-*` are refused. Both need no token and change nothing. The job summary lists each
  link that is not right, with what was expected and what was found. The rules are in
  `python/gh_pages_smoke_test.py` (tests in `python/test_gh_pages_smoke_test.py`, with saved
  pages in `python/fixtures/gh_pages_smoke_test/`); a new kind of report needs an entry in `KINDS`
  there.
* `130-running-times-report.yml`: every day, and when started by hand in this repository, makes the
  report at <https://ucsb-cs156.github.io/workflows/>: for `12`, `13`, `14`, `32`, `33`, `34` and
  `41` in each of the eight project repos of `ucsb-cs156`, the time limit here and in the repo, and
  the shortest, longest and average running time of the last 30 days (#146). Use it to choose a
  `TIMEOUT`, or to see which workflow has become slow. It reads public data only and changes
  nothing in the project repos. On a pull request that changes it, the page is an artifact of the
  run and is not published. What counts as a run, and as its running time, is at the top of
  `python/running_times.py` (tests in `python/test_running_times.py`).
* `32-frontend-coverage.yml`: runs `npm test` in `frontend/` (Vitest) and publishes
  `frontend/coverage` to the repo's GitHub Pages site (`coverage/` for main, `prs/<N>/coverage/`
  for PRs). After `npm test` passes, a step fails the job when `frontend/coverage/index.html` does
  not exist or does not contain `Code coverage report for` (the marker that the smoke test, `124`
  and `127`, looks for); the usual causes are coverage turned off in the Vitest configuration, or
  no `html` reporter. In that case the page is not published: it is shown in the log of the run,
  and what is published is the `report-result.json` of the run alone, so the index page shows
  "N/A ❌" for it and an older report does not stay on the site. When `npm test` itself fails,
  the check is skipped and the later steps behave as before.
* `37-frontend-storybook-coverage.yml`: reports which React components and pages under
  `frontend/src/main` have no matching story under `frontend/src/stories` (one-to-one directory
  mirroring convention), as a table in the job summary of each run, and publishes an HTML copy to
  the repo's GitHub Pages site (`storybook-coverage/` for main, `prs/<N>/storybook-coverage/` for
  PRs; the caller must grant `contents: write`). Workflows `02`/`04` produce and publish the same
  report when the whole gh-pages site is rebuilt. Report-only by default; pass `min_coverage`
  (a percentage from 0 to 100; below 0 counts as 0, above 100 as 100) to make it fail when fewer
  components than that have a story. The report is published either way.
  `FAIL_ON_MISSING_STORIES: true` still works and means the same as `min_coverage: 100`. A
  repo that sets `min_coverage` should pass the same number to `02` as `STORYBOOK_MIN_COVERAGE`,
  so that a rebuild marks the reports the same way. The run's `report-result.json` gives the index
  page its ✅ or ❌ and the coverage as a whole percent (#114). The work is done by
  `python/storybook_coverage.py` (tests in `python/test_storybook_coverage.py`, run by
  `121-python-unit-tests.yml`).
* `38-frontend-accessibility.yml`: builds the Storybook in `frontend/` and checks every story
  against the rules of [WCAG 2.1](https://www.w3.org/TR/WCAG21/), Levels A and AA, that can be
  tested automatically; that is the level that
  [UC policy](https://digitalaccessibility.ucop.edu/frequently-asked-questions/index.html) requires.
  It uses only free and open source tools (axe-core, Pa11y CI and pa11y-ci-reporter-html), and
  needs no server, login or token. The report of the violations goes to the repo's GitHub Pages
  site (`accessibility/` for main, `prs/<N>/accessibility/` for PRs; the caller must grant
  `contents: write`), and a table of the rules that were broken to the job summary. Report-only by
  default; pass `min_passing` (a percentage, like `min_coverage` of `37`) to make it fail when
  fewer stories than that are free of violations. A repo that sets `min_passing` should pass the
  same number to `02` as `ACCESSIBILITY_MIN_PASSING`. The index page has an Accessibility column
  once a site has such a report (#120). A clean report is not proof of conformance: automated
  checks find only some kinds of problems, and only in pages and components that have a story. The
  scan is in `accessibility/` (tests in `accessibility/test`, run by
  `129-test-accessibility-scan.yml`); to run it on your own computer, with Chrome and a Storybook
  that you built: `accessibility/scan.sh <folder of the built Storybook> <folder for the report>`.
* `33-frontend-pr-mutation-testing.yml`: runs Stryker on the frontend source files that a pull
  request changed (JavaScript and TypeScript under `frontend/src/main`, plus the source files of
  changed tests) and publishes the report to `prs/<N>/stryker/` on the repo's GitHub Pages site,
  with a `report-result.json` that tells the index page whether the run passed (see `01` above).
  Which files are mutated is decided by `python/stryker_changed_files.py` (tests in
  `python/test_stryker_changed_files.py`).
* `34-frontend-main-mutation-testing.yml`: runs Stryker on main with `--incremental`, starting from
  the results of the newest finished run on main (passed or failed), so that a push only re-tests
  what it changed; publishes the report to `stryker/`.
* `40-check-production-build.yml`: builds the application the way Dokku does, with
  `PRODUCTION=true`, so that the frontend goes into the jar. If it fails, so will a deployment.
* `41-integration.yml`: runs the integration tests, including those that drive a browser with
  Playwright. The variable `PLAYWRIGHT_RUNS_ON` of the calling repo or its organization can pin the
  runner. `proj-ta-apply` runs its tests in shards, with a local copy of this workflow.
* `46-tag-docker-image.yml`: builds the Docker image of the calling repo and publishes it to the
  GitHub Container registry, tagged with the commit and with the branch or the pull request. The
  wrapper for pushes to main, `48-tag-docker-image-main.yml`, passes `CACHE: registry`, and deploys
  the image (the output `image`) in a second job.
* `52-storybook-main-branch.yml` and `54-storybook-pr.yml`: build the Storybook in `frontend/` and
  publish it to the repo's GitHub Pages site (`storybook/` for main, `prs/<N>/storybook/` for PRs;
  the caller must grant `contents: write`). This costs nothing and needs no token, so it runs on
  every push. Before a project adds the wrappers, its stories must work in a subfolder of a site:
  the comment at the top of `52` says what to change in `frontend/.storybook/preview.jsx`. Once a
  site has such a Storybook, the index page has a column for it (#119).
* `53-chromatic-main-branch.yml` and `55-chromatic-pr.yml`: run [Chromatic](https://www.chromatic.com/)
  on the Storybook in `frontend/` (`53` for pushes to main; `55` for a pull request, started by hand
  on its branch when it is ready for code review, see #119) and publish a
  redirect page to the repo's GitHub Pages site (`chromatic/` for main, `prs/<N>/chromatic/` for
  PRs). The caller passes the `CHROMATIC_PROJECT_TOKEN` secret and must grant `contents: write`.
  Chromatic bills per snapshot, so both use TurboSnap by default: only the stories that a change
  can affect are captured. The caller can pass `FULL_BUILD: true` (usually from a checkbox on its
  manual-run form) to capture every story, and `EXTERNALS`, a list of globs for files that no
  story imports but that change how stories render (default `frontend/public/**`).
  `FORCE_REBUILD: true` (from a "Force rebuild" checkbox) makes Chromatic build a commit again
  that it has already built, with TurboSnap left on; Chromatic turns TurboSnap off for such a
  rebuild, so it can capture every story. A run of `55` publishes to the folder of the open
  pull request of the branch it was started on, and gives that pull request the label "Chromatic
  Has Run"; its wrapper grants `pull-requests: write` for that. Started on main, it stops with an
  error before Chromatic runs. The label says that Chromatic has run at least once, not that it has
  run on the newest commit. A wrapper that still has a `pull_request` trigger and grants only
  `pull-requests: read` keeps working, without the label.
  When no story is affected, Chromatic makes no build, and the published pages are left as they
  are. If the site then has no pages for main or for the pull request, or pages that lead nowhere,
  fallback pages are published: one forwards to the latest Storybook that Chromatic has for main
  (`https://<branch>--<app id>.chromatic.com`), the other to the build whose results Chromatic
  carried over. The app id comes from the diagnostics file that Chromatic writes in the run, not from
  `frontend/chromatic.config.json`, because a repo that was made from another one has that other
  repo's file.
  These replace the local copies of the two workflows that each project repo used to carry.
* `96-copy-labels.yml`: copies the labels of `ucsb-cs156/labelmaker` to the calling repo.
* `99-copy-issues.yml`: copies issues from a project's repo to the repo of a team: all open issues
  with the label of the quarter (wrapper `99`), or one issue by number (wrapper `98`). Their open
  sub-issues are copied too, and become sub-issues of the copied parent. The project
  is worked out from the name of the team's repo, so the wrappers are the same in every project.
  Issues that the team's repo already has are left out, so it can be run again. The work is done by
  `python/copy_issues.py` (tests in `python/test_copy_issues.py`).
* `110-release-autograder.yml`: builds the Gradescope `<assignment>-Autograder-<tag>.zip` of an
  autograder repository (jpa00, jpa01, jpa02, jpa03, team01, team02, ...) and attaches it to the
  GitHub release for the pushed tag.
* `82-kanban-slack-update.yml`: **superseded (October 2026)**. Posted a table of Kanban board
  issue counts (by column and assignee) to the team's Slack channel when called from a wrapper
  in each team01/team02 repo. The summary now runs once, centrally, from the term's
  `membership-scripts` repo (workflow 82 there, `kanban_slack_update.py`), so the wrappers are
  being removed; this file is kept for one quarter and will then be deleted. See
  <https://ucsb-cs156.github.io/topics/github_actions/workflow_82.html>.
