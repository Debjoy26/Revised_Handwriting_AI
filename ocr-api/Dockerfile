# syntax=docker/dockerfile:1
# Notebook-AI OCR API (private Phase 2 build, not a deployment). Build context = repository root (see ../.dockerignore, an allowlist).
#   docker build -f ocr-api/Dockerfile -t notebook-ai-ocr-api \
#     --build-arg SOURCE_REV="$(git rev-parse HEAD)" --build-arg SOURCE_DIRTY="$(test -n "$(git status --porcelain)" && echo yes || echo no)" .
# No model binaries and no token in the image: mount the models read-only at /models and the token file at /run/secrets/nbai_api_token.

FROM eclipse-temurin:21-jdk-noble AS build
WORKDIR /src
COPY gradlew ./
COPY gradle/wrapper/ gradle/wrapper/
COPY engine/ engine/
COPY ocr-api/settings.gradle ocr-api/build.gradle ocr-api/
COPY ocr-api/src/main/ ocr-api/src/main/
RUN ./gradlew --no-daemon --console=plain -p ocr-api installDist

FROM eclipse-temurin:21-jre-noble
ARG SOURCE_REV=unknown
ARG SOURCE_DIRTY=unknown
ENV NBAI_AUTH_MODE=staging-token \
    NBAI_SOURCE_REV=${SOURCE_REV} NBAI_SOURCE_DIRTY=${SOURCE_DIRTY} \
    NBAI_MODELS=/models NBAI_API_TOKEN_FILE=/run/secrets/nbai_api_token NBAI_PORT=8080
LABEL org.opencontainers.image.title="notebook-ai-ocr-api" \
      org.opencontainers.image.revision="${SOURCE_REV}" \
      ai.notebookai.source-dirty="${SOURCE_DIRTY}" \
      ai.notebookai.purpose="private Phase 2 API build; not for distribution"
RUN groupadd --system --gid 10001 nbai && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin nbai
COPY --from=build /src/ocr-api/build/install/notebook-ai-ocr-api/lib/ /opt/nbai-api/lib/
# Third-party notices and license texts for everything in lib/ (reviewed; see ocr-api/THIRD-PARTY-NOTICES.txt)
COPY ocr-api/THIRD-PARTY-NOTICES.txt /opt/nbai-api/licenses/THIRD-PARTY-NOTICES.txt
COPY ocr-api/licenses/ /opt/nbai-api/licenses/
USER 10001:10001
WORKDIR /tmp
EXPOSE 8080
# Run with: --read-only --tmpfs /tmp:rw,exec,size=256m (ONNX Runtime extracts its native library into /tmp and must be able to load it).
ENTRYPOINT ["java", "-Djava.awt.headless=true", "-cp", "/opt/nbai-api/lib/*", "notebookai.api.Main"]
