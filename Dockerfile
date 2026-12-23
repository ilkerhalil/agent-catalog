# Mock MCP server. Build from this folder:
#   docker build --build-context contracts=../platform-ops/contracts \
#     --build-context sdk=../agent-registry-sdk --build-context runner=../agent-runner \
#     --build-context evalkit=../evalkit -t agent-catalog-mock .
ARG PYTHON=python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

FROM ${PYTHON} AS build
RUN pip install --no-cache-dir uv==0.12.17
COPY --from=contracts . /src/platform-ops/contracts
COPY --from=sdk . /src/agent-registry-sdk
COPY --from=runner . /src/agent-runner
COPY --from=evalkit . /src/evalkit
WORKDIR /src/agent-catalog
COPY pyproject.toml uv.lock README.md ./
COPY catalog_kit ./catalog_kit
RUN UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --no-dev --extra pipeline --no-editable

FROM ${PYTHON}
COPY --from=build /opt/venv /opt/venv
COPY tools /app/tools
USER 65532:65532
EXPOSE 8420
ENTRYPOINT ["/opt/venv/bin/catalog", "--root", "/app"]
CMD ["mock", "--host", "0.0.0.0"]
