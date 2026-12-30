import json
import os
import re

import boto3


def response(status, payload):
    return {"statusCode": status,
            "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(payload)}


def handler(event, context):
    try:
        return execute(event, boto3.client("dynamodb"), os.environ["TABLE"])
    except (ValueError, TypeError, AttributeError):
        return response(400, {"error": "Invalid request"})
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "request": context.aws_request_id}))
        return response(500, {"error": "Internal error"})
