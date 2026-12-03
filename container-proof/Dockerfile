# syntax=docker/dockerfile:1
# Notebook-AI OCR engine: CONTAINER PROOF (private, not a deployment). Build context = repository root (see ../.dockerignore, an allowlist).
#   docker build -f container-proof/Dockerfile -t notebook-ai-ocr-proof \
#     --build-arg SOURCE_REV="$(git rev-parse HEAD)" --build-arg SOURCE_DIRTY="$(test -n "$(git status --porcelain)" && echo yes || echo no)" .
# No model binaries and no fixtures are baked in: mount them read-only at /models and /fixtures when running.

FROM eclipse-temurin:21-jdk-noble AS build
WORKDIR /src
COPY gradlew ./
COPY gradle/wrapper/ gradle/wrapper/
COPY engine/ engine/
COPY container-proof/settings.gradle container-proof/build.gradle container-proof/
COPY container-proof/src/ container-proof/src/
COPY src/main/java/notebookai/ocr/DesktopImageIO.java src/main/java/notebookai/ocr/DesktopImageIO.java
# Gradle must run on the container's JDK 21 (the engine's toolchain); dependencies come from Maven Central (build time only).
RUN ./gradlew --no-daemon --console=plain -p container-proof installDist

FROM eclipse-temurin:21-jre-noble
ARG SOURCE_REV=unknown
ARG SOURCE_DIRTY=unknown
ENV NBAI_SOURCE_REV=${SOURCE_REV} NBAI_SOURCE_DIRTY=${SOURCE_DIRTY} \
    NBAI_MODELS=/models NBAI_FIXTURES=/fixtures
LABEL org.opencontainers.image.title="notebook-ai-ocr-proof" \
      org.opencontainers.image.revision="${SOURCE_REV}" \
      ai.notebookai.source-dirty="${SOURCE_DIRTY}" \
      ai.notebookai.purpose="private Phase 1 container proof; not for distribution"
RUN groupadd --system --gid 10001 nbai && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin nbai
COPY --from=build /src/container-proof/build/install/notebook-ai-container-proof/lib/ /opt/nbai-proof/lib/
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["java", "-Djava.awt.headless=true", "-cp", "/opt/nbai-proof/lib/*", "notebookai.containerproof.ContainerProof"]
