# Bun toolchain reference

Gotchas found while migrating, each with its fix, and the CI speed-ups. Checked against Bun 1.5.0 (December 2026); check again on a newer Bun.

## Bun commands

- **A script with the same name wins.** `bun check`, `bun lint` and `bun fmt` run a `package.json` script called `check`, `lint` or `fmt` when one exists. Name the type-check script `typecheck`. Inside a script, `bun lint` and `bun fmt` run the built-in commands, so `"lint": "bun lint"` does not loop. From the shell, `--no-script` runs the built-in command even when a script has its name; a `bun fmt --check .` typed in a repo with a `fmt` script runs the script with those arguments.
- **`bun check`** reads the nearest `tsconfig.json`, or `-p PATH` (a file or a folder). It checks TypeScript only: Angular template errors still need `ng build` or `ng test`. It writes nothing unless `--incremental` is passed.
- **`bun lint`** reads `eslint.config.*`, `.eslintrc.*`, `.oxlintrc.json` and `[lint]` in `bunfig.toml`. With no config it applies the recommended ESLint and typescript-eslint rules. ESLint's formatting rules (`semi`, `quotes`, `indent`) do not run.
- **`bun fmt`** reads `.prettierrc`, `.oxfmtrc.json`, `[fmt]` in `bunfig.toml`, `.editorconfig`, `.prettierignore` and `.gitignore`. It formats Angular templates. Add a `.prettierignore` for the lockfile and for files copied from elsewhere that should stay as written (agent skills, vendored code).
- **`bun test`** reads `[test]` in `bunfig.toml`, never `vitest.config.ts`. It runs test files one after another in one process unless `--parallel` is passed, so suites that share one database need no setting. `root` limits discovery to a folder; `preload` runs a file before the tests. Bun loads `.env` only from the working directory.

## Test files

- **Imports.** `bun test` provides a built-in `vitest` module, so `import { … } from 'vitest'` runs unchanged. Switch the imports to `bun:test` anyway, so the file names the runner that executes it, and add `@types/bun`. `bun-types` also declares the `vitest` module.
- **`node:test`.** Bun's docs say nothing about it. Rewrite the tests with `bun:test`: `describe`, `it` and `expect` instead of `node:test` and `node:assert`.
- **Mocks and timers.** `vi.mock` (hoisted), `vi.hoisted`, `importOriginal`, automocking and `vi.useFakeTimers` work. Browser mode, `bench`, in-source tests, Chai chains (`expect(x).to.equal(y)`) and `vitest/config` do not.
- **Stricter `toEqual` types.** `bun:test` rejects comparing a mutable array with a `readonly` one, where Vitest's types accept it. Copy the readonly side: `toEqual([...readonlyList])`.
- **A file shared by two runners.** When one test helper runs under `bun test` in one package and Vitest in another (a contract suite, for example), it keeps importing from `vitest`, and `vitest` stays installed where it lives. Taking the runner as a parameter instead removes the dependency but saves nothing while another package still installs Vitest: say so and let the user choose.
- **`.env` from the repo root.** Load it in the preload file, from a path relative to the file, so the tests work from any working directory and in CI, where there is no `.env`:

  ```ts
  import { existsSync } from 'node:fs';
  import { fileURLToPath } from 'node:url';

  const rootEnv = fileURLToPath(new URL('../../../.env', import.meta.url));
  if (existsSync(rootEnv)) process.loadEnvFile(rootEnv);
  ```

## TypeScript

