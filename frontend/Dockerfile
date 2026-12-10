# Build stage: install from the lockfile and compile the production bundle.
FROM node:24-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# The npm-installed CLI is invoked by path: `npx ng` is shadowed by the npm
# script inside the project (npm resolution quirk measured on the scaffold).
RUN ./node_modules/.bin/ng build

# Runtime stage: non-root nginx (nginx-unprivileged listens on 8080 by
# default) serving the SPA and proxying /api to the backend in the compose
# network — the same same-origin strategy as the dev proxy
# (frontend/proxy.conf.json), so the browser never crosses origins.
FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY --from=build /app/dist/predict-flow-ui/browser /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf

EXPOSE 8080
