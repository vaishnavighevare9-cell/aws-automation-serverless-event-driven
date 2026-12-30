def unpack(item):
    return {k: v["S"] if "S" in v else int(v["N"]) for k, v in item.items()}


def execute(event, db, table):
    args = event.get("queryStringParameters") or {}
    if set(args) - {"id", "cursor"} or len(args) > 1:
        raise ValueError()
    options = {"TableName": table, "ConsistentRead": True}
    if args:
        value = next(iter(args.values()))
        if not re.fullmatch(r"(app|row|file)-[A-Za-z0-9_-]{1,100}", value):
            raise ValueError()
        key = {"id": {"S": value}}
        if "id" in args:
            item = db.get_item(**options, Key=key).get("Item")
            return response(200, unpack(item)) if item else response(404, {"error": "Missing"})
        options["ExclusiveStartKey"] = key
    result = db.scan(**options, Limit=25)
    page = {"items": [unpack(i) for i in result["Items"]]}
    if "LastEvaluatedKey" in result:
        page["cursor"] = result["LastEvaluatedKey"]["id"]["S"]
    return response(200, page)
