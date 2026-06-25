# Jchrono Inc. — Mission Control Backend
# Jeremiah 29:11

FROM python:3.12-slim

WORKDIR /app

# Install system deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy pipeline code
COPY pipeline_config.py .
COPY claude_utils.py .
COPY batch_sites.py .
COPY batch_outreach.py .
COPY scrape_leads.py .
COPY reply_intel.py .
COPY site_review.py .
COPY send_config.json .
COPY branding.json .

# Copy email templates
COPY email-templates/ ./email-templates/

# Copy dashboard
COPY batch-dashboard/ ./batch-dashboard/

# Create data directories
RUN mkdir -p batches leads prospects replies reviews

# Set cloud defaults
ENV CLAUDE_MODE=api
ENV PIPELINE_BASE_DIR=/app
ENV BATCHES_DIR=/app/batches
ENV LEADS_DIR=/app/leads
ENV PROSPECTS_DIR=/app/prospects
ENV TEMPLATES_DIR=/app/email-templates
ENV REPLY_QUEUE_DIR=/app/replies
ENV REVIEW_QUEUE_DIR=/app/reviews
ENV SEND_CONFIG_PATH=/app/send_config.json
ENV GMAIL_TOKEN_PATH=/app/.gmail_token.pickle
ENV PORT=8080

EXPOSE 8080

CMD ["python", "batch-dashboard/server.py"]
