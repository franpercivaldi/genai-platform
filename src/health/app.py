"""Endpoint de salud: confirma que la API y la Lambda responden."""

import json
import os

from aws_lambda_powertools import Logger

logger = Logger()


@logger.inject_lambda_context
def handler(event: dict, context) -> dict:
    body = {"status": "ok", "service": "genai-platform", "env": os.environ.get("ENV", "local")}
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }
