def execute(event, db, table):
    body = event.get("body")
    if not isinstance(body, str) or len(body) > 1024 or event.get("isBase64Encoded"):
        raise ValueError()
    row = validate(json.loads(body))
    row["id"] = "app-" + row["id"]
    item = {"id": {"S": row["id"]}, "category": {"S": row["category"]},
            "amount_cents": {"N": str(row["amount_cents"])}}
    try:
        db.put_item(TableName=table, Item=item, ConditionExpression="attribute_not_exists(id)")
    except db.exceptions.ConditionalCheckFailedException:
        return response(409, {"error": "ID exists"})
    return response(201, row)
