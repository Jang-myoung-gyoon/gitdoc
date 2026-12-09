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

This configuration exercises implementation and local candidate verification.
The current GitDoc production dashboard, background QA, delivery and
release services continue on their existing runtime until their shared
interfaces are available. Keep their checkpoint directories and current
worker configuration for that transition.
