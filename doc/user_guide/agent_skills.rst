.. _agent_skills:

AI agent skills
===============

Benchopt ships an **agent skill** — a small set of structured documents that
teach an AI coding agent how to work with benchopt (authoring a benchmark,
adding a solver or dataset, running benchmarks, exploring results). It follows
the `Agent Skills open standard <https://agentskills.io>`_ (``SKILL.md`` files)
and is read by most coding agents: Codex, Gemini CLI, GitHub Copilot / VS Code,
Cursor, and others.

Because the skill ships inside the benchopt package, it always matches your
installed version: ``pip install -U benchopt`` followed by ``benchopt
sync-skills`` keeps it up to date.

Installing the skill
--------------------

Run ``sync-skills`` from a benchmark repository to install the skill into it:

.. prompt:: bash $

    benchopt sync-skills

This writes the skill into ``.agents/skills/`` (the cross-harness standard
location) and mirrors it under ``.claude/skills/`` for Claude Code, which does
not yet read ``.agents/skills/`` natively. The mirror uses symlinks where
available and falls back to copies otherwise (e.g. Windows without developer
mode).

To install the skill once for your whole machine instead, use ``--global``,
which targets ``~/.agents/skills/``:

.. prompt:: bash $

    benchopt sync-skills --global

Use ``--no-claude`` to skip the ``.claude/skills`` mirror.

Start a project with your agent
-------------------------------

To start a benchmark for your project, give this prompt to your coding agent,
from your project folder:

.. literalinclude:: ../start_project_prompt.txt
   :language: none
   :class: agent-prompt

`See what the agent will do <https://github.com/benchopt/benchopt/blob/main/benchopt/skills/using-benchopt/create.md>`_.

Pointing agents to the skill
----------------------------

Agents do not always open a skill on their own: when a benchmark has scripts
or results to copy, they tend to follow those instead. In a benchmark
repository, ``sync-skills`` therefore also adds one line, starting with
``:benchopt-skill:``, to ``AGENTS.md``, the instruction file most coding agents
read at start-up. It tells them to open the skill before writing a component,
launching runs or reading results, and re-running ``sync-skills`` updates it in
place. ``sync-skills`` creates ``AGENTS.md`` if needed, and asks before adding
the line to an existing one (``--yes`` skips the question).

Smaller models may still go straight to the code without opening the skill.
With such a model, load the skill explicitly at the start of the session:
``/using-benchopt`` in Claude Code, ``/skill:using-benchopt`` in pi, or the
equivalent skill command of your agent.

Claude Code does not read ``AGENTS.md`` yet, so ``sync-skills`` also adds an
``@AGENTS.md`` import to ``CLAUDE.md`` (created if needed, and again with
confirmation if it exists). Use ``--no-agents-md`` to skip both files, or
``--no-claude`` to skip only the Claude Code ones.

With ``--global``, neither file is touched, as global instruction files differ
per agent and belong to you. ``sync-skills --global`` prints instead a line to
add to your agent's global instructions (e.g. ``~/.claude/CLAUDE.md``,
``~/.codex/AGENTS.md``)::

    In a benchopt benchmark, when using the benchopt CLI, or in a file that
    imports benchopt, invoke the `using-benchopt` skill before any task.

Keeping the skill up to date
----------------------------

``sync-skills`` copies the packaged skill and stamps the current benchopt
version into it. Re-running it is safe and idempotent: it refreshes
``using-benchopt`` in place and leaves any other (repo-specific) skills in
``.agents/skills/`` untouched.

After upgrading benchopt, re-run ``benchopt sync-skills`` to pick up the
matching skill. The skill instructs the agent to compare its stamped version
against ``benchopt --version`` and warn you when a refresh is needed.
