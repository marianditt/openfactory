FROM node:22-alpine AS build

RUN npm install -g pnpm@12.8.2
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
# Not --frozen-lockfile: dev-only test tooling arrives via `make install`,
# which refreshes pnpm-lock.yaml, so a checkout mid-refresh must still
# install. The image ships only the built static bundle — nothing unpinned
# reaches production.
RUN pnpm install
COPY . .
RUN pnpm build

FROM nginx:1.27-alpine
LABEL openfactory.managed=true
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
