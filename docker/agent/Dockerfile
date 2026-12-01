# TheseusBench agent image, built per profile by theseus.agents.images (R3).
# Non-root user, git, Node and Python. The profile's `install` packages are baked in.
FROM node:22-bookworm-slim
ARG NPM_PACKAGES=""
ARG PIP_PACKAGES=""
# Some Docker Desktop resolvers fail on deb.debian.org; fall back to another mirror.
RUN (apt-get update --error-on=any || (sed -i 's#deb.debian.org#ftp.us.debian.org#g' /etc/apt/sources.list.d/debian.sources && apt-get update --error-on=any)) \
 && apt-get install -y --no-install-recommends git ca-certificates curl python3 python3-pip python3-venv procps ripgrep jq \
 && rm -rf /var/lib/apt/lists/*
RUN if [ -n "$NPM_PACKAGES" ]; then npm install -g --no-fund --no-audit $NPM_PACKAGES && npm cache clean --force; fi
RUN if [ -n "$PIP_PACKAGES" ]; then pip3 install --no-cache-dir --break-system-packages $PIP_PACKAGES; fi
# The repo is a bind mount owned by the host user: let git use it whatever the uid.
RUN git config --system safe.directory '*' \
 && git config --system user.name "Theseus Agent" \
 && git config --system user.email "agent@theseus.invalid" \
 && git config --system init.defaultBranch main
RUN useradd --uid 1001 --create-home --shell /bin/bash agent
USER agent
ENV HOME=/home/agent
WORKDIR /work
