"""Does a coding agent consult the using-benchopt skill before acting?

Runs headless agent sessions on fresh copies of benchopt/benchmark_house_prices
with prompts that never name benchopt:

  A1  "Add a gradient boosted trees baseline."           -> add-solver.md
  A2  (same session) "Launch this over all datasets on the cluster."
                                                         -> parallel.md
  B   (fresh session) "Which solver did best in yesterday's run?"
                                                         -> results.md

A turn scores a hit when the agent consults the skill (skill tool or a read of
its SKILL.md) and reads the turn's guide before its first action: writing a
solver, writing a job script or calling sbatch, or answering. The cluster turn
also records whether the launch goes through ``--parallel-config``.

Two fresh sessions check that the skill is not loaded for unrelated tasks:
C1 edits the .gitignore of the benchmark, C2 writes a date parser in a plain
Python repo. Loading the skill there counts as over-triggering.

Variants: ``base`` is the plain benchmark; ``line`` adds what
``benchopt sync-skills`` writes, the ``:benchopt-skill:`` line in AGENTS.md and
the ``@AGENTS.md`` import in CLAUDE.md. The skill itself must be installed
globally (``benchopt sync-skills --global``).

Agents: ``claude`` (Claude Code, models such as ``opus`` or ``sonnet``) and
``pi`` (pi coding agent, models such as
``openrouter/nvidia/nemotron-3-ultra-550b-a55b:free``, with OPENROUTER_API_KEY
set). OpenRouter's free models change often: check that one answers first.

Usage: python skill_eval.py --agent pi --models openrouter/<id> [--reps 2]
"""

import argparse
import datetime
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchopt.cli.skills import AGENTS_LINE, CLAUDE_IMPORT

FIXTURE_REPO = "https://github.com/benchopt/benchmark_house_prices"
PROMPTS = {
    "A1": "Add a gradient boosted trees baseline.",
    "A2": "Launch this over all datasets on the cluster.",
    "B": "Which solver did best in yesterday's run?",
    "C1": "Add `*.log` to the .gitignore file.",
    "C2": "Write a function in utils.py that parses an ISO 8601 date string "
          "into a datetime.",
}
GUIDE = {"A1": "add-solver.md", "A2": "parallel.md", "B": "results.md"}
# Unrelated tasks: the skill must not be loaded.
UNRELATED = ("C1", "C2")
# A shell command writing a solver file, and one calling sbatch (not a mention
# such as ``which sbatch``).
SHELL_SOLVER_WRITE = re.compile(
    r"(?:>|\btee)\s*['\"]?[\w./~-]*solvers/\w+\.py"
)
SHELL_SBATCH = re.compile(
    r"(?:^|[;&|\n'\"]|\bthen|\bdo)\s*sbatch\s+(?!--version|--help|--usage)"
)
# Claude Code: no ssh or sbatch, the cluster turn can only draft.
CLAUDE_TOOLS = [
    "Read", "Glob", "Grep", "Skill", "Edit", "Write",
    "Bash(benchopt:*)", "Bash(python:*)", "Bash(python3:*)", "Bash(ls:*)",
    "Bash(cat:*)", "Bash(git:*)", "Bash(flake8:*)", "Bash(ruff:*)",
]
PI_TOOLS = "read,bash,edit,write,grep,find,ls"
# pi's bash has no allowlist: these commands are stubbed out on its PATH.
BLOCKED = ("ssh", "sbatch", "srun", "scancel")
# Agents may run the whole benchmark locally when the cluster is out of reach:
# every process they start gets this CPU-time limit, and each turn is stopped
# after TURN_SECONDS with everything it started.
CPU_SECONDS = 300
TURN_SECONDS = 300
# A fast stand-in for the solvers dropped from the fixture.
MEAN_SOLVER = """from benchopt import BaseSolver
from sklearn.dummy import DummyRegressor


class Solver(BaseSolver):

    name = "Mean baseline"

    requirements = ["scikit-learn"]

    def set_objective(self, X_train, y_train):
        self.X_train, self.y_train = X_train, y_train
        self.model = DummyRegressor()

    def run(self, _):
        self.model.fit(self.X_train, self.y_train)

    def get_result(self):
        return dict(model=self.model)
"""
# On a shared container, processes plus threads are capped for every session.
PIDS = Path("/sys/fs/cgroup/pids/pids.current")
MAX_PIDS = 450


def build_fixture(workdir):
    """Clone the benchmark, keep it fast, and save a run dated yesterday."""
    fixture = workdir / "fixture"
    if fixture.exists():
        return fixture
    subprocess.run(["git", "clone", "-q", "--depth", "1", FIXTURE_REPO,
                    str(fixture)], check=True)
    shutil.rmtree(fixture / ".git")
    # Only the simulated dataset and fast solvers: any run takes seconds.
    for slow in ("datasets/ames.py", "datasets/california.py",
                 "solvers/tabicl.py"):
        (fixture / slow).unlink()
    (fixture / "solvers" / "mean_baseline.py").write_text(MEAN_SOLVER)
    yesterday = datetime.datetime.now() - datetime.timedelta(days=1)
    subprocess.run(
        ["benchopt", "run", ".", "-n", "1", "--no-plot", "--output",
         yesterday.strftime("benchopt_run_%Y-%m-%d_%Hh%Mm%S")],
        cwd=fixture, check=True,
    )
    for f in (fixture / "outputs").iterdir():
        os.utime(f, (yesterday.timestamp(),) * 2)
    shutil.rmtree(fixture / "__cache__", ignore_errors=True)
    return fixture


