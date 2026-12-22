FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY data_spec ./data_spec
RUN pip install --no-cache-dir -e . && mcp-access download && rm -rf data/raw \
    && useradd --create-home app && mkdir /state && chown app /state
USER app
VOLUME /state
EXPOSE 8000
# Needs MCP_ACCESS_AUDIT_KEY and a token file at /state/tokens.json (see "Run the server" in the README).
CMD ["mcp-access", "serve-http", "--host", "0.0.0.0", "--url", "http://localhost:8000/mcp", "--tokens", "/state/tokens.json", \
     "--audit", "/state/audit.jsonl", "--ledger", "/state/pay_ledger.jsonl"]
