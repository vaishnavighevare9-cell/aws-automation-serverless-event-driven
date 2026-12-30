import json
import os
import re
from datetime import datetime, timezone

import boto3
from validation import validate


def process(message):
    job, tag, rows = (message[k] for k in ("job", "tag", "rows"))
    if not all(re.fullmatch("[a-f0-9]{64}", k) for k in (job, tag)):
        raise ValueError("Invalid job")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise ValueError("Invalid batch")
    if len({validate(r)["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate row")

    db = boto3.client("dynamodb")
    table = os.environ["TABLE"]
    key = {"id": {"S": "file-" + job}}
    receipt = db.get_item(TableName=table, Key=key, ConsistentRead=True).get("Item")
    if not receipt:
        receipt = dict(key, tag={"S": tag}, rows={"N": str(len(rows))},
                       processed_at={"S": datetime.now(timezone.utc).isoformat()},
                       notification={"S": "pending"})
        # The receipt condition guards every write, including concurrent retries.
        writes = [{"Put": {"TableName": table, "Item": receipt,
                           "ConditionExpression": "attribute_not_exists(id)"}}]
        for row in rows:
            item = {"id": {"S": "row-" + job + "-" + row["id"]},
                    "category": {"S": row["category"]},
                    "amount_cents": {"N": str(row["amount_cents"])}}
            writes.append({"Put": {"TableName": table, "Item": item}})
        db.transact_write_items(TransactItems=writes)

    if receipt["notification"]["S"] == "pending":
        summary = {"id": key["id"]["S"], "rows": int(receipt["rows"]["N"])}
        boto3.client("sns").publish(TopicArn=os.environ["TOPIC"], Message=json.dumps(summary))
        db.update_item(TableName=table, Key=key, UpdateExpression="SET #n = :sent",
                       ExpressionAttributeNames={"#n": "notification"},
                       ExpressionAttributeValues={":sent": {"S": "sent"}},
                       ConditionExpression="attribute_exists(id)")
    print(json.dumps({"processed": job}))


def handler(event, context):
    # BatchSize=1. An exception leaves the message for SQS retry and redrive.
    for record in event["Records"]:
        process(json.loads(record["body"]))
