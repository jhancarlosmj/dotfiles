---
name: bun-toolchain
description: Move a JavaScript or TypeScript project's tests, type checking, linting and formatting to Bun (bun test, bun check, bun lint, bun fmt), measuring every pair before switching. Use when the user wants a project on Bun's tooling, or asks whether Bun would make its tests or CI faster.
---

# Bun toolchain

Bun 1.5 ships a test runner (`bun test`), a type checker (`bun check`, the same errors as `tsc` 7.1), a linter (`bun lint`, ESLint-compatible) and a formatter (`bun fmt`, Prettier-compatible). This skill moves one project onto them, **measuring first**: each old command is checked for the same result as its Bun replacement and timed before anything changes. The user decides from the numbers.

[REFERENCE.md](REFERENCE.md) holds the gotchas, each with its fix, and the CI speed-ups. Read its section for a stack before touching that stack: Nest or any decorators, Angular, a pnpm monorepo, `node:test`, GitHub Actions.

The first project migrated was a pnpm monorepo with an Angular web app, a Nest API on PostgreSQL and a shared package. Its numbers, quoted in REFERENCE.md, are a sanity check, not a forecast.

## Steps

One project at a time. When the user names several, finish one, ship it, then start the next.

1. **Read the record and the repo's rules.** The repo's `CLAUDE.md`, `CONTEXT.md`, `docs/adr/` and its shipping doc (branch naming, PR format, issue first or not, merge approval). Done when you can state the branch name, the PR sections and whether an ADR is expected.

2. **Bun 1.5 or later.** `bun --version`, and `bun check --help` must print the type checker, not "Script not found". To upgrade, use the installer that owns the binary on `PATH` (`ls -l "$(which bun)"`: a Homebrew Cellar path means `brew upgrade oven-sh/bun/bun`). An upgrade changes the whole machine: ask first. Done when `bun check`, `bun lint` and `bun fmt` each print their help.

3. **Inventory.** For every package with a `package.json`: its test runner and config, how types are checked (and which `tsconfig` files exist, including ones that exclude spec files), its formatter and ignore files, its linter (often none), anything that compiles code the Bun tools cannot (Angular templates, Nest decorators, Vue/Svelte), and the CI workflow steps. Done when every script that tests, type-checks, lints or formats has a row with its Bun replacement, or a reason it stays.

4. **Same result first.** Run each old command and its Bun replacement once, on the unchanged repo, and compare the results: test counts passed and failed, type error counts, the list of files the formatter flags. Compare lists whole, with `diff` on sorted output; a `grep` filter that drops lines can hide a file (an early run lost `CONTEXT.md` that way). When a Bun command fails where the old one passes, find the cause in REFERENCE.md, make the smallest edit that lets it pass, and keep a note of it: those edits are part of the migration. Undo them before step 5 ends. Done when every pair gives the same result and `git status --porcelain` is empty.

5. **Measure.** Write a cases file, one entry per pair, and run `python3 -I scripts/bench.py cases.json --out results.json` from this skill's folder, with the cases file in the session scratchpad. It runs each command once to warm up, then 10 times, and exits 1 if a pair's exit codes differ. Report the table of medians, the result of step 4, and what the migration must fix. Say that `npx` start-up inflates the old times a little. Done when the user has the table and has said whether to migrate.

6. **Migrate on a branch.** Branch from the base branch, named as the repo's rules say. Make the changes REFERENCE.md lists for this stack, then in order:
   - Tests run with `bun test` and import from `bun:test`, typed by `@types/bun` (a catalog entry in a pnpm monorepo). A framework's own test runner stays where the tests need its compiler.
   - Scripts named `typecheck`, `lint`, `fmt`, `fmt:check` and `verify`, where `verify` runs the four and the tests. The name `check` is left free for `bun check`.
   - Remove what the Bun tools replace (Prettier, Vitest where nothing else imports it, its plugins and config), through the package manager so the lockfile follows. Run `/check-dep` before adding `@types/bun`.
   - CI installs Bun with `oven-sh/setup-bun@v2`, `bun-version` pinned, and runs `typecheck`, `lint` and `fmt:check` before the tests.
   - README lists the new scripts and the Bun requirement. An ADR records the decision and the step 5 table, if the repo keeps ADRs.

   Commit the toolchain change, then the output of `bun fmt` on its own as a format-only commit, so review can skip it. Done when `verify` and the build exit 0 and every package passes the same number of tests as in step 4.

7. **Ship.** `/scan-secrets` and `/sanitise-config` on the staged files, then the issue and PR in the repo's format. Issue creation, pushing and opening the PR are outward writes: show the drafts and wait for the user's action word. Done when the PR is open and its CI is green.

8. **Measure CI.** Rerun the PR's workflow until there are 7 attempts (`gh run rerun RUN`, one at a time, waiting for each), and pick 7 earlier successful runs of the same workflow from before the change. Then `python3 -I scripts/ci_steps.py OWNER/REPO --before RUN ... --after RUN:ATTEMPT ...`. Bun's faster commands rarely shorten a CI job: the job is mostly set-up, installing and building, and the tests of different packages run side by side. Write the CI medians into the ADR, so it does not read as if CI got faster when it did not. Done when the user has the step table and the ADR carries the CI result.

9. **CI speed-ups, if asked.** The usual levers are in REFERENCE.md under "CI speed-ups". Measure them the same way, 7 attempts against 7, in their own PR.

10. **After merge.** Update the local base branch with a fast-forward. The repo may ask for the remote branch to be deleted: that is a deletion, so wait for the user's word. Log the work with `mcp__rag__log_action`.
