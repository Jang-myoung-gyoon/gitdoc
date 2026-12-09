# GitDoc development graph configuration

The [GitDoc profile in graprogramer](https://github.com/Jang-myoung-gyoon/graprogramer/tree/main/profiles/gitdoc)
provides the implementation workers, verification, progress dashboard,
deployment, webhook and cleanup. This directory configures that profile for
GitDoc and pins its source commit in `graprogramer-revision`.

Build and install the pinned graprogramer revision with its `studio` extra.
Copy the applicable manifest and `.env.example` to each worker's runtime
directory, and create its private `.env`. Set `GITDOC_DEV_ROOT` to the
official GitDoc checkout and `GITDOC_DEV_GRAPH_ROOT` to the graprogramer
checkout. Keep the current worker's checkpoint directory and port when
moving an existing service.

- `langgraph.json` serves the GitDoc graph and delivery dashboard.
- `langgraph-graprogramer.json` serves the implementation worker with
  GitHub and cleanup writes disabled.
- `langgraph-collector.json` serves the dedicated worktree collector.

For local development, run the worker from its runtime directory with the
manifest on loopback.

```sh
/path/to/graprogramer/.venv/bin/langgraph dev \
  --config langgraph.json --host 127.0.0.1 --port 2024 --no-browser
```

Current servers retain their own `.langgraph_api` directories and shared
GitDoc operational records. Do not store runtime credentials or checkpoint
databases in this repository.
