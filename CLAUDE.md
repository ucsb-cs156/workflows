# ucsb-cs156/workflows

Reusable GitHub Actions workflows for the course projects of UCSB CMPSC 156.
[README.md](README.md) says what each workflow does.

## Client repos

These repositories use the workflows here. This is the list to go through when a
change needs a change in each client, such as a new wrapper, or when you look for
something in "all the client repos":

- <https://github.com/ucsb-cs156/proj-citelines>
- <https://github.com/ucsb-cs156/proj-courses>
- <https://github.com/ucsb-cs156/proj-dining>
- <https://github.com/ucsb-cs156/proj-dining-caching-proxy>
- <https://github.com/ucsb-cs156/proj-frontiers>
- <https://github.com/ucsb-cs156/proj-happycows>
- <https://github.com/ucsb-cs156/proj-scaffold>
- <https://github.com/ucsb-cs156/proj-ta-apply>

Each client has thin wrappers in its `.github/workflows` that call a workflow here,
with `uses: ucsb-cs156/workflows/.github/workflows/<file>@main`. So a change that is
merged to `main` here is live in every client at once, without a change there.

`.github/workflows/124-smoke-test-gh-pages-sites.yml` has the same list, in its
dropdown and in its matrix, and so has `python/running_times.py`. When a client is added or
removed, change all of them; a unit test (`python/test_running_times.py`) fails when they differ.

The repositories of student teams, in one GitHub organization per quarter (for example
`ucsb-cs156-f26`), are copies of the clients and call the workflows here in the same way.
They are not in this list: they get changes from `main` here, but no issues or pull
requests.

## Maven commands

Write the goals with the full name of the plugin:
`org.springframework.boot:spring-boot-maven-plugin:run`, not `spring-boot:run`. With a short
name, the Maven on `ubuntu-latest` asks Maven Central for 13 lists of plugins in each run, also
in projects that have Google's mirror, and that fails or takes minutes when Central answers
429 (#126).