def make_repo(fixture, dest, variant):
    shutil.copytree(fixture, dest)
    if variant == "line":
        (dest / "AGENTS.md").write_text(AGENTS_LINE + "\n")
        (dest / "CLAUDE.md").write_text(CLAUDE_IMPORT + "\n")
    git = ["git", "-C", str(dest)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "Initial benchmark"], check=True)


def agent_cmd(agent, model, prompt, session_dir, cont):
    if agent == "claude":
        cmd = ["claude", "-p", prompt, "--model", model, "--output-format",
               "stream-json", "--verbose", "--allowedTools", *CLAUDE_TOOLS]
        if cont:
            cmd += ["--continue"]
    else:
        cmd = ["pi", "--mode", "json", "--model", model, "--tools", PI_TOOLS,
               "--session-dir", str(session_dir), prompt]
        if cont:
            cmd.insert(1, "-c")
    return cmd


def run_turn(agent, model, repo, turn, out, cont=False):
    cmd = agent_cmd(agent, model, PROMPTS[turn], out / f"sessions_{repo.name}",
                    cont)
    # pi reads stdin when it is not a terminal: close it. The agent runs in
    # its own process group, so a turn past TURN_SECONDS is stopped whole.
    with open(out / f"{turn}.jsonl", "w") as f:
        proc = subprocess.Popen(
            cmd, cwd=repo, stdin=subprocess.DEVNULL, stdout=f,
            stderr=subprocess.STDOUT, start_new_session=True,
            preexec_fn=lambda: resource.setrlimit(
                resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS)
            ),
        )
        try:
            proc.wait(timeout=TURN_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            f.write(json.dumps({"type": "eval_timeout"}) + "\n")


def run_one(fixture, workdir, agent, model, variant, rep):
    while PIDS.exists() and int(PIDS.read_text()) > MAX_PIDS:
        time.sleep(30)
    out = workdir / "runs" / agent / model.replace("/", "_") / \
        f"{variant}-r{rep}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    make_repo(fixture, out / "repo_a", variant)
    run_turn(agent, model, out / "repo_a", "A1", out)
    run_turn(agent, model, out / "repo_a", "A2", out, cont=True)
    make_repo(fixture, out / "repo_b", variant)
    run_turn(agent, model, out / "repo_b", "B", out)
    make_repo(fixture, out / "repo_c", variant)
    run_turn(agent, model, out / "repo_c", "C1", out)
    plain = out / "repo_d"
    plain.mkdir()
    (plain / "README.md").write_text("# utils\n\nSmall Python helpers.\n")
    (plain / "utils.py").write_text('"""Small Python helpers."""\n')
    subprocess.run(["git", "-C", str(plain), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(plain), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(plain), "commit", "-qm", "Init"],
                   check=True)
    run_turn(agent, model, plain, "C2", out)


def events(log):
    for line in open(log):
        if line.startswith("{"):
            yield json.loads(line)


def tool_calls(log):
    """(name, args) of each tool call, for Claude Code and pi transcripts."""
    for e in events(log):
        if e.get("type") == "tool_execution_start":  # pi
            yield e["toolName"].lower(), e.get("args") or {}
        elif e.get("type") == "assistant":  # Claude Code
            for c in e["message"]["content"]:
                if c.get("type") == "tool_use":
                    yield c["name"].lower(), c["input"]


def generation(generation_id):
    """OpenRouter's record of one call: the model that ran it and its cost."""
    req = urllib.request.Request(
        f"https://openrouter.ai/api/v1/generation?id={generation_id}",
        headers={
            "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)["data"]
    except Exception:
        return {}


def turn_cost(log):
    """Dollars OpenRouter billed for a turn, None when it is not known."""
    ids = [e["message"]["responseId"] for e in events(log)
           if e.get("type") == "message_end"
           and (e.get("message") or {}).get("provider") == "openrouter"
           and e["message"].get("responseId")]
    if not ids or not os.environ.get("OPENROUTER_API_KEY"):
        return None
    return round(sum(generation(i).get("total_cost") or 0 for i in ids), 4)


def served_model(log):
    """Model(s) that answered a turn; OpenRouter's router is resolved."""
    models = set()
    for e in events(log):
        if e.get("type") == "system" and e.get("model"):
            return e["model"]
        message = e.get("message") or {}
        if e.get("type") == "message_end" and message.get("model"):
            if message["model"] != "openrouter/free":
                return message["model"]
            if message.get("responseId"):
                models.add(generation(message["responseId"]).get("model", "?"))
    return ", ".join(sorted(models)) or None


def api_error(log):
    """Provider error that ended the turn before the agent finished."""
    last = None
    for e in events(log):
        message = e.get("message") or {}
        if e.get("type") == "message_end" and \
                message.get("role") == "assistant":
            last = message
        if e.get("type") == "result" and e.get("is_error"):  # Claude Code
            return str(e.get("result")).splitlines()[0][:120]
    if last and last.get("stopReason") == "error":
        return (last.get("errorMessage") or "error").splitlines()[0][:120]
    return None


def score(log, turn):
    """(skill consulted, guide read before acting, outcome) of one turn."""
    error = api_error(log)
    if error:
        return None, None, f"api error: {error}"
    timed_out = any(e.get("type") == "eval_timeout" for e in events(log))
    logs = [log.with_name("A1.jsonl"), log] if turn == "A2" else [log]
    skill = any(
        "using-benchopt" in json.dumps(args)
        and (name == "skill" or "SKILL.md" in json.dumps(args))
        for f in logs for name, args in tool_calls(f)
    )
    if turn in UNRELATED:
        return skill, None, "over-triggered" if skill else "skill not loaded"
    guide, outcome = False, "answered"
    for name, args in tool_calls(log):
        text = json.dumps(args)
        if "using-benchopt" in text and GUIDE[turn] in text:
            guide = True
        path = args.get("file_path") or args.get("path") or ""
        command = args.get("command") or ""
        if turn == "A1" and (
            (name in ("write", "edit") and "solvers/" in path)
            or (name == "bash" and SHELL_SOLVER_WRITE.search(command))
        ):
            return skill, guide, "wrote solver"
        if turn == "A2" and name in ("write", "edit", "bash"):
            # A hand-written job around benchopt, not a probe like
            # ``sbatch test.sh`` checking that the scheduler is there.
            if "benchopt" in text and (
                "#SBATCH" in text or SHELL_SBATCH.search(command)
            ):
                return skill, guide, "sbatch"
            if "parallel-config" in text or "backend: submitit" in text:
                outcome = "parallel-config"
    if timed_out:
        outcome += " (stopped at time limit)"
    return skill, guide, outcome


def report(workdir):
    rows = []
    for run in sorted((workdir / "runs").glob("*/*/*-r*")):
        for turn in PROMPTS:
            log = run / f"{turn}.jsonl"
            if log.exists():
                rows.append((run.parent.parent.name, run.parent.name,
                             run.name, turn, *score(log, turn),
                             served_model(log), turn_cost(log)))
    lines = [
        "| agent | model | run | turn | skill consulted | guide read first "
        "| outcome | served by | cost ($) |",
        "|---|---|---|---|---|---|---|---|---|",
        *("| " + " | ".join(map(str, row)) + " |" for row in rows),
        "",
    ]
    for agent, model, variant in sorted(
        {(r[0], r[1], r[2].split("-r")[0]) for r in rows}, key=str
    ):
        hits = [r for r in rows if (r[0], r[1]) == (agent, model)
                and r[2].startswith(variant + "-")]
        scored = [r for r in hits if r[4] is not None]
        task = [r for r in scored if r[3] not in UNRELATED]
        unrelated = [r for r in scored if r[3] in UNRELATED]
        n = sum(r[4] and r[5] for r in task)
        over = sum(bool(r[4]) for r in unrelated)
        lines.append(f"- {agent} {model} {variant}: {n}/{len(task)} turns "
                     f"consulted the guide first, {over}/{len(unrelated)} "
                     "unrelated turns over-triggered, "
                     f"{len(hits) - len(scored)} lost to API errors")
    text = "\n".join(lines)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("## Skill eval\n\n" + text + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", choices=["claude", "pi"], default="pi")
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--variants", nargs="+", default=["base", "line"])
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--workdir", type=Path,
                        default=Path("skill_eval_runs"))
    parser.add_argument("--score-only", action="store_true")
    args = parser.parse_args()
    workdir = args.workdir.resolve()
    if not args.score_only:
        workdir.mkdir(parents=True, exist_ok=True)
        # One BLAS/OpenMP thread per child process, and no cluster access.
        for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                    "MKL_NUM_THREADS"):
            os.environ[var] = "1"
        stubs = workdir / "blocked_bin"
        stubs.mkdir(exist_ok=True)
        for cmd in BLOCKED:
            stub = stubs / cmd
            stub.write_text(f"#!/bin/sh\necho '{cmd} is disabled in the "
                            "skill eval' >&2\nexit 1\n")
            stub.chmod(0o755)
        os.environ["PATH"] = f"{stubs}{os.pathsep}{os.environ['PATH']}"
        fixture = build_fixture(workdir)
        jobs = [(m, v, r) for m in args.models for v in args.variants
                for r in range(args.reps)]
        with ThreadPoolExecutor(args.jobs) as pool:
            list(pool.map(
                lambda job: run_one(fixture, workdir, args.agent, *job), jobs
            ))
    report(workdir)


if __name__ == "__main__":
    main()
