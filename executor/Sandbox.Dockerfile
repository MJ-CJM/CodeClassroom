ARG JAVA_IMAGE=eclipse-temurin:17-jdk-jammy@sha256:43f4431cc895d37ceb115e2e1f160545ec45caee9c1cb4246fc6bb879d58aeda
FROM ${JAVA_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 student && useradd --uid 10001 --gid student --no-create-home student
COPY executor/sandbox.py /opt/classroom/sandbox.py
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/usr/bin/python3", "-I", "-B", "/opt/classroom/sandbox.py"]
