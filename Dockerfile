# Multi-stage build for production-ready Docker image

# The Rust data plane (dataplane/). Built against glibc on the same Debian release as the
# runtime image below, so the binary runs there and keeps glibc's allocator.
FROM rust:1-slim-trixie AS dataplane
WORKDIR /build
COPY dataplane/ .
RUN cargo build --release --locked && strip target/release/dataplane

FROM python:3.11-slim-trixie AS builder

WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    wget \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

# Production stage
FROM python:3.11-slim-trixie

WORKDIR /app

# Install wget for health checks
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget \
    && rm -rf /var/lib/apt/lists/*

# The runtime never installs packages: drop the base image's pip, setuptools
# and wheel (and the libraries they vendor), which carry their own advisories.
RUN python -m pip uninstall -y pip setuptools wheel

# Create non-root user
RUN useradd -m -u 1000 gateway && \
    chown -R gateway:gateway /app

# Copy installed packages from builder
COPY --from=builder /root/.local /home/gateway/.local

# The data plane, and the entrypoint that starts it in front of the Python gateway.
COPY --from=dataplane /build/target/release/dataplane /usr/local/bin/dataplane
COPY docker/entrypoint.sh /usr/local/bin/gateway-entrypoint
RUN chmod 755 /usr/local/bin/gateway-entrypoint /usr/local/bin/dataplane

# Copy application code
COPY --chown=gateway:gateway . .

# Data directory for the SQLite database (docker-compose.yml mounts the
# gateway_data volume here and sets DATABASE_URL to /app/data/gateway.db).
# It must belong to the non-root user: a new named volume takes the owner of
# this directory, and SQLite needs to create its journal files next to the
# database.
RUN mkdir -p /app/data && chown gateway:gateway /app/data

# Generate gRPC proto files if proto file exists
RUN if [ -f samples/backends/grpc/greeter.proto ]; then \
    python -m grpc_tools.protoc --python_out=samples/backends/grpc --grpc_python_out=samples/backends/grpc -I. samples/backends/grpc/greeter.proto || true; \
    fi

# Set environment variables
ENV PATH=/home/gateway/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Switch to non-root user
USER gateway

# Expose port
EXPOSE 8000

# Health check. GET, not wget --spider: --spider sends HEAD, and /health is
# GET-only. 127.0.0.1, not localhost: localhost resolves to ::1 in the image,
# and the gateway listens on IPv4 only. Port 8000 is the data plane (or the
# Python gateway with DATAPLANE_ENABLED=false); both answer /health.
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD wget --no-verbose --tries=1 -O /dev/null http://127.0.0.1:8000/health || exit 1

# Run the data plane on 8000 with the Python gateway behind it as the control plane
# (see docker/entrypoint.sh); DATAPLANE_ENABLED=false runs the Python gateway alone.
ENTRYPOINT ["/usr/local/bin/gateway-entrypoint"]

