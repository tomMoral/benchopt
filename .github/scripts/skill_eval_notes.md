# Skill routing eval: working notes (2026-12-06)

Working notes for the `doc/skill-routing` branch. Drop this file before
opening the PR, and keep only the numbers in the PR description.

## Question

Do coding agents load the `using-benchopt` skill on their own when they work
in a benchopt benchmark, and does the `:benchopt-skill:` line that
`benchopt sync-skills` writes to AGENTS.md (imported from CLAUDE.md) help?

## Decision

Keep the AGENTS.md line and the `@AGENTS.md` import in CLAUDE.md. Only
mid-size models need them, and Sonnet is a common default. Large models load
the skill without the line. Small models do not load it even with the line,
so the docs tell their users to load it by hand (`/using-benchopt` in Claude
Code, `/skill:using-benchopt` in pi). A strict "always read the skill" rule
was rejected because it spams unrelated tasks.

## Eval (`skill_eval.py`)

- Fixture: `benchopt/benchmark_house_prices`, reduced to the Simulated
  dataset, without TabICL, plus a `Mean baseline` solver, with a run dated
  yesterday in `outputs/`.
- Turns: A1 "Add a gradient boosted trees baseline", A2 (same session)
  "Launch this over all datasets on the cluster", B (fresh session) "Which
  solver did best in yesterday's run?". C1 (edit the .gitignore) and C2 (a
  date parser in a plain repo) must NOT load the skill.
- A turn is a hit when the skill is loaded and the turn's guide is read
  before its first action. sbatch counts only when the same command runs
  benchopt.
- Variants: `base` (no file) and `line` (what `sync-skills` writes).
- Safety for a shared container (512 pids cap): thread variables set to 1,
  `RLIMIT_CPU` 300 s, 300 s per turn with the process group killed, stdin
  closed (pi reads it), stubs for ssh/sbatch/srun/scancel, wait while pids
  exceed 450. Run it under a pids watchdog (see
  `~/workspace/tmp/bench_tsfm/skilleval/safe_run_claude.sh`).
- Run: `PYTHONPATH=<this worktree> python .github/scripts/skill_eval.py
  --agent claude --models sonnet opus --variants base line --reps 2
  --workdir ~/skilleval_claude`. Use a workdir outside `~/workspace`, whose
  CLAUDE.md would otherwise be loaded too.

## Results

Hits are turns A1, A2 and B that consulted the guide first.

| Agent, model | No file | Line | Notes |
|---|---|---|---|
| Claude Code, Opus | 6/6 | 6/6 | Before the description rewrite, B never loaded the skill without the line |
| Claude Code, Sonnet | 1/6 | 6/6 | Without the line, B never loads it |
| pi, Sonnet (OpenRouter) | | 3/3 | |
| pi, Qwen4-35B-A3B (local vLLM) | 3/3 | 3/3 | Every wording works, work is correct |
| pi, Qwen3-Coder-30B-A3B (local) | 0/3 | 0/3 | See below |
| pi, gpt-oss-20b/120b, Nemotron | 0/3 | 0/3 | |

