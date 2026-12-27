FROM docker.io/library/buildpack-deps:noble-curl@sha256:c19e0da7e5c93ff9102c5001eedcffbd8f8b8d70dc34efb0da2bfa82efdc8046

ENV RUNNER_TEMP=/tmp DEBIAN_FRONTEND=noninteractive
COPY .github/scripts/install_converter_packages.sh .github/ci/browser-reader.sh /opt/gitdoc-ci/
# Keep converter packages and fonts stable across clean builds.
# The product guard inspects the Axum binary with nm and objdump from binutils.
RUN printf '%s\n' \
    'Types: deb' \
    'URIs: https://snapshot.ubuntu.com/ubuntu/20261201T130000Z/' \
    'Suites: noble noble-updates noble-security' \
    'Components: main universe' \
    'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg' \
    'Check-Valid-Until: no' > /etc/apt/sources.list.d/ubuntu.sources \
    && /opt/gitdoc-ci/install_converter_packages.sh update reader \
    && /opt/gitdoc-ci/install_converter_packages.sh install reader \
    && apt-get install --yes binutils python3-venv xz-utils \
    && nm --version \
    && objdump --version \
    && python3 -m venv /opt/gitdoc-ci/python

RUN curl --fail --location --retry 3 -o /tmp/node.tar.xz \
      https://nodejs.org/dist/v22.21.1/node-v22.21.1-linux-x64.tar.xz \
    && echo '680d3f30b24a7ff24b98db5e96f294c0070f8f9078df658da1bce1b9c9873c88  /tmp/node.tar.xz' | sha256sum --check \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 \
    && rm /tmp/node.tar.xz

ENV PATH="/opt/gitdoc-ci/python/bin:$PATH" \
    GITDOC_BROWSER_DEPS=/opt/gitdoc-ci/browser \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/gitdoc-ci
COPY requirements.txt requirements-mcp.txt ./
RUN bash browser-reader.sh install && rm -rf /var/lib/apt/lists/* /tmp/gitdoc-converters /root/.npm
WORKDIR /workspace
