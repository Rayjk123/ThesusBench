FROM node:22-slim
# The harness passes NPM_CONFIG_REGISTRY (the package proxy) as a build arg; npm reads it
# from the environment. Classic builder: no RUN --mount, no heredocs.
ARG NPM_CONFIG_REGISTRY=https://registry.npmjs.org/
ENV NODE_ENV=production
WORKDIR /srv
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force
COPY server.js .
ENV PORT=8000
EXPOSE 8000
USER node
CMD ["node", "server.js"]
