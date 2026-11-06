# Use official Python runtime as base
FROM python:3.12-slim

# Set working directory
WORKDIR /app

# Copy requirements and install dependencies
COPY webapp/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY webapp/main.py ./webapp/
COPY webapp/frontend/dist ./webapp/frontend/dist
COPY output_docs_pipeline ./output_docs_pipeline
COPY graph_query_agent ./graph_query_agent
# The agent loads the gql skill from .claude/skills/gql (graph_query_agent/config.py).
# .dockerignore leaves .claude/ out of the build context, so the image takes the
# identical copy that `python -m graph_generator skill` keeps in .agents/skills/.
COPY .agents/skills/gql ./.claude/skills/gql

# Settings come from the container's env vars (Cloud Run: --set-env-vars); no .env
# is baked in. Point OUTPUT_DIR at one repo's docs at run time, e.g.
# OUTPUT_DIR=output_docs_pipeline/repos/<repo>.
ENV GOOGLE_GENAI_USE_VERTEXAI=true

# Expose port
EXPOSE 8080

# Set environment variables
ENV PORT=8080
ENV PYTHONUNBUFFERED=1

# Run the application
CMD cd /app && uvicorn webapp.main:app --host 0.0.0.0 --port $PORT
