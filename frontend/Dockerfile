# Reaper frontend (Next.js). NEXT_PUBLIC_API_URL is inlined into the browser
# bundle at build time, so it's a build argument (REAPER_API_URL in .env,
# via docker-compose.yml), not a runtime setting.

# Same exact Node the old host install pinned (Next.js 16 needs >=20.9.0).
FROM node:20.20.2-slim

WORKDIR /app
# Built and run as the image's unprivileged node user, so `next start` can
# write .next/cache.
RUN chown node:node /app
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN npm ci

COPY --chown=node:node . .
ARG NEXT_PUBLIC_API_URL
RUN test -n "$NEXT_PUBLIC_API_URL" || { echo "NEXT_PUBLIC_API_URL build arg is required" >&2; exit 1; }
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL \
    NEXT_TELEMETRY_DISABLED=1
RUN npm run build

ENV NODE_ENV=production
EXPOSE 3002
CMD ["npx", "next", "start", "-p", "3002"]
