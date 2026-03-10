# Tools

Multi-tenant platform-as-a-service for domain-specific job execution via Model
Context Protocol (MCP).

## Overview

Tools provides:

- MCP Tool Execution Engine
- Artifact Store with versioning and export
- Tamper-evident Lineage System
- Multi-format Export with Policy Gates
- Integration with Hub, Marketplace, Connectors, and Security Spine

## Quick Start

1. Set up environment:

   ```bash
   cp .env.example .env
   # Edit .env with your configuration
   ```

2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   pip install -r requirements-dev.txt
   ```

3. Run database migrations:

   ```bash
   alembic upgrade head
   ```

4. Start the application:
   ```bash
   uvicorn src.reinvention_ai_tools.main:app --reload
   ```

## Running with Docker

The platform can be easily run using Docker and Docker Compose.

### Prerequisites

- Docker and Docker Compose installed.

### Steps

1. Build and start all services (API, MCP Server, Database, Redis, MinIO):

   ```bash
   docker-compose up --build
   ```

2. The services will be available at:
   - **API**: `http://localhost:8000`
   - **MCP Server**: `http://localhost:8025`
   - **MinIO Console**: `http://localhost:9001` (User/Pass:
     `minioadmin`/`minioadmin`)

3. To run in detached mode:

   ```bash
   docker-compose up -d
   ```

4. To stop all services:
   ```bash
   docker-compose down
   ```

## Development

See `docs/development/` for development guidelines.

## Documentation

- Architecture: `docs/architecture/`
- API: `docs/api/`
- Deployment: `docs/deployment/`