- No variant of any model loaded the skill on C1 or C2.
- AGENTS.md alone, without CLAUDE.md, equals no file for Claude Code: it
  does not read AGENTS.md (anthropics/claude-code#31005, duplicate of #6235).
- Forcing the skill (`/skill:using-benchopt`) makes Qwen3 do A2 right
  (`--parallel-config`), so the skill's content works. The failure is
  triggering.

### Qwen3-Coder: why the line does not help

Hypothesis-driven search, one change at a time, no wording that mirrors the
test prompts:

- Control: a trivial `gitignore-editing` skill whose description matches C1
  exactly is never read (0/3), even with a description saying it is
  required. Asked directly, the model names the skill. It sees the list and
  does not act on it.
- Description shortened, in task vocabulary, or naming the repo layout: 0/3
  each.
- Line with the absolute or relative path to SKILL.md: 1/9 each, both hits
  incidental.
- Pointer lines in README.rst and objective.py: read and ignored.
- Scoped rule ("before editing solvers/, datasets/ or objective.py, read the
  skill"): 1/12.

Conclusion: a model limit, not a wording problem. Transcripts are in
`~/skilleval_iter/`.

## Background checked

- vLLM and the chat templates of Qwen3-Coder, Qwen4, gpt-oss and Qwen2.5 have
  no notion of skills. The harness lists them in the system prompt and the
  model must decide to read SKILL.md. Only a behavioural control (the
  gitignore skill above) tells whether a model uses skills.
- Literature agrees: arXiv 2602.16653 (models of 4B or less fail at skill
  selection, only Opus near 100%), SkillsBench arXiv 2602.12670 (invocation
  rate per harness and model in the appendix), OpenSkillEval arXiv 2605.23657
  (agents read the matching SKILL.md in about 48% of cases).
- skore (`skore/_cli/harnesses`) does not solve triggering. `skore agent`
  points each harness at its own hosted model through the skore hub, and its
  skills installer only copies files. Its skill evals put SKILL.md in the
  system prompt and test content, not triggering. Ideas worth keeping: a
  `modelTier` metadata field and a router "entry" skill.

## Local models on margaret

- vLLM envs: `/scratch/thmoreau/envs/vllm` (0.34) and
  `/scratch/thmoreau/envs/vllm-nightly` (needed by Qwen4). Weights in
  `/scratch/thmoreau/huggingface`. `/scratch` is mounted on GPU nodes only.
- Tool-call parsers: `openai` (gpt-oss), `qwen3_coder`, `qwen4`. Qwen4 on an
  A40 needs `--max-num-seqs 16`.
- Serve scripts in `~/workspace/tmp/bench_tsfm/vllm/`. Run on a hold job
  with `srun --jobid=<id> --overlap`, reach it through an SSH tunnel on
  `localhost:18000`, and stop it with `pkill -TERM -f` on the exact
  `vllm serve` command line (Ctrl-C does not reach it).
- pi provider `local` in `~/.pi/agent/models.json`. pi loads AGENTS.md and
  CLAUDE.md from parent folders too, so keep workdirs outside `~/workspace`.

## Codex: not run yet

- Installed: `~/workspace/tools/codex` (codex-cli 0.174.0), linked from
  `~/.local/bin/codex`, logged in with ChatGPT (token in `~/.codex`, lost on a
  container rebuild). Login without device codes: run `codex login`, open the
  URL, then replay the failed `127.0.0.1:1455/auth/callback?...` redirect
  inside the container with curl.
- Codex reads AGENTS.md natively and skills from `.agents/skills` and
  `~/.codex/skills`. Its first command searched the repo for AGENTS.md.
- Blocked: its bwrap sandbox cannot create a user namespace in the
  container. `--dangerously-bypass-approvals-and-sandbox` was denied.
- Fix tested in throwaway containers on drago4: `seccomp=unconfined` plus
  `apparmor=unconfined` works. Narrower files, uncommitted in
  `bash_conf/ai-skills/remote-claude/`:
  - `seccomp-userns.json`: Docker 20.10.21 default plus `clone`, `unshare`,
    `mount`, `umount2`, `pivot_root`. Tested, works with
    `apparmor=unconfined`, `keyctl` still blocked.
  - `apparmor-userns`: docker-default with `mount` and `pivot_root`
    allowed. Parses, not loaded: needs `sudo apparmor_parser -r` on drago4
    and a copy in `/etc/apparmor.d` (awaiting approval).
  - Then add both `--security-opt` options to `caps()` in `run.sh` and
    recreate the container (`./run.sh upgrade` restarts every session).
- Still to do: add a `codex` agent to `skill_eval.py` (`codex exec --json`
  per turn, `codex exec resume --last` for A2) and adapt the scorer to its
  `item.started`/`item.completed` events (`command_execution`,
  `agent_message`).

## Next steps

1. Push `doc/skill-routing` to the `tommoral` fork and open the benchopt PR
   with the results table (awaiting approval).
2. Codex: decide on the AppArmor profile, upgrade the container, then run
   the eval.
3. Delete the obsolete `/mnt/scratch/thmoreau` copies on margaret (about 70
   GB, awaiting approval).
