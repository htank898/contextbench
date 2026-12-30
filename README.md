# contextbench

Tells you whether your context engineering is working, by running the same prompts two ways and comparing the results. It compares either:

- **Two libraries of context**, such as Office files and their Markdown copies. Claude answers questions from each.
- **Two whole setups for Claude Code**, such as a project with and without its hooks. Claude does tasks in each.

You get answer quality, tokens, cost and time for both sides, and whether each gap is bigger than chance would explain.

This is an early version. So far it has been tested only against a stand-in for the Claude API, so there are no results from it to share yet.

## Set up

You need [uv](https://docs.astral.sh/uv/) and access to the Claude API. To compare whole setups you also need [Claude Code](https://code.claude.com/docs/en/setup) and git.

```
uv tool install "contextbench[convert] @ git+https://github.com/htank898/contextbench"
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

## Use the web app

```
contextbench ui
```

This opens a page in your browser. To try it out, choose "Load the sample files and questions". The page is where you choose two folders, make a Markdown copy of Office files, write questions, run the test and read the results. It runs on your computer and only your computer can reach it. Your setup and results are kept in a `contextbench-data` folder where you started it. Running a test sends your questions and the files' contents to the Claude API.

## Use the command line

```
contextbench convert <folder> <new folder> # Word, Excel, PowerPoint to Markdown, costs nothing
contextbench plan bench.toml               # counts input tokens, costs nothing
contextbench run bench.toml                # runs the test, spends API credit
contextbench report results/<run folder>   # rebuilds a report from saved results
```

To run the samples, clone this repository and use the `.toml` files in [`contextbench/examples`](contextbench/examples).

Each run gets its own folder with `report.html`, `summary.json` and the raw `results.jsonl`.

## Test your own libraries

In the web app, fill in the page. On the command line, copy [`bench.toml`](contextbench/examples/bench.toml) and change three things:

1. **The two libraries.** Give each a name and either a `path` to a folder of text files, or a `command` that reads the prompt on stdin and prints the context for it. Use a command to test a retrieval tool. Add `access = "files"` to a path to upload the files as they are and let Claude open them with code.
2. **The cases.** One JSON object per line, with an `id`, a `prompt`, and the `criteria` a good answer must meet. Use real questions, and write the criteria yourself, because the judge scores against them. Five is the minimum for any call; 20 or more gives a useful one.
3. **The models and prices**, if you want something other than the defaults.

## Compare two whole setups

A setup is a project folder with everything Claude Code finds in it: `CLAUDE.md`, hooks, skills and settings. You can use the same project for both sides and leave something out of one:

```toml
[setup.a]
name = "Bare"
path = "my-project"
without = ["CLAUDE.md", ".claude"]

[setup.b]
name = "Full"
path = "my-project"
plugins = ["path/to/a-plugin"]   # plugins to add, if any

[agent]
max_cost = 2                     # dollars, stops any one session that reaches it
timeout_minutes = 30
allowed_tools = ["Bash(npm test)"]
```

Each case is a task, such as "Add a search function to store.py". Give it a `check`, `criteria`, or both:

- A **check** is a command run in the finished project. Exit code 0 is a pass. Keep its files next to your config, where Claude can't see them, and find them through `$CONTEXTBENCH_DIR`.
- **Criteria** are for the judge, which sees Claude's answer and a diff of its changes.

With checks alone, you need Claude Code signed in and no API account. On a Claude subscription, a run then uses your plan's allowance, and the cost shown is what it would have cost at list price.

[`examples/python-guard`](examples/python-guard) tests the [python-guard](https://github.com/htank898/context-engineering-tools/tree/main/plugins/python-guard) plugin on and off with six small tasks. To run it, clone this repository and [context-engineering-tools](https://github.com/htank898/context-engineering-tools) into the same folder. In the web app, choose "working in a copy of it".

How it is kept fair and safe:

- Every task gets its own fresh copy of the project, with new git history and no remote. Your folder and repository are not touched. The copy is not a sandbox, though: hooks, checks and allowed commands run on your computer as you.
- Your own Claude Code settings, plugins, memory and MCP servers are left out of both sides. Only what the project brings counts. MCP servers inside plugins are left out too.
- Claude may edit files and run read-only commands. Anything else needs `allowed_tools` or the project's own permission rules, and is refused otherwise. The report counts refusals, by hooks or permissions.
- The run stops if a plugin fails to load, because both sides would then be the same.
- Input tokens count what Claude reads again at every step, mostly from cache. Compare the cost instead.

## Is converting Office files to Markdown worth it?

[`contextbench/examples/office`](contextbench/examples/office) has the same three files as originals and as Markdown, and two comparisons:

- `same-access.toml`: Claude opens both sets with code, so only the format differs.
- `in-prompt.toml`: the Markdown goes straight into the prompt, which Office files can't do.

To test your own files, run `contextbench convert`, act on anything it says to check, then point both libraries at your folders. Put the time you spent in `setup_minutes`. The report then says how many questions it takes to earn that time back, or that this run can't show a saving. Count the setup again each time the files change and need converting again.

With `access = "files"`:

- Files are uploaded once per run and deleted at the end. They expire after a day if that fails.
- Every answer gets a fresh sandbox, so each one pays the full cost of opening the files. A long chat about the same files would pay it once.
- Upload time is not counted in the seconds per answer.
- Sandbox time is not in the cost figures. It is free up to 1,550 hours a month per organization.
- It needs the Claude API itself, because not every cloud platform has file uploads.

## How the comparison works

- Both sides get the same model, instructions, settings and question. Only the context, and how Claude reaches it, differs.
- Token counts come from the API's own usage numbers. Output tokens include the model's thinking.
- Costs use list prices. The tool does not turn caching on, so if you cache context in production, the real gap in input cost will be smaller.
- The judge never sees the names of the two sides, or the context. It scores each pair twice with the order swapped, and a win counts only if both passes agree.
- A difference is called only when its 95% interval, resampled over cases, excludes zero.
- For whole setups, the checks passed are compared the same way.
- Failed, cut-off and refused answers are reported separately and left out of the averages.
- The judge is a model too. Read some cases in the report before you rely on the scores.

The sample shop, Fernway Supply, is made up.

## Tests

```
uv run --extra dev pytest
```

The tests use a local stand-in for the Claude API and cost nothing. One runs the real Claude Code against that stand-in with python-guard, and is skipped if you don't have Claude Code or a clone of context-engineering-tools next to this one.

## Licenses

MIT (see [`LICENSE`](LICENSE)), except the fonts in `contextbench/web/fonts`. Those are under the SIL Open Font License, included beside them in `LICENSES.txt`.
