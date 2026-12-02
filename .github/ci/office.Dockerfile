# Ubuntu Noble with the CA bundle required to reach the signed archive snapshot.
FROM docker.io/library/buildpack-deps:noble-curl@sha256:c19e0da7e5c93ff9102c5001eedcffbd8f8b8d70dc34efb0da2bfa82efdc8046 AS package-lists
ENV RUNNER_TEMP=/tmp DEBIAN_FRONTEND=noninteractive
COPY .github/scripts/install_converter_packages.sh /usr/local/bin/gitdoc-install-converters
RUN printf '%s\n' \
    'Types: deb' \
    'URIs: https://snapshot.ubuntu.com/ubuntu/20261201T130000Z/' \
    'Suites: noble noble-updates noble-security' \
    'Components: main universe' \
    'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg' \
    'Check-Valid-Until: no' > /etc/apt/sources.list.d/ubuntu.sources \
    && gitdoc-install-converters update office-image

FROM package-lists AS office
RUN gitdoc-install-converters install office-image && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/gitdoc-ci
COPY requirements.txt requirements-mcp.txt ./
RUN python3 -m venv /opt/gitdoc-ci/python \
    && /opt/gitdoc-ci/python/bin/python -m pip install --no-cache-dir -r requirements.txt -r requirements-mcp.txt \
    && soffice --version && pdftoppm -v
ENV PATH="/opt/gitdoc-ci/python/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
WORKDIR /workspace
