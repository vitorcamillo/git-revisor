# git-revisor

[Português](README.md) · **English**

[![CI](https://github.com/vitorcamillo/git-revisor/actions/workflows/ci.yml/badge.svg)](https://github.com/vitorcamillo/git-revisor/actions/workflows/ci.yml) ![MIT](https://img.shields.io/badge/license-MIT-green) ![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white) ![Git](https://img.shields.io/badge/Git-hooks-F05032?logo=git&logoColor=white)

`git-revisor` adds automated AI review of commits to Git hooks. It serves developers who want to block defective pushes before sending, and it combines deterministic checks with diff review and isolated worktree fixes.

![git-revisor demo](docs/demo.png)

*git-revisor blocking a push: the tests fail and the commit stays rejected until fixed.*

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [Usage](#usage)
- [Configuration](#configuration)
- [How it works](#how-it-works)
- [Limitations and responsible use](#limitations-and-responsible-use)
- [Contributing](#contributing)
- [License](#license)

## Features

- Blocks pushes of rejected commits before the defect reaches the remote.
- Runs tests and lint in worktrees of the commit, without touching the working tree.
- Detects test commands of pytest, Maven, npm, Go, and Cargo projects.
- Forwards the fix to an external worker in an isolated worktree when a review fails.
- Submits every fix to the same checks and to a fresh review before accepting it.
- Lets documentation-only and generated-file changes through without calling the AI.
- Exposes state and reports via `git revisor status` for later auditing.

## Quick start

Requirements:

- Linux with Python 3.10 or newer and Git.
- Bash, `readlink`, and `flock` available on the `PATH`.
- External AI wrappers installed and configured on the `PATH`: `codex-ask`, `claude-ask`, `muse-ask`, and `zcode-worker` as reviewers, in the order of the `~/.config/git-revisor/ordem.json` list (the same one used by the panel and by fixes), and, in fallback order, `zcode-worker`, `muse-ask`, `codex-ask`, and `claude-ask` as workers. Wrappers available at [worker-ask-router](https://github.com/vitorcamillo/worker-ask-router).

Clone and prepare the environment:

```bash
git clone https://github.com/vitorcamillo/git-revisor.git
cd git-revisor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

To install the hooks and the `git revisor` command:

> **Attention:** `instalar` sets `core.hooksPath` in the global Git configuration and creates links for the hooks and for `~/.local/bin/git-revisor`. If the global `core.hooksPath` already points to another path, the installation stops without overwriting it.

```bash
python3 git_revisor.py instalar
```

Check the installation and the state in the repository:

```bash
export PATH="$HOME/.local/bin:$PATH"
git revisor status
```

To turn off the reviewer only in the current repository:

```bash
git revisor desligar
```

## Usage

All commands use the form `git revisor <subcommand>`, resolved by the `git-revisor` executable installed in `~/.local/bin`.

| Command | Effect |
| --- | --- |
| `revisar <sha>` | Reviews the commit (and the pending batch) immediately. |
| `revisar-adiado <sha>` | Waits for the debounce interval and reviews, skipping commits already covered by a newer commit. |
| `corrigir <sha>` | Runs the worker fix flow in the foreground. |
| `corrigir-push <sha>` | Runs the fix of a push in the background. |
| `retentar-push <sha>` | Waits for the machine to become free and resends a push held for infra or lock reasons. |
| `retomar [--todos]` | Resumes push retries and background fixes whose process died (reboot, crash): up to 3 times; fixes only when under 24 h old, with the branch on the same commit and the remote unchanged. `--todos` covers every known repository. |
| `suite-completa <sha>` | Runs the full suite of the tree in the background. |
| `qa <sha>` | Runs the client QA of an already pushed sha. |
| `pendentes` | Re-reviews the commits left inconclusive. |
| `status [<sha>]` | Shows the repository summary or the report of one commit. |
| `ligar` | Enables the reviewer in this repository (`revisor.enabled=true`). |
| `desligar` | Disables the reviewer in this repository (`revisor.enabled=false`). |
| `instalar` | Installs the global hooks and the `git-revisor` command. |
| `desinstalar` | Removes the hooks and the command created by `instalar`. |
| `limpar` | Archives the `revisor/*` branches and deletes old attempts. |

Examples:

```bash
git revisor revisar HEAD
git revisor status
git revisor status abc1234
REVISOR_PULAR=1 git push
```

## Configuration

The external AI commands can be overridden with `REVISOR_CMD_*` environment variables. Do not store tokens or secrets in versioned files.

| Variable | Default | Effect |
| --- | --- | --- |
| `REVISOR_CMD_REVISAR` | — (follows the list) | Without it, the review walks the families in the `correcao` order of `~/.config/git-revisor/ordem.json`, with the model and effort from `modelos` (no file: codex → claude → muse → glm). A family out of quota or without its wrapper on the `PATH` is skipped; quota (75) or timeout (124) moves to the next one; any other error stops. With it, only that command is used (`<cmd> --mode review`). `git revisor modelos` shows what applies. |
| `REVISOR_CMD_WORKER` | `zcode-worker --model GLM-5.4 --effort max --timeout 1500` | First worker in the fix chain. |
| `REVISOR_CMD_WORKER_MUSE` | `muse-ask --model muse-wonder-1.0 --effort max --timeout 1500` | Next worker in the fix chain. |
| `REVISOR_CMD_GITLEAKS` | `gitleaks` | Secret detector; without it on the `PATH`, pre-push proceeds. |
| `REVISOR_PULAR` | — | With `1`, sends the push without review. |
| `REVISOR_ENSAIO` | — | With `1`, treats the push as a rehearsal: it reviews, but schedules no resend, applies no fix and runs no QA. `--dry-run` (or `-n`, aliases included) is already recognized from the Git command line; use the variable, together with `--dry-run`, when another program calls the hook. On its own it does not stop the push. |
| `REVISOR_SEM_CORRECAO` | — | With `1`, the internal push does not fix again. |
| `REVISOR_TEMPO_REVISOR` | `1500` | Timeout in seconds for reviewer calls. |
| `REVISOR_TEMPO_WORKER` | `1800` | Timeout in seconds for worker calls. |

Deterministic checks and per-repository behavior come from the local Git configuration (`git config`). Without `revisor.check` configured, automatic detection looks for pytest, Maven, npm, Go, and Cargo projects.

| Key | Default | Effect |
| --- | --- | --- |
| `revisor.enabled` | `true` | With `false`, turns everything off in this repository. |
| `revisor.check` | — | Deterministic commands (multiple values), run in a worktree of the commit; a failure rejects the change. |
| `revisor.checkTimeout` | `1200` | Seconds per check command. |
| `revisor.checkRapido` | `true` | Fast filter before the AI; with `false`, the filter is off. |
| `revisor.checkFinal` | `completo` | With `selecionado`, the final check runs only the tests linked to the diff. |
| `revisor.autoCheck` | `true` | With `false`, turns off automatic test detection. |
| `revisor.ordem` | `ia-primeiro` | With `check-primeiro`, the full check runs before the AI. |
| `revisor.autopush` | `false` | With `true`, pushes automatically after approving or applying the fix. |
| `revisor.segundoPlano` | `false` | With `true`, each commit is reviewed when created; otherwise, only on push. |
| `revisor.qa` | `true` | With `false`, turns the client QA off in this repository. |
| `revisor.baixoRisco` / `revisor.altoRisco` | — | Extra globs added to the built-in risk triage lists. |
| `revisor.rodadas` | `2` | Maximum worker fix attempts. |
| `revisor.ancora` | `true` | With `false`, the push after a rejection reviews the whole range from scratch again, without the previous report. |

Examples:

```bash
git config --add revisor.check "pytest -q"
git config revisor.checkTimeout 600
git config revisor.checkFinal selecionado
git config revisor.autopush true
```

## How it works

- The commit and push hooks call the reviewer. On push, commits not yet approved are reviewed before sending; a rejection blocks the push.
- Deterministic checks, such as tests and lint, run in worktrees of the commit. By default, the project tries to detect known tests; commands can also be configured per repository. A failing check rejects the change.
- Changes classified as low risk may pass without AI review, but the configured or detected checks still apply.
- When a review fails, the worker prepares an isolated fix in a worktree. The fix also goes through the checks and an independent review before being accepted.
- Anchored review: every AI rejection (push, group, or fix round) is recorded per tree pair in `.git/revisor/ancoras/`. The next push that still contains the rejected commit, on the same base, is reviewed with the previous report and the list of lines changed since then: it fails only for an unresolved earlier finding, a new problem in the changed lines, or a HIGH (ALTA) anywhere, and it checks the `Aceite:` criteria of later commits only. With no record, another base, or a change too large, the review is complete.
- Pre-push also blocks sending when `gitleaks` finds a possible secret in the push history.
- Acceptance criteria: an `Aceite:` section in the commit message body (header alone on its line, items `1.`, `1)`, `-` or `*`, a blank line ends it) is handed to the AI reviewer. A criterion not met by the diff fails the push, and the report shows `ACEITE: met/checked` (a criterion the reviewer cannot check is not a finding). Limits: a low-risk-only change does not go through the AI, and in a diff split into several parts a final check verifies in the repository the criteria that no part failed.
- Commits too large for automatic review require manual review. Run `git revisor status` to see the state and the available reports.
- A push that waits more than 30 s for the review or check lock rechecks the remote before reviewing or running checks: a commit already on the remote (equal or ancestor) goes through without checks; a remote that moved and made the push non-fast-forward prints `PUSH_OBSOLETO` and blocks without saving a rejection report or dispatching a fix; `PUSH_SUBSTITUIDO` means the retry branch moved and the next push covers it. `retentar-push` recognizes these markers, and `git revisor status` lists the check-lock queue (position, pid, wait time, repository, and whether it is waiting for the lock or running checks).

## Client QA

After an approved push, the reviewer can run a QA that uses the product as a client (headless browser, API, forced errors). It reads the `Aceite:` criteria from the commits and returns findings with proof; an independent verifier re-runs the proofs and only what is confirmed counts. It never blocks the push and is on by default.

The QA script comes, in this order: `.revisor/qa.md` versioned in the commit; otherwise the local `.revisor/qa/roteiro.md` (editable by hand); otherwise it is generated automatically by reading the repository (own-product targets, login-free journeys, prohibitions, and an `ESPERA:` line) and saved to that local file. The old `.git/revisor/qa/roteiro.md` and `.git/revisor/qa/armadilhas.md` files are migrated on first read. To override, edit the local file or commit `.revisor/qa.md` (which takes priority); generated content is never executed as shell (the `LOCAL_SUBIR` of a generated script only runs if the line appears literally in a versioned file of the commit, outside `.revisor/`; to accept another one, delete the generated header from `.revisor/qa/roteiro.md`). If the repository has no externally usable product (library, script, CLI without a server), generation answers `SEM_ALVO:` and QA exits PULADO, with a local 30-day marker (while live, it is not even dispatched; `git revisor status` shows `qa: sem alvo`).

The `.revisor/qa/` folder holds, in the working tree (never added to the index nor committed): `roteiro.md` (script generated or written by hand), `armadilhas.md` (learned false positives), and `comportamentos.md` (bugs that escaped, see `qa escapou`). Reports, `baixa.md`, `sem-alvo`, and markers remain in `.git/revisor/qa/`.

When the script brings the `LOCAL_*` block, the QA starts a local instance of the commit itself (exported with `git archive` to a temporary copy, never a worktree) and keeps it alive during the QA and the verifier:

```
LOCAL_SUBIR: <shell line that starts the product>
LOCAL_URL: http://localhost:<port>
LOCAL_PRONTO: <local URL that responds when ready>   (optional; default LOCAL_URL)
LOCAL_CONTA: <repository file and test account field>   (optional)
LOCAL_BLOQUEAR: <regex of a forbidden path besides payment> (optional)
```

The host must be `localhost`, `127.0.0.1`, or `[::1]`; otherwise the block is ignored. The instance holds the global check lock (one per machine, waits `REVISOR_QA_LOCAL_LOCK`), writes the output to `.git/revisor/qa/local-<sha7>.log` (5 MB cap), and is fully terminated (SIGTERM, then SIGKILL) at the end of `cmd_qa`, including on error or timeout. Once ready, the report records `LOCAL: <url> (pronta em <n> s)` and the QA and the verifier receive the URL, the test account, and `LOCAL_FONTE` (path of the commit copy, where the file cited in `LOCAL_CONTA` lives); without readiness, the QA proceeds with the public part and the report records `LOCAL: indisponível (<motivo>)`.

Payment guard: the QA and the verifier never receive the application's port. They get the port of a revisor guard (127.0.0.1 only) that forwards everything and answers 403 to any method other than GET/HEAD/OPTIONS whose path is about payment (`pagar`, `pagamento`, `pay`, `checkout`, `pix`, `boleto`, `cobran`, `charge`, `purchase`, `billing`, `stripe`, `cartão`, `card`) or matches `LOCAL_BLOQUEAR`. In the roteiro handed to the agent, the real origin is replaced by the guard's. Each blocked attempt (by the QA or the verifier, even when the QA fails) becomes `VIOLAÇÃO: ...` in the report, with a log line and a notification, and the QA must confess anything forbidden it did on an `AVISO:` line, which also goes into the report. The verdict does not change. Limits: an agent that reads the real port from the source code can still reach the application; payment done via GET passes; an https target is not forwarded. Outside the local instance (public targets), the prohibition is still prompt-only.

Automatic QA fixing is on by default: a confirmed ALTA/MEDIA finding triggers the fix, which must bring an automated test that reproduces the defect, and the new push goes through review and a new QA (up to `REVISOR_QA_RODADAS`). Only `git config revisor.qaCorrigir false` turns it off.

To record a bug that escaped to the client (the next QA tries to reproduce it):

```bash
git revisor qa escapou "save button disappears on mobile"
```

The text is appended to `.revisor/qa/comportamentos.md` with the date and the path is printed; empty text exits with code 2.

To turn it off:

```bash
git config revisor.qa false
```

(`REVISOR_QA=0` in the environment also turns it off.)

Waiting for the remote to contain the commit always applies (`REVISOR_QA_ESPERA` ceiling). Without `revisor.qaPronto`, the remainder of the script's `ESPERA: <seconds>` line then applies, counted from the start of the run; with `qaPronto`, readiness is also awaited (and `ESPERA:` does not count).

Optional: a versioned `.revisor/qa-armadilhas.md` lists known false positives; the QA learns others on its own in `.revisor/qa/armadilhas.md`.

| Variable | Default | Effect |
| --- | --- | --- |
| `REVISOR_CMD_QA` | `claude-ask --mode qa --model haiku` | Agent that uses the product as a client (chosen by measurement with planted bugs on 11/28: haiku 5/5, sonnet 4/5, codex 1/5). |
| `REVISOR_CMD_QA2` | `codex-ask --mode qa` | Fallback agent (another family) when the main one is out of quota or has no verdict. |
| `REVISOR_CMD_QA_VERIFICAR` | `claude-ask --mode qa` | Independent verifier of the proofs. |
| `REVISOR_CMD_QA_ROTEIRO` | `codex-ask --mode plan` | Generator of the script when there is neither versioned nor local one. |
| `REVISOR_CMD_QA_ROTEIRO2` | `claude-ask --mode plan` | Generator fallback when the main one is out of quota (exit 75). |
| `REVISOR_QA_TIMEOUT` | `1500` | Timeout in seconds for each QA call. |
| `REVISOR_QA_ESPERA` | `1200` | Ceiling in seconds for the wait (script `ESPERA:` or remote + `revisor.qaPronto`). |
| `REVISOR_QA_INTERVALO` | `20` | Interval in seconds between wait polls. |
| `REVISOR_QA_RODADAS` | `2` | Limit of automatic fix rounds per chain. |
| `REVISOR_QA_LOCAL_TIMEOUT` | `900` | Ceiling in seconds for the readiness of the local instance (`LOCAL_*`). |
| `REVISOR_QA_LOCAL_LOCK` | `1800` | Wait for the global check lock before giving up on the local instance. |
| `REVISOR_QA` | — | With `0`, turns QA off (on by default). |

Known limits: one run per repository (a new push ends the previous one for another sha); `revisor.qaPronto` (a shell line run via `sh -c` with `REVISOR_QA_SHA`, exit 0 releases) holds QA until the environment is ready; automatic fixing is on by default (`git config revisor.qaCorrigir false` turns it off; the fix goes through review and a new QA, up to the round limit); only confirmed BAIXA findings go to `.git/revisor/qa/baixa.md`, without notifying.

The QA prohibitions (payment, password or personal data outside a local host, CAPTCHA, third-party sites) are enforced by prompt and by running in an empty directory, not by a network block. The test account may only come from the repository's own seed/fixture/example, and the local instance is the only place where the QA may create an account, log in, and submit forms; it does not inherit secret-looking environment variables (TOKEN, SECRET, SENHA, PASSW, API_KEY, CREDENTIAL, PRIVATE, COOKIE, `*_KEY`). Automatic fixing was proven live on a test repository on 2026-11-28. In round 0 the QA confirmed 7 findings. The worker fixed them with a test, the review approved, and the push went out on its own. The revalidation found 2 new ones, and round 1 fixed those as well. In round 2 the limit (`REVISOR_QA_RODADAS`, default 2) stopped the fixing and only notified.


## Limitations and responsible use

- git-revisor depends on the external wrappers for AI review and fixing: it provides no free local models and does not work without an available external reviewer.
- Usage may send diffs and repository context to the configured provider and may incur costs depending on that provider's account, model, and policies. Check the privacy and billing terms before enabling the hooks.
- Automatic decisions do not replace human review. Inspect the diff, the check results, and any proposed fix before treating the change as ready.
- Changes too large for automatic review are not approved by the tool; review manually or send with `REVISOR_PULAR=1 git push`.
- The configuration is local to the repository and may run the project's own commands in the worktrees. Review those commands before enabling checks on code you do not know.
- Before publishing logs, reports, or diffs, remove tokens, private URLs, client names, and personal data.

## Contributing

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) to set up the environment, run the suite with `python -m pytest -q`, and open issues and pull requests.

## License

Distributed under the [MIT license](LICENSE).
