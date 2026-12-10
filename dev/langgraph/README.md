# GitDoc development graph configuration

This folder defines the GitDoc project settings for
[graprogramer](https://github.com/Jang-myoung-gyoon/graprogramer). The
project settings specify the remote branch to pin, implementation
commands, and checks to run for particular source changes.

Install the graprogramer commit in `graprogramer-revision` with its
`studio` extra. In a separate worker directory, copy `langgraph.json`
and create an `.env` from the example with absolute local paths. Choose
a free loopback port.

```sh
/path/to/graprogramer/.venv/bin/langgraph dev \
  --config langgraph.json --host 127.0.0.1 --port 2024 --no-browser
```

This configuration uses Graprogramer for local candidate verification.
Existing GitDoc production workers use the GitDoc profile included in the
same Graprogramer package. Preserve their checkpoint directories and worker
configuration when updating the package.

The hosted progress page can use the common graprogramer toolbar with
`toolbar.toml`. The selectors identify the current heading, main
navigation, and run-detail navigation. Render a copy of the existing
progress HTML with the installed toolbar module.

```sh
python -m graprogramer_web.toolbar toolbar.toml progress.html progress-next.html
```

The report control opens one panel containing pending decisions and problem
reports. Existing problem-report URLs and per-run links still select that
panel or the relevant report. The local decision-report service retains its
standalone URL and can render its content inside the panel.

The development dashboard, graph, task cards, and run detail are rendered
by Graprogramer. This checkout supplies the visible project title and
product name in `dashboard.toml`.
