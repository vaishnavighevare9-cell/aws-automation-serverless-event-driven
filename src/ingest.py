import csv
import hashlib
import hmac
import io
import json
import os
import re
from urllib.parse import unquote_plus

import boto3
from validation import validate

LIMIT = 65536


def parse_csv(raw):
    if len(raw) > LIMIT:
        raise ValueError("File too large")
    with io.StringIO(raw.decode("utf-8-sig"), newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != ["id", "category", "amount_cents"]:
            raise ValueError("Invalid header")
        rows = []
        seen = set()
        for row in reader:
            value = row["amount_cents"]
            if not isinstance(value, str) or not re.fullmatch("[0-9]{1,9}", value):
                raise ValueError("Invalid cents")
            row["amount_cents"] = int(value)
            validate(row)
            if row["id"] in seen or len(rows) >= 50:
                raise ValueError("Duplicate ID or too many records")
            seen.add(row["id"])
            rows.append(row)
        if not rows:
            raise ValueError("Empty input")
        return rows


def handler(event, context):
    for record in event["Records"]:
        bucket = record["s3"]["bucket"]["name"]
        obj = record["s3"]["object"]
        key = unquote_plus(obj["key"])
        version = obj.get("versionId")
        if (bucket != os.environ["BUCKET"] or not key.startswith("incoming/")
                or not key.endswith(".csv") or not version or version == "null"):
            raise ValueError("Unexpected upload or missing version")
        ident = json.dumps([bucket, key, version]).encode()
        job = hashlib.sha256(ident).hexdigest()
        result = boto3.client("s3").get_object(Bucket=bucket, Key=key, VersionId=version)
        with result["Body"] as body:
            raw = body.read(LIMIT + 1)
        try:
            rows = parse_csv(raw)
        except (ValueError, csv.Error):
            raise ValueError("Rejected CSV for " + job) from None
        secret = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["SECRET"])
        tag = hmac.new(secret["SecretString"].encode(), raw, "sha256").hexdigest()
        message = {"job": job, "tag": tag, "rows": rows}
        boto3.client("sqs").send_message(QueueUrl=os.environ["QUEUE"], MessageBody=json.dumps(message))
        print(json.dumps({"queued": job, "rows": len(rows)}))
