# The incident service (FastAPI + the controller + in-process agents + LangGraph durable runs) in Linux,
# and the MCP servers (Block 9: the evidence look servers, the execution gateway): one image, three
# containers, each started with its own command by docker-compose.app.yml.
# LangGraph's compiled dependency ormsgpack is blocked by Windows Application Control on the dev laptop,
# so the durable service runs here.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# dependencies first (cached while only code changes), then the code
COPY pyproject.toml ./
COPY controller ./controller
COPY agents ./agents
COPY service ./service
COPY oncall ./oncall
COPY mcp_servers ./mcp_servers
COPY docker/constraints.txt ./docker/constraints.txt
RUN pip install -c docker/constraints.txt -e ".[agents,service,durable,mcp]"
COPY tests ./tests
COPY samples ./samples
COPY runtime/defaults ./runtime/defaults
# reviewed configuration: which kinds of fix earned automation, what the execution gateway never touches
COPY config ./config

# not root; /state holds the checkpoints, the run records and the history agent's memory (the service's
# volume), or the gateway's ledger, audit log and kill switch (the gateway's own volume)
RUN useradd --create-home --uid 10001 app && mkdir -p /state && chown app /state
USER app

EXPOSE 8000
# the service's health check; the evidence and gateway containers set their own (/healthz) in the compose file
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2)"

CMD ["python", "-m", "service", "--host", "0.0.0.0", "--port", "8000", \
     "--incidents", "data/synthetic/dev/incidents.jsonl", "--durable", "/state"]
