# contextbench

Runs the same prompts against two context libraries and compares tokens, cost, time and answer quality.

This is an early version. So far it has been tested only against a stand-in for the Claude API, so there are no results from it to share yet.

## Set up

You need [uv](https://docs.astral.sh/uv/) and access to the Claude API.

```
uv tool install "contextbench[convert] @ git+https://github.com/htank898/context-engineering-tools#subdirectory=tools/contextbench"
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

- Both libraries get the same model, instructions, settings and question. Only the context, and how Claude reaches it, differs.
- Token counts come from the API's own usage numbers. Output tokens include the model's thinking.
- Costs use list prices. The tool does not turn caching on, so if you cache context in production, the real gap in input cost will be smaller.
- The judge never sees library names or the context. It scores each pair twice with the order swapped, and a win counts only if both passes agree.
- A difference is called only when its 95% interval, resampled over cases, excludes zero.
- Failed, cut-off and refused answers are reported separately and left out of the averages.
- The judge is a model too. Read some cases in the report before you rely on the scores.

The sample shop, Fernway Supply, is made up.

## Tests

```
uv run --extra dev pytest
```

The tests use a local stand-in for the Claude API and cost nothing.

## Licenses

MIT, like the rest of this repository, except the fonts in `contextbench/web/fonts`. Those are under the SIL Open Font License, included beside them in `LICENSES.txt`.