- **Decorator metadata (Nest, TypeORM, any package with `emitDecoratorMetadata`).** Bun's transpiler keeps an import it cannot tell is a type, and `emitDecoratorMetadata` then refers to it as a value: the test fails with `SyntaxError: Export named 'X' not found`. Fix every type-only import with `import type` or an inline `type`, and set `"verbatimModuleSyntax": true` in that package's `tsconfig.json`, so `bun check` reports the next one. SWC and its Vitest plugin (`unplugin-swc`) were there to emit the metadata: they go.
- **`types` defaults to empty in TypeScript 6 and later.** A `tsconfig.json` with no `types` field sees no `@types` package. Add `"bun"` to `types` wherever tests import from `bun:test`.
- **`bun-types` needs a newer `@types/node`.** With `@types/node` 24 it reports errors inside its own `.d.ts` files. `"skipLibCheck": true` hides them; packages that already set it never see them.
- **Spec files the build leaves out.** A library's `tsconfig.json` often excludes `*.spec.ts`, so nothing ever type-checked them. Give them a `tsconfig.spec.json` that extends the build config with `noEmit`, `"types": ["bun"]`, `"exclude": []`, `"incremental": false` (so it never overwrites the build's `.tsbuildinfo`), and `skipLibCheck` if needed. Add it to `typecheck`. This keeps Bun's globals out of a library a browser app imports. Expect it to surface type errors nobody saw.

## pnpm monorepos

- A dependency that more than one package declares goes in the `catalog` of `pnpm-workspace.yaml` and is declared as `catalog:` (check the repo's ADRs for this rule). `@types/bun` is usually one.
- Before removing `@swc/core` or another native package, `pnpm why -r` it: `@nestjs/cli` depends on `@swc/core`, so it stays even after `unplugin-swc` goes.
- pnpm keeps installing and running scripts. Installing with Bun is a separate decision, and a pnpm catalog depends on pnpm.

## CI speed-ups

Measure each one as in step 8: 7 attempts against 7.

- **Start PostgreSQL alongside the build.** A `services:` container starts before the first step and holds the job until it is healthy (about 15 s on GitHub's runners). Start it in a background step after checkout, mounting the same init scripts as `compose.yaml`, and wait for it just before the tests. In the first migration the job went from 69 s to 49 s.

  ```yaml
  - name: Start PostgreSQL
    run: |
      docker run --detach --name postgres --publish 5432:5432 \
        --env POSTGRES_USER=app --env POSTGRES_PASSWORD=ci-only-password --env POSTGRES_DB=app \
        --volume "$PWD/docker/postgres/init:/docker-entrypoint-initdb.d:ro" \
        --health-cmd "pg_isready -h 127.0.0.1 -U app -d app" \
        --health-interval 1s --health-timeout 3s --health-retries 60 \
        postgres:18-alpine > "$RUNNER_TEMP/postgres.log" 2>&1 &
  # … install, build, type check, lint …
  - name: Wait for PostgreSQL
    timeout-minutes: 2
    run: |
      for _ in $(seq 90); do
        status=$(docker inspect --format '{{.State.Health.Status}}' postgres 2>/dev/null || echo missing)
        [ "$status" = healthy ] && exit 0
        [ "$status" = unhealthy ] && break
        sleep 1
      done
      cat "$RUNNER_TEMP/postgres.log"
      docker logs postgres 2>&1 | tail -50
      echo "::error::PostgreSQL did not become healthy (last status: $status)."
      exit 1
  ```

  `pg_isready` must check over TCP (`-h 127.0.0.1`). While the init scripts run, PostgreSQL listens only on its socket, so a socket check reports healthy before the test database exists. Mounting the init scripts replaces a step that created the test database by hand. Test the same `docker run` locally on another port and name, with `--rm`, before pushing.
- **A package built twice.** A root `prepare` script that builds a shared package, followed by `pnpm build`, compiles it twice from scratch. `"incremental": true` with `"tsBuildInfoFile": "dist/.tsbuildinfo"` makes the second build reuse the first. Check that `dist` holds the same files as before, apart from `.tsbuildinfo`.
- **Caching the Angular build.** Rejected in the first migration: `ng build` ran beside `nest build`, which then became the slowest part of the build step, and saving and restoring the cache took most of the gain. Check which build sets the step's length before caching one.
