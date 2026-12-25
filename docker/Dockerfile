FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OPENHANDS_WORKSPACE=/agent-data/workspace \
    OPENHANDS_PERSISTENCE_DIR=/agent-data/conversations \
    OPENHANDS_PERSONA_FILE=/agent-data/AGENTS.md \
    BBCHAT_SKILL_PATH=/opt/bbchat-openhands/skills/bbchat-openhands-skill/SKILL.md \
    BBCHAT_ETIQUETTE_SKILL_PATH=/opt/bbchat-openhands/skills/bbchat-etiquette/SKILL.md

RUN apt-get update && \
    apt-get install -y --no-install-recommends git ca-certificates curl && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /opt/bbchat-openhands

# Install OpenHands Software Agent SDK + tools + aiohttp in a cached layer
RUN pip install --no-cache-dir "openhands-sdk>=1.73.0" "openhands-tools>=1.73.0" "aiohttp>=3.10.0"

COPY pyproject.toml README.md ./
COPY bbchat_openhands ./bbchat_openhands
COPY skills ./skills
COPY tests ./tests
COPY docker/boot-with-bbchat.sh /usr/local/bin/boot-with-bbchat.sh

RUN pip install --no-cache-dir --no-deps . && \
    chmod +x /usr/local/bin/boot-with-bbchat.sh && \
    python3 -m unittest discover -s tests

ENTRYPOINT ["/usr/local/bin/boot-with-bbchat.sh"]
