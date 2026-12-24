# syntax=docker/dockerfile:1
# Opt-in, local-only derivative. Build the original yawnbot:local image first.
ARG YAWNBOT_BASE_IMAGE=yawnbot:local
FROM ${YAWNBOT_BASE_IMAGE}
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg librlottie0-1 \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=644 deploy/docker/telegram-media-codec-smoke.py /opt/yawnbot/telegram-media-codec-smoke.py
USER yawnbot
RUN --network=none test "$(id -u)" = 10001 \
    && test -s /usr/share/doc/ffmpeg/copyright \
    && test -s /usr/share/doc/librlottie0-1/copyright \
    && python -I /app/src/plugins/yawn_core/yawn_agent/adapters/telegram/private/tgs_renderer.py --probe \
    && python /opt/yawnbot/telegram-media-codec-smoke.py
