FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.14
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
ENV PATH="/app/.venv/bin:$PATH"
COPY . .
RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app:app /data
USER app
