FROM python:3.12-slim
# Lambda runs this extension, which starts uvicorn and forwards events to it as HTTP; everywhere else it is an unused file.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml .
COPY ghrec ghrec
COPY service service
RUN pip install --no-cache-dir ".[service,aws]"
# image = version: CD copies the promoted champion.pkl into ./artifacts before build (the API needs it, jobs do not).
# Jobs reuse this image with a different command (python -m ghrec.ingest / ghrec.train).
COPY artifacts artifacts
# Behind a CDN set ORIGIN_SECRET, else every user shares one IP and the per-IP limits lock the site (docs/api.md section 6).
CMD ["uvicorn", "service.app:app", "--host", "0.0.0.0", "--port", "8000"]
